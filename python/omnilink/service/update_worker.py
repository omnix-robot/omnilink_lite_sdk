"""Standalone SDK updater. Copied outside site-packages before replacing the SDK."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def detached():
    if os.name == "nt":
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def lock_install(stream):
    if os.name == "nt":
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def wait_for_exit(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER, PID already exited.
                return
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.WaitForSingleObject(handle, 60000) == 0:
                return
        finally:
            kernel.CloseHandle(handle)
    else:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if os.getppid() != pid:
                return
            time.sleep(0.1)
    raise TimeoutError("SDK 服务未在规定时间内退出，安装已取消。")


def record(plan, state, error=None):
    path = Path(plan["status"])
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(dict(state=state, version=plan["version"], error=error)), encoding="utf-8")
    pending.replace(path)


def install(wheel, env, cwd):
    cmd = [sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
           "install", "--no-index", "--no-deps", "--force-reinstall", str(wheel)]
    result = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=180)
    if result.returncode:
        raise RuntimeError(result.stdout.decode(errors="replace")[-1500:])


def start_and_wait(args, env, cwd, health_url):
    process = subprocess.Popen([sys.executable, "-m", "omnilink.service.cli", *args], cwd=cwd, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               **detached())
    opener = build_opener(ProxyHandler({}))
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"SDK 服务启动退出，退出码 {process.returncode}。")
            try:
                with opener.open(health_url, timeout=1) as response:
                    if "arms" in json.load(response):
                        return
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        raise TimeoutError("SDK 服务重启超时。")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        raise


def run(plan):
    wait_for_exit(plan["pid"])
    original_env = os.environ.copy()
    clean_env = original_env.copy()
    clean_env.pop("PYTHONPATH", None)
    clean_env["PIP_CONFIG_FILE"] = os.devnull
    cwd = Path(plan["status"]).parent
    attempted = False
    try:
        record(plan, "installing")
        wheel = Path(plan["wheel"])
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != plan["sha256"]:
            raise ValueError("暂存的 wheel SHA-256 与清单不符。")
        attempted = True
        install(wheel, clean_env, cwd)
        command = [sys.executable, "-c", 'from importlib.metadata import version; print(version("omnilink-sdk"))']
        result = subprocess.check_output(command, cwd=cwd, env=clean_env, timeout=15)
        if result.decode().strip() != plan["version"]:
            raise RuntimeError("已安装版本与确认的目标不符。")
        start_and_wait(plan["args"], clean_env, cwd, plan["health_url"])
    except Exception as exc:
        error = str(exc)
        if attempted:
            try:
                install(plan["previous"], clean_env, cwd)
            except Exception as rollback_error:
                error += f" 还原 SDK 失败：{rollback_error}"
        record(plan, "failed", error)
        start_and_wait(plan["original_args"], original_env, plan["cwd"], plan["health_url"])
        return
    record(plan, "installed")


def main():
    staging = Path(__file__).resolve().parent
    plan = json.loads((staging / "plan.json").read_text(encoding="utf-8"))
    path = Path(plan["status"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as stream:
        try:
            lock_install(stream)
        except OSError:
            sys.stdout.buffer.write("另一个SDK 服务正在更新此 Python 环境。\n".encode())
            sys.stdout.flush()
            return
        record(plan, "restarting")
        print("READY", flush=True)
        try:
            run(plan)
        except Exception as exc:
            record(plan, "failed", str(exc))
        finally:
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    main()
