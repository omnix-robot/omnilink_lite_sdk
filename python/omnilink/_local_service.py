"""Discover or launch a local SDK service."""

import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener


_launch_lock = threading.Lock()
_processes = {}
_opener = build_opener(ProxyHandler({}))
DEFAULT_URL = "http://127.0.0.1:8790"


def _registry():
    return Path.home() / ".cache" / "omnilink" / "services"


@contextmanager
def advertise_service(host, port):
    """Publish only a loopback endpoint while this process owns the listener."""
    record = None
    if host in ("127.0.0.1", "[::1]"):
        registry = _registry()
        with suppress(OSError):
            registry.mkdir(parents=True, exist_ok=True)
            entry = registry / f"{6 if host == '[::1]' else 4}-{port}"
            entry.touch()
            record = entry
    try:
        yield
    finally:
        if record is not None:
            with suppress(OSError):
                record.unlink()


def _discover_service(deadline):
    urls = []
    with suppress(OSError):
        for entry in sorted(_registry().iterdir()):
            family, _, port = entry.name.partition("-")
            if family in ("4", "6") and port.isascii() and port.isdecimal() and len(port) <= 5 and 0 < int(port) <= 65535:
                host = "[::1]" if family == "6" else "127.0.0.1"
                urls.append(f"http://{host}:{port}")
    # Also recognize workbenches started before endpoint registration existed.
    urls.extend((DEFAULT_URL, "http://127.0.0.1:8792"))
    fallback = None
    best_rank = 0
    for url in dict.fromkeys(urls):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            port = feedback_port(url, timeout=min(0.4, remaining))
            if port is None:
                continue
            with _opener.open(url + "/api/status", timeout=min(0.4, remaining)) as response:
                state = json.load(response)
            if not isinstance(state, dict) or state.get("mode") not in ("usb", "wifi", "demo"):
                continue
        except (OSError, ValueError):
            continue
        if state["mode"] != "demo" and state.get("state") == "connected":
            return url, port
        rank = 1 if state["mode"] == "demo" else 2
        if rank > best_rank:
            fallback, best_rank = (url, port), rank
    return fallback


def feedback_port(url, *, timeout=0.4):
    try:
        with _opener.open(url + "/api/feedback", timeout=timeout) as response:
            info = json.load(response)
    except HTTPError as exc:
        raise OSError(f"The service at {url} does not expose SDK binary feedback ({exc.code})") from exc
    except (TimeoutError, URLError):
        return None
    except ValueError as exc:
        raise OSError(f"Invalid feedback discovery response from {url}") from exc
    if isinstance(info, dict) and info.get("version") == 1:
        port = info.get("port")
        if type(port) is int and 0 < port <= 65535:
            return port
    raise OSError(f"Incompatible OmniLink binary feedback endpoint at {url}")


def ensure_service(url, *, timeout, serial, demo):
    deadline = time.monotonic() + timeout
    auto = url is None and not demo and serial is None
    if auto:
        existing = _discover_service(deadline)
        if existing is not None:
            return existing
    if url is None:
        url = DEFAULT_URL
    address = urlsplit(url)
    if (address.scheme != "http" or address.hostname not in ("127.0.0.1", "localhost", "::1")
            or address.path not in ("", "/") or address.username is not None or address.query or address.fragment):
        raise ValueError("Expected a local HTTP service URL")
    # Resolve localhost consistently with the CLI's default IPv4 binding.
    host = "127.0.0.1" if address.hostname == "localhost" else address.hostname
    host_url = "[::1]" if host == "::1" else host
    http_port = address.port if address.port is not None else 80
    if http_port == 0:
        raise ValueError("Expected a nonzero HTTP port")
    url = f"http://{host_url}:{http_port}"
    with _launch_lock:
        port = feedback_port(url)
        if port is not None:
            return url, port
        process = _processes.get(url)
        if process is None or process.poll() is not None:
            command = [sys.executable, "-m", "omnilink.service.cli", "--host", host, "--port", str(http_port)]
            if serial is not None:
                command += ["--serial", serial]
            if demo:
                command.append("--demo")
            options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                       if os.name == "nt" else {"start_new_session": True})
            env = os.environ.copy()
            if auto:
                env.setdefault("OMNILINK_AUTO_CONNECT", "1")
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, env=env, **options)
            _processes[url] = process
    while time.monotonic() < deadline:
        port = feedback_port(url)
        if port is not None:
            return url, port
        # A competing process may own the port and still be starting.
        time.sleep(0.05)
    exit_code = process.poll()
    detail = f" (launcher exited with code {exit_code})" if exit_code is not None else ""
    raise OSError(f"OmniLink service at {url} did not become ready{detail}")
