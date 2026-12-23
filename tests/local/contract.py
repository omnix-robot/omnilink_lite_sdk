"""Cross-language contract on a private loopback port. No device discovery or serial I/O."""
import asyncio
import ctypes
import math
import os
import socket
import sys
import tempfile
import time

import uvicorn
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))
from omnilink import AngleFrame, ArmReading, Device, MotionProfile, SIDES, _native
from omnilink.motion import MotionTracker
from omnilink.service import create_app
from omnilink.service.binary_feedback import BinaryFeedback
from omnilink.service.device import DeviceManager


class Source:
    is_open = True
    serial_number = "TEST"
    sample_generation = 77

    def __init__(self):
        self.tracker = MotionTracker()
        self.tracker.update(MotionProfile(2**63 + 17, 1, 30), 0)
        self.readings = {}
        self.stages = iter(zip(
            ("partial", "missing", "start", "pressed", "held", "released", "moved", "restart"),
            (0, 0, 0, 300, 700, 900, 1000, 1000),
            (-2, -1, 0, 1, 2, 3, 4, 5)))
        self.now = 0.

    def advance(self, stage):
        expected, angle, tick = next(self.stages)
        assert stage == expected, (stage, expected)
        self.now = tick / 10
        if stage == "restart":
            self.sample_generation += 1
        self.readings.clear()
        for side, sign in zip(SIDES, (1, -1)):
            if stage == "missing" and side == "left":
                continue
            # USB slots are J7..J1. Send time deliberately differs from sample time.
            frame = AngleFrame(side, (12 if sign == 1 else 22) + tick, 123, 52 + tick,
                               (0xffff0000 + max(0, tick) * 100000) & 0xffffffff,
                               tuple(range(7)), tuple(sign * v for v in (700, 600, 500, 400, 300, -20000, angle)),
                               0, 111 if stage == "partial" and side == "left" else 127, 1, 0, 0)
            self.tracker.add(frame, self.now)
            self.readings[side] = ArmReading(frame, time.monotonic(), _received_at_ns=time.perf_counter_ns())

    def read_samples(self, side, generation, after, limit, *, start_latest=False):
        from omnilink.samples import SampleHistoryError
        if generation is not None and generation != self.sample_generation:
            raise SampleHistoryError(409, "Stale cursor")
        record = {"sequence": 5, "device_time_us": 123, "snapshot_sequence": 50,
                  "snapshot_time_us": 0xffff0000, "raw16": tuple(range(7)),
                  "angle_cdeg": (300, 20000, 0, 0, 0, 0, -700), "valid_mask": 123,
                  "zero_mask": 0, "nack_mask": 0, "bus_error_mask": 0, "storage_flags": 1}
        return {"generation": self.sample_generation, "next_after": 5, "missing": 0,
                "samples": [] if after == 5 else [record]}

    def get(self, side):
        return self.readings.get(side)

    def motion_snapshot(self):
        return self.tracker.snapshot(self.now)

    def set_fine_rate(self, percent, boot, revision):
        current = self.tracker.profile
        if boot != current.boot or revision != current.revision:
            raise RuntimeError("Conflict")
        result = MotionProfile(boot, revision + 1, percent)
        self.tracker.update(result, self.now)
        return result


def python_reader(port, source):
    # Use the actual DLL for measured feedback and feed the Python reader the
    # same motion snapshots as the native sessions, without a second clock.
    check = TestCase()
    with patch.object(Device, "_start_feedback"), Device(_feedback_port=port) as reader:
        reader._generation = source.sample_generation

        def publish():
            reader._update({"state": "connected", "generation": source.sample_generation, "error": None,
                            "motion": source.motion_snapshot(),
                            "arms": {s: {"diagnostics": [], "age_ms": None} for s in SIDES}})

        def step(stage):
            source.advance(stage)
            publish()

        def request(path, body=None):
            if path.startswith("/api/samples/left?"):
                return source.read_samples("left", None, None, 64)
            assert path == "/api/device/motion/fine"
            source.set_fine_rate(body["fine"], int(body["boot"]), body["revision"])
            publish()
            return source.motion_snapshot()

        reader._request = request
        step("partial")
        states = reader.read_states(0)
        r, l = states["right"], states["left"]
        assert r.angles_deg[1] == -200 and l.angles_deg[1] == 200
        assert r.sequence == 10 and l.sequence == 20 and r.snapshot_sequence == 50
        assert l.valid_mask == 123 and l.angles_deg[2] is None and l.angles_deg[-1] == -7
        assert r.snapshot_time_us == r.device_time_us == 0xffff0000 and r.sent_at_us == 123
        assert reader.read_latest().right.frame.device_time_us == 123
        assert reader.wait_next(.005) is None
        with check.assertRaises(TimeoutError):
            reader.read_scaled_arms(timeout=.005)
        step("missing")
        assert reader.wait_next(0).left is None
        with check.assertRaises(TimeoutError):
            reader.read_arms(.005)
        with check.assertRaises(ValueError):
            reader.set_fine_pressed(True)
        reader.enable_fine_mode()
        step("start")
        assert reader.read_scaled_arms()["right"][0] == 0
        reader.set_fine_pressed(True)
        step("pressed")
        q = reader.read_scaled_arms()
        assert math.isclose(q["right"][0], .9) and math.isclose(q["left"][0], -.9)
        with check.assertRaises(ValueError):
            reader.smooth_align_arms_to_real()
        reader.set_clutch_pressed(True)
        step("held")
        assert reader.read_scaled_arms() == q
        with check.assertRaises(ConnectionError):
            reader.align_arms_to_real()
        reader.set_clutch_pressed(False)
        step("released")
        assert reader.read_scaled_arms() == q
        step("moved")
        assert math.isclose(reader.read_scaled_joints()[0], 1.2)
        assert reader.read_arms()["left"][0] == -10
        assert math.isclose(reader.align_arms_to_real()["left"][0], -10)
        reader.reset_scaled_joints()
        assert reader.read_samples("left")["samples"][0]["angle_cdeg"][1] == 20000
        original = reader.motion_profile()
        assert reader.set_fine_rate(40, expected=original).revision == 2
        with check.assertRaises(ConnectionError):
            reader.set_fine_rate(80, expected=original)
        step("restart")
        with check.assertRaises(ConnectionError):
            reader.read_samples("left")
        with check.assertRaises(ConnectionError):
            reader.read_joints()
        with check.assertRaises(ConnectionError):
            reader.align_arms_to_real()


async def native_reader(exe, port, source, dll_dir):
    env = dict(os.environ, PATH=str(dll_dir) + os.pathsep + os.environ.get("PATH", ""))
    proc = await asyncio.create_subprocess_exec(exe, str(port), stdin=asyncio.subprocess.PIPE,
                                               stdout=asyncio.subprocess.PIPE, env=env)
    try:
        while line := await asyncio.wait_for(proc.stdout.readline(), 5):
            source.advance(line.decode().strip())
            proc.stdin.write(b"\n")
            await proc.stdin.drain()
        code = await proc.wait()
        assert code == 0, (exe, code)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def cpp_reader(exe, binary, source, dll_dir):
    # The C++ entry point resolves a binary port through the same local HTTP
    # endpoint it will use for management. The deterministic collector has no HTTP UI.
    async def feedback_endpoint(reader, writer):
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            assert header.startswith(b"GET /api/feedback HTTP/")
            body = b'{"version":1,"port":%d}' % binary
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(feedback_endpoint, "127.0.0.1", 0) as server:
        await native_reader(exe, server.sockets[0].getsockname()[1], source, dll_dir)


async def demo_reader(exe, dll_dir):
    # Exercise HTTP, WebSocket and binary reads on ONE Device, using the actual
    # app's demo lifespan and a disposable log. Never resolve an existing service.
    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        host, port = listener.getsockname()
        app = create_app(demo=True, log_path=Path(directory) / "demo.db")
        config = uvicorn.Config(app, host=host, port=port, log_level="error", ws="websockets-sansio")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Demo service startup failed")
                await asyncio.sleep(.01)
            env = dict(os.environ, PATH=str(dll_dir) + os.pathsep + os.environ.get("PATH", ""))
            proc = await asyncio.create_subprocess_exec(exe, str(port), "--demo", env=env)
            try:
                assert await asyncio.wait_for(proc.wait(), 10) == 0
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        finally:
            server.should_exit = True
            await task
        print("C++ HTTP / WebSocket / binary demo passed")


async def main(library, c_exe, cpp_exe):
    dll = ctypes.CDLL(library)
    with patch.object(ctypes, "CDLL", return_value=dll):
        _native.library()
    for exe in (None, c_exe, cpp_exe):
        manager = DeviceManager(False)
        manager.device, manager.port = Source(), "FAKE"
        server = BinaryFeedback(manager)
        await server.start(0)
        try:
            if exe == cpp_exe:
                await cpp_reader(exe, server.port, manager.device, Path(library).parent)
            elif exe:
                await native_reader(exe, server.port, manager.device, Path(library).parent)
            else:
                await asyncio.wait_for(asyncio.to_thread(python_reader, server.port, manager.device), 10)
            assert next(manager.device.stages, None) is None
            print(exe or "Python", "passed")
        finally:
            await server.close()
    await demo_reader(cpp_exe, Path(library).parent)


if __name__ == "__main__":
    with patch("omnilink.service.device.usb_devices", return_value=[]), \
         patch("omnilink.service.device.find_ports", return_value=[]), \
         patch("omnilink.device.OmniLink.open", side_effect=AssertionError("No hardware")), \
         patch("omnilink.device.OmniLink.open_wifi", side_effect=AssertionError("No hardware")):
        asyncio.run(main(*sys.argv[1:]))
