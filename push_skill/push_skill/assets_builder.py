"""Build standard PiPER + free 6-DoF box MuJoCo scene for forward/left/right pushing."""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from . import contract as C

# Reuse standard PiPER movable-gripper XML builder from door_skill
DOOR_SKILL_DIR = C.REPO_ROOT / "door_skill"
if str(DOOR_SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(DOOR_SKILL_DIR))
from door_skill.assets_builder import build_standard_gripper_robot_xml  # noqa: E402


def build_box_scene_xml(
    out_path: Path = C.DEFAULT_BOX_SCENE_XML,
    robot_xml: Path = C.DEFAULT_ROBOT_XML,
    params: C.BoxSceneParams | None = None,
) -> Path:
    """Build MuJoCo scene with standard Go2+PiPER and a free rigid-body box (zero box actuators/welds)."""
    p = params if params is not None else C.BoxSceneParams()
    robot_xml = Path(robot_xml)
    build_standard_gripper_robot_xml(robot_xml, source_xml=C.STANDARD_BASE_XML, timestep=0.002)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rel_robot = Path(os.path.relpath(robot_xml.resolve(), out_path.resolve().parent)).as_posix()

    scene = ET.Element("mujoco", model="go2_standard_piper_box_push_scene")
    ET.SubElement(scene, "include", file=rel_robot)
    ET.SubElement(scene, "option", timestep="0.002", gravity="0 0 -9.81", iterations="80")

    vis = ET.SubElement(scene, "visual")
    ET.SubElement(vis, "global", offwidth="1280", offheight="720")
    ET.SubElement(vis, "map", znear="0.01", zfar="20")
    ET.SubElement(vis, "headlight", ambient="0.48 0.48 0.48", diffuse="0.65 0.65 0.65")

    asset = ET.SubElement(scene, "asset")
    ET.SubElement(
        asset,
        "texture",
        name="grid_tex",
        type="2d",
        builtin="checker",
        width="512",
        height="512",
        rgb1="0.58 0.61 0.65",
        rgb2="0.46 0.49 0.53",
    )
    ET.SubElement(
        asset,
        "material",
        name="floor_mat",
        texture="grid_tex",
        texrepeat="16 16",
        texuniform="true",
        reflectance="0.05",
    )
    ET.SubElement(asset, "material", name="box_cardboard", rgba="0.76 0.56 0.32 1")
    ET.SubElement(asset, "material", name="target_mat", rgba="0.18 0.75 0.35 0.45")

    w = ET.SubElement(scene, "worldbody")
    ET.SubElement(w, "light", pos="0.5 -2.0 3.5", dir="-0.1 0.3 -1", directional="true")
    ET.SubElement(w, "light", pos="2.5 2.0 3.5", dir="-0.3 -0.2 -1", directional="true", diffuse="0.35 0.35 0.35")
    ET.SubElement(
        w,
        "geom",
        name="ground",
        type="plane",
        size="0 0 0.05",
        material="floor_mat",
        friction="0.9 0.01 0.001",
    )

    sx, sy, sz = (float(v) for v in p.box_size_xyz)
    bx, by = float(p.box_pos_xy[0]), float(p.box_pos_xy[1])
    bz = sz * 0.5

    # Purely visual target zone on the floor (contype=0, conaffinity=0) to make push direction unmistakable in videos
    yaw = C.PUSH_DIRECTIONS.get(p.push_direction, 0.0)
    dx_t = math.cos(yaw) * float(p.target_push_dist_m)
    dy_t = math.sin(yaw) * float(p.target_push_dist_m)
    ET.SubElement(
        w,
        "geom",
        name="target_zone_visual",
        type="box",
        pos=f"{bx + dx_t:.4f} {by + dy_t:.4f} 0.002",
        size=f"{sx * 0.5:.4f} {sy * 0.5:.4f} 0.002",
        material="target_mat",
        contype="0",
        conaffinity="0",
    )

    # Free 6-DoF rigid box (no actuators, no weld — 100% contact dynamics)
    box = ET.SubElement(w, "body", name="box", pos=f"{bx:.4f} {by:.4f} {bz:.4f}")
    ET.SubElement(box, "freejoint", name="box_freejoint")
    ET.SubElement(
        box,
        "geom",
        name="box_geom",
        type="box",
        size=f"{sx * 0.5:.4f} {sy * 0.5:.4f} {sz * 0.5:.4f}",
        mass=f"{p.box_mass:.3f}",
        material="box_cardboard",
        friction=f"{p.box_friction:.4f} 0.005 0.0001",
        condim="4",
    )

    ET.indent(scene)
    ET.ElementTree(scene).write(out_path, encoding="unicode")
    return out_path
