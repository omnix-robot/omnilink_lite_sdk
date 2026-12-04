import argparse
import os
import socket
import sys
from pathlib import Path

import uvicorn

from . import create_app
from .._local_service import advertise_service
from .._collector import own_collector


def main(argv=None):
    # Windows GUI Python leaves both streams unset when launched without a console.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    parser = argparse.ArgumentParser(description="OmniLink Lite local device service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790, help="HTTP port")
    parser.add_argument("--feedback-port", type=int, help="TCP port for binary feedback on 127.0.0.1")
    parser.add_argument("--serial", help="Device serial port, e.g. COM11")
    parser.add_argument("--web", type=Path, help="Override the bundled web workbench with a built directory")
    parser.add_argument("--demo", action="store_true", default=None)
    parser.add_argument("--collector", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--log", type=Path, help="SQLite error log path")
    args = parser.parse_args(argv)
    if args.web is not None and not (args.web / "index.html").is_file():
        parser.error("--web requires a built directory containing index.html")
    feedback_port = args.feedback_port
    if feedback_port is None:
        feedback_port = 8791 if args.port == 8790 else 0
    if not 0 <= feedback_port <= 65535 or not 0 <= args.port <= 65535:
        parser.error("ports must be in the range 0–65535")
    # Reserve the HTTP port before starting the app so competing local clients
    # cannot start a second lifespan and attempt to open the same device.
    family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((args.host, args.port))
            listener.listen(socket.SOMAXCONN)
        except OSError as exc:
            parser.exit(1, f"Cannot listen on {args.host}:{args.port}: {exc}\n")
        demo = args.demo or os.getenv("OMNILINK_DEMO") == "1"
        app = create_app(frontend=args.web, demo=demo, serial_port=args.serial, log_path=args.log,
                         feedback_port=feedback_port, collector=args.collector,
                         shared=not demo and not args.collector)
        port = listener.getsockname()[1]
        restart_args = ["--host", args.host, "--port", str(port), "--feedback-port", str(feedback_port)]
        if args.demo:
            restart_args.append("--demo")
        if args.serial:
            restart_args.extend(["--serial", args.serial])
        if args.log:
            restart_args.extend(["--log", str(args.log.resolve())])
        original_args = restart_args.copy()
        if args.web:
            original_args.extend(["--web", str(args.web.resolve())])
        probe_host = listener.getsockname()[0]
        if family == socket.AF_INET6:
            probe_host = "[::1]" if probe_host == "::" else f"[{probe_host}]"
        elif probe_host == "0.0.0.0":
            probe_host = "127.0.0.1"
        if not args.collector:
            app.state.restart_args = dict(args=restart_args, original_args=original_args,
                                         health_url=f"http://{probe_host}:{port}/api/status")
        config = uvicorn.Config(app, host=args.host, port=port, proxy_headers=False, workers=1,
                                timeout_graceful_shutdown=10)
        server = uvicorn.Server(config)
        app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
        with own_collector(port) if args.collector else advertise_service(probe_host, port):
            server.run(sockets=[listener])


if __name__ == "__main__":
    main()
