"""Forward kinematics for the OmniLink Lite bundled URDF."""
from functools import lru_cache
from math import cos, hypot, isfinite, radians, sin
from pathlib import Path
from xml.etree import ElementTree

from ._native import forward_pose, library
from .models import BUNDLED_URDF, MODEL_FILE, current_model
from .protocol import AXES, SIDES


def _multiply(left, right):
    x, y, z, w = left
    a, b, c, d = right
    return (
        w*a + x*d + y*c - z*b,
        w*b - x*c + y*d + z*a,
        w*c + x*b - y*a + z*d,
        w*d - x*a - y*b - z*c,
    )


def _rotate(quaternion, vector):
    x, y, z, w = quaternion
    return _multiply(_multiply(quaternion, (*vector, 0)), (-x, -y, -z, w))[:3]


def _axis_rotation(axis, angle):
    return (*(component * sin(angle / 2) for component in axis), cos(angle / 2))


@lru_cache(maxsize=16)
def _chain(side, urdf, tip=None):
    root = ElementTree.parse(urdf).getroot()
    joints = {joint.get("name"): joint for joint in root.findall("joint")}
    names = [f"{side}_arm_base_joint", *(f"{side}_joint_{index}" for index in range(1, AXES + 1))]
    if tip is not None:
        # Follow fixed descendants of J7 only. A missing TCP must never fall back to J7.
        by_child = {joint.find("child").get("link"): joint for joint in joints.values()}
        suffix = []
        child = tip
        while child != f"{side}_link_{AXES}":
            joint = by_child.get(child)
            if joint is None or joint.get("type") != "fixed" or joint.get("name") in suffix:
                raise ValueError(f"Expected a fixed {side} TCP in {urdf}: {tip!r}")
            suffix.append(joint.get("name"))
            child = joint.find("parent").get("link")
        names.extend(reversed(suffix))
    chain = []
    parent = "base_link"
    for index, name in enumerate(names):
        joint = joints[name]
        if joint.find("parent").get("link") != parent:
            raise ValueError(f"Unexpected parent link for {name}")
        parent = joint.find("child").get("link")
        origin = joint.find("origin")
        xyz = tuple(map(float, origin.get("xyz", "0 0 0").split()))
        roll, pitch, yaw = map(float, origin.get("rpy", "0 0 0").split())
        if len(xyz) != 3 or not all(map(isfinite, (*xyz, roll, pitch, yaw))):
            raise ValueError(f"Invalid origin for {name}")
        rotation = _multiply(_multiply(_axis_rotation((0, 0, 1), yaw),
                                       _axis_rotation((0, 1, 0), pitch)),
                             _axis_rotation((1, 0, 0), roll))
        axis = None
        if 1 <= index <= AXES:
            if joint.get("type") not in ("revolute", "continuous"):
                raise ValueError(f"Unexpected joint type for {name}")
            xyz_axis = tuple(map(float, joint.find("axis").get("xyz").split()))
            length = hypot(*xyz_axis)
            if len(xyz_axis) != 3 or not isfinite(length) or length == 0:
                raise ValueError(f"Invalid axis for {name}")
            axis = tuple(component / length for component in xyz_axis)
        elif joint.get("type") != "fixed":
            raise ValueError(f"Unexpected joint type for {name}")
        chain.append((xyz, rotation, axis))
    return parent, chain


def forward_kinematics(side, angles_deg, *, urdf=None, tip=None):
    """Return J7 or a named fixed descendant in base_link. Input is J1–J7 in degrees."""
    if side not in SIDES:
        raise ValueError("Expected left or right")
    angles = tuple(angles_deg)
    if len(angles) != AXES or any(
        not isinstance(angle, (int, float)) or isinstance(angle, bool) or not isfinite(angle)
        for angle in angles
    ):
        raise ValueError("Expected seven finite joint angles in degrees")

    if urdf is None and (active := current_model()) is not None:
        urdf = active[2] / MODEL_FILE
    link, chain = _chain(side, Path(urdf) if urdf is not None else BUNDLED_URDF, tip)
    if urdf is None and tip is None:
        try:
            native = library()
        except OSError:
            native = None
        if native is not None:
            position, orientation = forward_pose(native, side, angles)
            return {"base_frame": "base_link", "end_frame": link,
                    "position_m": position, "orientation_xyzw": orientation}
    position = (0.0, 0.0, 0.0)
    orientation = (0.0, 0.0, 0.0, 1.0)
    for index, (xyz, origin, axis) in enumerate(chain):
        position = tuple(a + b for a, b in zip(position, _rotate(orientation, xyz)))
        orientation = _multiply(orientation, origin)
        if axis is not None:
            orientation = _multiply(orientation, _axis_rotation(axis, radians(angles[index - 1] % 360)))
    norm = hypot(*orientation)
    return {
        "base_frame": "base_link", "end_frame": link,
        "position_m": position, "orientation_xyzw": tuple(value / norm for value in orientation),
    }
