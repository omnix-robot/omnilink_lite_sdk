"""Accumulate measured increments at acquisition speed and anchor each reader independently."""

from copy import copy
from dataclasses import dataclass
from math import ceil, floor, sqrt

from .protocol import ALL_AXES_MASK, AXES, AngleFrame, MotionProfile, SIDES
from .fine import FineMode

PROFILE_TIMEOUT = 2.5
ANGLE_TIMEOUT = 0.2


@dataclass
class _Blend:
    """One synchronized correction, in 1/10000 degrees, on top of live scaled motion."""

    start: dict
    last: dict
    releases: dict
    base: dict
    delta: dict
    duration_us: int

    @classmethod
    def plan(cls, points, offsets, clocks):
        delta = {
            s: tuple((q * 100 - t - b + 1800000) % 3600000 - 1800000
                     for q, t, b in zip(p["cdeg"], p["total"], offsets[s]))
            for s, p in points.items()
        }
        distance = max(abs(d) for angles in delta.values() for d in angles) / 10000
        if distance <= .05:
            return None
        # Quintic peak derivatives are 15/8 and 10/sqrt(3). These limits
        # apply to the correction, not to motion supplied by the operator.
        duration = ceil(1e6 * max(.35, 1.875 * distance / 60, sqrt(5.773503 * distance / 180)))
        return cls(clocks, clocks, {s: p["clutch_release"] for s, p in points.items()},
                   offsets, delta, duration)

    def advance(self, points, clocks):
        # A missed clutch cycle or skipped control loop must not cause catch-up.
        if any(p["clutch_release"] != self.releases[s] or
               ((clocks[s] - self.last[s]) & 0xFFFFFFFF) > 200000 for s, p in points.items()):
            return None
        self.last = clocks
        elapsed = min((clocks[s] - self.start[s]) & 0xFFFFFFFF for s in points)
        u = min(1.0, elapsed / self.duration_us)
        weight = u**3 * (10 - 15 * u + 6 * u * u)
        return {s: tuple(b + floor(d * weight + .5) for b, d in zip(self.base[s], self.delta[s]))
                for s in points}, u == 1


class ScaledReader:
    """One reader per handle. Each arm has an independent alignment."""

    def __init__(self):
        self.anchors = {}
        self.interrupted = set()
        # A completed or cancelled hold stays inactive until an ordinary read.
        self._holds: dict[frozenset, _Blend | None] = {}
        self.fine = {}
        self._device_rate = False
        self._fine_samples = {}
        self._pressed = False
        self._clutch = False
        self._clutch_cycle = 0

    def enable_fine_mode(self, *, reach_ratio, target=None):
        if self.anchors:
            raise RuntimeError("请先停止跟随并重置缩放锚点")
        self.fine = {s: FineMode(s, reach_ratio=reach_ratio, target=1. if target is None else target) for s in SIDES}
        self._device_rate = target is None
        self._pressed = False

    def set_fine_pressed(self, pressed):
        if not self.fine or type(pressed) is not bool:
            raise ValueError("Enable fine mode and supply a boolean key state")
        self._pressed = pressed

    def set_clutch_pressed(self, pressed):
        if not self.fine or type(pressed) is not bool:
            raise ValueError("Enable fine mode and supply a boolean clutch state")
        if self._clutch and not pressed:
            self._clutch_cycle += 1
        self._clutch = pressed

    def _fine_output(self, data, sides, changes):
        # Stage both arms to avoid a partial update if either sample is invalid.
        result, staged = {}, {}
        clutch = self._clutch or bool(data.get("clutch_mask")) or any(
            data["arms"][s].get("clutch_held") for s in sides)
        for side in sides:
            p = data["arms"][side]
            scaler = copy(self.fine[side])
            if self._device_rate:
                scaler.set_target(data["fine"] / 100)
            clock = p["snapshot_time_us"]
            raw = tuple(v/100 for v in p["cdeg"])
            release = (self._clutch_cycle,p["clutch_release"])
            if side in changes:
                scaler.reset()
                stamp = 0.
            else:
                last = self._fine_samples[side]
                dt = ((clock-last) & 0xffffffff) / 1e6
                stamp = scaler.stamp + dt
            result[side] = scaler.update_degrees(
                raw, stamp=stamp, clutch=clutch, clutch_release=release,
                pressed=self._pressed or bool(p.get("fine_held")))
            staged[side] = scaler, clock
        for s,(scaler,sample) in staged.items():
            self.fine[s], self._fine_samples[s] = scaler,sample
        self.anchors.update(changes)
        self.interrupted.difference_update(changes)
        return result

    def _release(self, sides):
        for group in tuple(self._holds):
            if not group.isdisjoint(sides):
                del self._holds[group]

    def forget(self, side):
        self._release((side,))
        self._fine_samples.pop(side,None)
        self.anchors.pop(side, None)
        self.interrupted.discard(side)

    def interrupt(self, sides):
        self._release(sides)
        self.interrupted.update(self.anchors.keys() & set(sides))

    def _smooth(self, data, sides, offsets):
        group = frozenset(sides)
        points = {s: data["arms"][s] for s in sides}
        if any("snapshot_time_us" not in p or "clutch_release" not in p for p in points.values()):
            raise ConnectionError("平滑对齐需要更新并重启采集服务。")
        clocks = {s: p["snapshot_time_us"] for s, p in points.items()}
        if group not in self._holds:
            self._release(sides)
            self._holds[group] = _Blend.plan(points, offsets, clocks)
        blend = self._holds[group]
        if data.get("clutch_mask") or any(p.get("clutch_held") for p in points.values()):
            self._holds[group] = None
            return offsets
        if blend is None:
            return offsets
        step = blend.advance(points, clocks)
        if step is None:
            self._holds[group] = None
            return offsets
        updated, done = step
        if done:
            # Correct any remaining error from leader motion with a new segment.
            self._holds[group] = _Blend.plan(points, updated, clocks)
        return updated

    def output(self, data, sides, references, *, align=False, smooth=False):
        # Stage both sides. A missing or held arm must not move the other anchor.
        changes = {}
        offsets = {}
        for side in sides:
            point = data["arms"][side]
            identity = (references[side], data["boot"], point["epoch"])
            if align or side not in self.anchors:
                if self._clutch or point.get("clutch_held") or data.get("clutch_mask"):
                    raise ConnectionError("双臂离合已开启，请释放离合并核对姿态后再对齐。")
                offset = tuple(q * 100 - t for q, t in zip(point["cdeg"], point["total"]))
                changes[side] = (identity, offset)
            else:
                previous, offset = self.anchors[side]
                if previous != identity or side in self.interrupted:
                    raise ConnectionError("关节反馈中断或零位已改变，请暂停跟随并重新对齐。")
            offsets[side] = offset
        if self.fine:
            if smooth:
                raise ValueError("精细模式仅随手补差，不支持按时间对齐")
            return self._fine_output(data,sides,changes)
        if smooth:
            offsets = self._smooth(data, sides, offsets)
            for side in sides:
                identity, _ = changes[side] if side in changes else self.anchors[side]
                changes[side] = (identity, offsets[side])
        else:
            self._release(sides)
        result = {s: [(t + b) / 10000 for t, b in zip(data["arms"][s]["total"], offsets[s])]
                  for s in sides}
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
            gain = profile.fine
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
            "boot": str(profile.boot), "revision": profile.revision,
            "fine": profile.fine, "age": now - self.received,
            "clutch_mask": profile.clutch_mask,
            "arms": {side: {"epoch": point.epoch, "age": now - point.received,
                            "clutch_held": point.frame.clutch_held,
                            "fine_held": point.frame.fine_held,
                            "clutch_release": point.frame.clutch_release,
                            "snapshot_time_us": point.frame.snapshot_time_us,
                            "cdeg": point.frame.angle_cdeg[::-1], "total": point.total[::-1]}
                     for side, point in self._points.items()},
        }
