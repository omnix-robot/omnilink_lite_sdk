"""Accumulate measured increments at acquisition speed and anchor each reader independently."""

from dataclasses import dataclass

from .protocol import ALL_AXES_MASK, AXES, AngleFrame, MotionProfile

PROFILE_TIMEOUT = 2.5
ANGLE_TIMEOUT = 0.2


class ScaledReader:
    """One reader per handle. Each arm has an independent alignment."""

    def __init__(self):
        self.anchors = {}
        self.interrupted = set()

    def forget(self, side):
        self.anchors.pop(side, None)
        self.interrupted.discard(side)

    def interrupt(self, sides):
        self.interrupted.update(self.anchors.keys() & set(sides))

    def output(self, data, sides, references, *, align=False):
        # Stage both sides. A missing or held arm must not move the other anchor.
        changes = {}
        result = {}
        for side in sides:
            point = data["arms"][side]
            identity = (references[side], data["boot"], point["epoch"])
            if align or side not in self.anchors:
                if point.get("clutch_held") or data.get("clutch_mask"):
                    raise ConnectionError("双臂离合已开启，请释放离合并核对姿态后再对齐。")
                offset = tuple(q * 100 - t for q, t in zip(point["cdeg"], point["total"]))
                changes[side] = (identity, offset)
            else:
                previous, offset = self.anchors[side]
                if previous != identity or side in self.interrupted:
                    raise ConnectionError("关节反馈中断或零位已改变，请暂停跟随并重新对齐。")
            result[side] = [(t + base) / 10000 for t, base in zip(point["total"], offset)]
        self.anchors.update(changes)
        self.interrupted.difference_update(changes)
        return result


@dataclass(frozen=True)
class _Point:
    frame: AngleFrame
    received: float
    epoch: int
    total: tuple[int, ...]  # centidegrees times integer percent, i.e. 1/10000 degree


class MotionTracker:
    """Owned by one collector. All methods run under its device lock."""

    def __init__(self):
        self.profile: MotionProfile | None = None
        self.received = 0.0
        self._epoch = 0
        self._points: dict[str, _Point] = {}

    def update(self, profile: MotionProfile, now: float):
        old = self.profile
        if old is not None and old.boot == profile.boot:
            advance = (profile.revision - old.revision) & 0xFFFFFFFF
            if advance >= 2**31 or (advance == 0 and old != profile):
                return
        if old is None or old.boot != profile.boot or now - self.received >= PROFILE_TIMEOUT:
            self._points.clear()
        self.profile = profile
        self.received = now

    def add(self, frame: AngleFrame, now: float):
        profile = self.profile
        if profile is None:
            return
        if frame.valid_mask != ALL_AXES_MASK or now - self.received >= PROFILE_TIMEOUT:
            self._points.pop(frame.side, None)
            return
        previous = self._points.get(frame.side)
        if (previous is None or now - previous.received > ANGLE_TIMEOUT
                or frame._zero_revision != previous.frame._zero_revision
                or frame.zero_active_mask != previous.frame.zero_active_mask):
            self._epoch += 1
            point = _Point(frame, now, self._epoch, (0,) * AXES)
        elif (frame.clutch_held or previous.frame.clutch_held
              or frame.clutch_release != previous.frame.clutch_release):
            # Use the sample marker, not the independently scheduled MS packet.
            # Keep refreshing the measured baseline through the first free
            # sample, even when an entire hold was missed between two packets.
            point = _Point(frame, now, previous.epoch, previous.total)
        else:
            # SampleHistory already rejects duplicates and late frames. Resolve
            # the shortest angle increment before weighting it, even across ±180°.
            gain = profile.fine if profile.mode else profile.normal
            total = tuple(value + ((angle - last + 18000) % 36000 - 18000) * gain
                          for value, angle, last in zip(previous.total, frame.angle_cdeg, previous.frame.angle_cdeg))
            point = _Point(frame, now, previous.epoch, total)
        self._points[frame.side] = point

    def snapshot(self, now: float):
        profile = self.profile
        if profile is None or now - self.received >= PROFILE_TIMEOUT:
            return None
        # Keep the 64-bit boot ID intact when relayed through JSON. Each point
        # carries the measurement used to compute its total, in public J1–J7 order.
        return {
            "boot": str(profile.boot), "revision": profile.revision, "mode": profile.mode,
            "normal": profile.normal, "fine": profile.fine, "age": now - self.received,
            "clutch_mask": profile.clutch_mask,
            "arms": {side: {"epoch": point.epoch, "age": now - point.received,
                            "clutch_held": point.frame.clutch_held,
                            "cdeg": point.frame.angle_cdeg[::-1], "total": point.total[::-1]}
                     for side, point in self._points.items()},
        }
