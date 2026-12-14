"""Start a single detached hardware owner shared by local SDK clients and services."""
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

_lock = threading.Lock()
_opener = build_opener(ProxyHandler({}))


def _directory():
    return Path.home() / ".cache" / "omnilink" / "collector"


def _try_lock(name):
    directory = _directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (directory / name).open("a+b")
    try:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


@contextmanager
def own_collector(port):
    """Hold the OS lock for the entire lifetime, including hardware teardown."""
    lock = _try_lock("owner.lock")
    if lock is None:
        raise BlockingIOError("Another collector owns the hardware")
    directory = _directory()
    with lock:
        entry = directory / "endpoint"
        pending = directory / "endpoint.new"
        pending.write_text(str(port), encoding="ascii")
        pending.replace(entry)
        try:
            yield
        finally:
            entry.unlink(missing_ok=True)


def lookup():
    try:
        port = int((_directory() / "endpoint").read_text(encoding="ascii"))
        if not 0 < port <= 65535:
            return None
        url = f"http://127.0.0.1:{port}"
        with _opener.open(url + "/api/feedback", timeout=0.3) as response:
            info = json.load(response)
        if info.get("collector") == 1 and type(info.get("port")) is int:
            return url, info["port"]
    except (OSError, ValueError, AttributeError):
        pass
    return None


def ensure_collector(*, serial=None, log_path=None, timeout=8):
    with _lock:
        deadline = time.monotonic() + timeout
        started = False
        while time.monotonic() < deadline:
            endpoint = lookup()
            if endpoint:
                return endpoint
            if started:
                time.sleep(0.1)
                continue
            launching = _try_lock("startup.lock")
            if launching is None:
                time.sleep(0.1)
                continue
            with launching:
                owner = _try_lock("owner.lock")
                if owner is None:
                    time.sleep(0.1)
                    continue
                owner.close()
                executable = Path(sys.executable)
                if os.name == "nt" and executable.with_name("pythonw.exe").is_file():
                    executable = executable.with_name("pythonw.exe")
                command = [str(executable), "-m", "omnilink.service.cli", "--collector", "--port", "0"]
                if serial:
                    command.extend(("--serial", serial))
                if log_path:
                    command.extend(("--log", str(log_path)))
                options = ({"creationflags": subprocess.CREATE_NO_WINDOW}
                           if os.name == "nt" else {"start_new_session": True})
                env = os.environ.copy()
                package_root = str(Path(__file__).resolve().parent.parent)
                env["PYTHONPATH"] = os.pathsep.join(filter(None, (package_root, env.get("PYTHONPATH"))))
                child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, env=env, **options)
                started = True
                while time.monotonic() < deadline and child.poll() is None:
                    endpoint = lookup()
                    if endpoint:
                        return endpoint
                    time.sleep(0.1)
            time.sleep(0.1)
    raise ConnectionError("本机采集进程未能启动。")
