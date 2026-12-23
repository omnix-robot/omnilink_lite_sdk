"""One set of scaled output anchors per native client connection."""

from ..motion import ANGLE_TIMEOUT, ScaledReader
from ..protocol import SIDES


class MotionSession:
    def __init__(self, manager):
        self.manager = manager
        self.reader = ScaledReader()
        self.generation = None

    def check_generation(self):
        if self.generation is None:
            return
        device = self.manager.device
        if (self.manager.generation != self.generation or not self.manager.port or
                (not self.manager.demo and (device is None or not device.is_open))):
            raise ConnectionError("Device session changed. Reopen the device.")

    def configure(self, command, value, reach_ratio, target):
        self.check_generation()
        if command == 0 and value == 0:
            self.reader.enable_fine_mode(reach_ratio=reach_ratio, target=target or None)
        elif command == 1 and value in (0, 1):
            self.reader.set_fine_pressed(bool(value))
        elif command == 2 and value in (0, 1):
            self.reader.set_clutch_pressed(bool(value))
        elif command == 3 and value in (0, 1):
            self.reader.forget(SIDES[value])
        else:
            raise ValueError("Invalid reader command")

    def query(self, mask, align, engaged):
        # Bit 0 = right, bit 1 = left. A zero mask queries only the controller.
        if (any(type(x) is not int for x in (mask, align, engaged))
                or not 0 <= mask <= 3 or not 0 <= engaged <= 3
                or align not in (0, 1, 2) or (align and not mask)):
            raise ValueError("Invalid motion request")
        sides = tuple(s for i, s in enumerate(SIDES) if mask & (1 << i))
        # Only explicit instant alignment can re-engage after a disconnect.
        if align != 1 and any(mask & engaged & (1 << i) and s not in self.reader.anchors
                              for i, s in enumerate(SIDES)):
            raise ConnectionError("Motion connection changed. Pause following and align again.")
        self.check_generation()
        device = self.manager.device
        generation = self.manager.generation
        data = device.motion_snapshot() if device is not None and device.is_open else None
        self.check_generation()
        if (data is None or generation != self.manager.generation
                or any(s not in data["arms"] or data["arms"][s]["age"] > ANGLE_TIMEOUT for s in sides)):
            if align != 1:
                self.reader.interrupt(sides)
            raise TimeoutError("No fresh motion profile or complete seven-axis feedback")
        arms = self.reader.output(data, sides, dict.fromkeys(sides, generation),
                                  align=align == 1, smooth=align == 2)
        profile = {key: data[key] for key in ("boot", "revision", "fine", "clutch_mask")}
        profile["scale"] = profile["fine"] / 100
        profile["clutch_held"] = bool(profile["clutch_mask"])
        return {"profile": profile, "arms": arms}
