import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from omnilink import _local_service as local


class LocalDiscoveryTests(unittest.TestCase):
    def test_connected_custom_port_wins_over_idle_demo_and_stale_entries(self):
        def response(target, timeout):
            url, path = target.split("/api/")
            port = int(url.rsplit(":", 1)[1])
            if port == 9000:
                raise OSError("stale registration")
            payload = {"version": 1, "port": port + 100}
            if path == "status":
                mode = "demo" if port == 9001 else "usb"
                state = "disconnected" if port == 9002 else "connected"
                payload = {"mode": mode, "state": state}
            return io.BytesIO(json.dumps(payload).encode())

        with tempfile.TemporaryDirectory() as folder, patch.object(local, "_registry", return_value=Path(folder)):
            for port in (9000, 9001, 9002):
                (Path(folder) / f"4-{port}").touch()
            with local.advertise_service("127.0.0.1", 9003), patch.object(local._opener, "open", side_effect=response):
                self.assertEqual(local.ensure_service(None, timeout=2, serial=None, demo=False),
                                 ("http://127.0.0.1:9003", 9103))
                self.assertEqual(local.ensure_service("http://127.0.0.1:9002", timeout=2, serial=None, demo=False),
                                 ("http://127.0.0.1:9002", 9102))
            self.assertFalse((Path(folder) / "4-9003").exists())

    def test_empty_registry_still_finds_legacy_workbench(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(local, "_registry", return_value=Path(folder)), \
                patch.object(local, "feedback_port", side_effect=[None, 43210]), \
                patch.object(local._opener, "open", return_value=io.BytesIO(b'{"state":"connected","mode":"wifi"}')):
            self.assertEqual(local._discover_service(time.monotonic() + 2), ("http://127.0.0.1:8792", 43210))


if __name__ == "__main__":
    unittest.main()
