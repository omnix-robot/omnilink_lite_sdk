import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from omnilink import Device


class SharedDeviceTests(unittest.TestCase):
    def test_latest_state_keeps_angles_and_metadata_from_one_frame(self):
        dev = Device.__new__(Device)
        dev._generation = 17
        angles = (10, 20, None, 40, 50, 60, 70)
        frame = SimpleNamespace(angles_deg=lambda: angles, valid_mask=123, usb_sequence=42, snapshot_time_us=55)
        reading = SimpleNamespace(age=0.015, frame=frame, _received_at_ns=1200)
        dev.read_latest = Mock(return_value=SimpleNamespace(state="connected", generation=17, get=lambda _: reading))
        state = dev.read_state("right")
        self.assertEqual((state.angles_deg, state.sequence, state.received_at_ns), (angles, 42, 1200))
        self.assertEqual(dev.read_joints("right"), list(angles))

    def test_reconnection_rejects_old_handle(self):
        dev = Device.__new__(Device)
        dev._generation = 2
        dev.read_latest = Mock(return_value=SimpleNamespace(state="connected", generation=3))
        with self.assertRaises(ConnectionError):
            dev.read_joints("left")
