"""Generate the native kinematics chain from the workbench URDF."""

import sys
from math import cos, hypot, sin
from pathlib import Path
from xml.etree import ElementTree


def vector(element, field, default="0 0 0"):
    x, y, z = map(float, element.get(field, default).split())
    return x, y, z


def initializer(values):
    return "{" + ", ".join(map(repr, values)) + "}"


def model(path):
    joints = {joint.attrib["name"]: joint for joint in ElementTree.parse(path).getroot().findall("joint")}
    yield "static const struct joint model[2][8] = {"
    for side in ("right", "left"):
        parent = "base_link"
        yield "    {"
        names = [f"{side}_arm_base_joint", *(f"{side}_joint_{i}" for i in range(1, 8))]
        for index, name in enumerate(names):
            joint = joints[name]
            types = ("revolute", "continuous") if index else ("fixed",)
            if joint.find("parent").attrib["link"] != parent or joint.attrib["type"] not in types:
                raise ValueError(f"Unexpected chain at {name}")
            parent = joint.find("child").attrib["link"]
            origin = joint.find("origin")
            x, y, z = (angle / 2 for angle in vector(origin, "rpy"))
            a, b, c = cos(x), cos(y), cos(z)
            u, v, w = sin(x), sin(y), sin(z)
            rotation = (u*b*c - a*v*w, a*v*c + u*b*w, a*b*w - u*v*c, a*b*c + u*v*w)
            axis = (0, 0, 0)
            if index:
                direction = vector(joint.find("axis"), "xyz")
                axis = tuple(component / hypot(*direction) for component in direction)
            yield "        {" + ", ".join(map(initializer, (vector(origin, "xyz"), rotation, axis))) + "},"
        yield "    },"
    yield "};"


if __name__ == "__main__":
    Path(sys.argv[2]).write_text("\n".join(model(sys.argv[1])) + "\n", encoding="ascii")
