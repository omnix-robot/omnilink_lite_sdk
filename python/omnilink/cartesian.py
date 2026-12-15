# SPDX-License-Identifier: BSD-3-Clause
"""Incremental TCP targets, independent of the follower and its IK backend."""
from math import atan2, hypot, isfinite

from .kinematics import _axis_rotation, _multiply, _rotate


def _vector(values, n):
    v = tuple(float(x) for x in values)
    if len(v) != n or not all(map(isfinite, v)):
        raise ValueError(f"Expected {n} finite coordinates")
    return v


def _unit(q):
    q = _vector(q, 4)
    n = hypot(*q)
    if not isfinite(n) or n < 1e-12:
        raise ValueError("Invalid quaternion")
    return tuple(x / n for x in q)


def _inverse(q):
    return -q[0], -q[1], -q[2], q[3]


def _pose(value):
    return _vector(value["position_m"], 3), _unit(value["orientation_xyzw"])


class CartesianScaler:
    """One incremental target per arm. Input/output poses use metres and XYZW.

    mapping_xyzw rotates vectors from the leader base into the follower base.
    Each sample must refer to the same physical TCP and coordinate frame.
    """

    def __init__(self, *, mapping_xyzw=(0., 0., 0., 1.)):
        self._map = _unit(mapping_xyzw)
        self.reset()

    def reset(self):
        self._previous = self._target = None
        self._held = False
        self._release = None

    @property
    def engaged(self):
        return self._target is not None

    @property
    def target(self):
        if not self.engaged:
            raise RuntimeError("Engage with measured poses first")
        p, q = self._target
        return {"position_m": p, "orientation_xyzw": q}

    def engage(self, leader, follower, *, held=False, release=None):
        """Start at the measured follower pose without moving either arm."""
        if held:
            raise ValueError("Release the clutch before engaging")
        self._previous, self._target = _pose(leader), _pose(follower)
        self._release, self._held = release, False
        return self.target

    def accept(self, applied):
        """Replace an unreachable target with the pose actually accepted by the controller."""
        if not self.engaged:
            raise RuntimeError("Engage before accepting a command")
        self._target = _pose(applied)

    def step(self, leader, *, gain, rotation_gain=1., held=False, release=None):
        """Scale new motion only. Feed every fresh sample, including during a hold."""
        if not self.engaged:
            raise RuntimeError("Engage with measured poses first")
        if not (0 <= gain <= 1 and 0 <= rotation_gain <= 1):
            raise ValueError("Expected gains in [0, 1]")
        if (release is None) != (self._release is None):
            self.reset()
            raise ConnectionError("Clutch metadata changed. Re-engage.")
        p, q = _pose(leader)
        last_p, last_q = self._previous
        if not (held or self._held or release != self._release):
            pos, rot = self._target
            if p != last_p and gain:
                delta = _rotate(self._map, tuple(a-b for a, b in zip(p, last_p)))
                pos = _vector((x + gain*d for x, d in zip(pos, delta)), 3)
            if q != last_q and rotation_gain:
                # Spatial (base-frame) shortest rotation; q and -q are equivalent.
                dq = _multiply(q, _inverse(last_q))
                if dq[3] < 0:
                    dq = tuple(-v for v in dq)
                s = hypot(*dq[:3])
                if s > 1e-14:
                    axis = _rotate(self._map, tuple(v/s for v in dq[:3]))
                    angle = 2 * atan2(s, dq[3]) * rotation_gain
                    rot = _unit(_multiply(_axis_rotation(axis, angle), rot))
            self._target = pos, rot
        self._previous = p, q
        self._held, self._release = held, release
        return self.target
