"""Build standard PiPER movable-gripper MJCF and physical lever-door scene from shared repo assets.

Zero dependency on Piper L or external private archives: directly derives from
locomotion_policy/sim2sim/assets/go2_piper_standard.xml.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import xml.etree.ElementTree as ET
import numpy as np

from . import contract as C


def _quat_from_rpy(roll: float, pitch: float, yaw: float) -> str:
    r, p, y = roll * 0.5, pitch * 0.5, yaw * 0.5
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    vals = (
        cr * cp * cy + sr * sp * sy,
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
    )
    return " ".join(f"{v:.8f}" for v in vals)


def _camera_xyaxes(cam_pos: np.ndarray, look_at: np.ndarray, up_hint: np.ndarray) -> str:
    forward = np.asarray(look_at, dtype=np.float64) - np.asarray(cam_pos, dtype=np.float64)
    forward = forward / max(float(np.linalg.norm(forward)), 1e-9)
    z_axis = -forward
    x_axis = np.cross(np.asarray(up_hint, dtype=np.float64), z_axis)
    x_axis = x_axis / max(float(np.linalg.norm(x_axis)), 1e-9)
    y_axis = np.cross(z_axis, x_axis)
    y_axis = y_axis / max(float(np.linalg.norm(y_axis)), 1e-9)
    return " ".join(f"{v:.6f}" for v in np.r_[x_axis, y_axis])


def build_standard_gripper_robot_xml(
    out_path: Path = C.DEFAULT_ROBOT_XML,
    source_xml: Path = C.STANDARD_BASE_XML,
    timestep: float = 0.002,
) -> Path:
    """Derive standard Go2 + PiPER with actuated parallel gripper (joint7/joint8) and dual depth cameras."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    src_dir = Path(source_xml).resolve().parent
    out_dir = out_path.resolve().parent

    tree = ET.parse(source_xml)
    root = tree.getroot()
    root.set("model", "go2_standard_piper_gripper")

    opt = root.find("option")
    if opt is None:
        opt = ET.SubElement(root, "option")
    opt.set("timestep", str(float(timestep)))
    opt.set("integrator", "implicitfast")
    opt.set("iterations", "80")

    # Rebase mesh file paths relatively so the generated XML stays portable across machines
    asset = root.find("asset")
    if asset is not None:
        for mesh in asset.findall("mesh"):
            rel_file = mesh.get("file")
            if rel_file:
                abs_mesh = (src_dir / rel_file).resolve()
                mesh.set("file", Path(os.path.relpath(abs_mesh, out_dir)).as_posix())

    # Add level wide-FOV head depth camera on Go2 base (sees BOTH 0.40m floor box and 0.83m door handle!)
    base = root.find(".//body[@name='base']")
    if base is None:
        raise RuntimeError(f"Missing 'base' body in {source_xml}")
    base.set("pos", "0 0 0.32")
    ET.SubElement(
        base,
        "camera",
        name="head_depth",
        pos="0.28 0.0 0.16",
        xyaxes=_camera_xyaxes(np.array([0.28, 0.0, 0.16]), np.array([1.28, 0.0, 0.16]), np.array([0.0, 0.0, 1.0])),
        fovy="74",
    )

    # Add wrist depth camera + attachment_site on link6 / gripper_base
    link6 = root.find(".//body[@name='link6']")
    gripper_base = root.find(".//body[@name='gripper_base']")
    if link6 is None or gripper_base is None:
        raise RuntimeError("Missing link6 or gripper_base in standard PiPER XML")

    cam_pos = np.array([-0.076, -0.025, 0.058])
    ET.SubElement(
        link6,
        "camera",
        name="wrist_depth",
        pos=" ".join(f"{v:.4f}" for v in cam_pos),
        xyaxes=_camera_xyaxes(cam_pos, np.array([0.0, 0.0, 0.16]), np.array([0.0, 1.0, 0.0])),
        fovy="75",
    )
    # Remove old tcp site if present and create precise attachment_site centered between finger pads
    for site in list(link6.findall("site")):
        if site.get("name") in ("tcp", "attachment_site"):
            link6.remove(site)
    ET.SubElement(gripper_base, "site", name="attachment_site", pos="0 0 0.115", size="0.008", rgba="0 1 0 0.8")

    # Convert fixed link7/link8 into actuated parallel sliding fingers matching standard PiPER URDF:
    # joint7: origin (0, 0, 0.1358), rpy=(+pi/2, 0, 0), axis=(0, 0, 1), range=[0, 0.035] -> slides along -y
    # joint8: origin (0, 0, 0.1358), rpy=(+pi/2, 0, -pi), axis=(0, 0, -1), range=[-0.035, 0] -> slides along +y
    link7 = gripper_base.find("body[@name='link7']")
    link8 = gripper_base.find("body[@name='link8']")
    if link7 is None or link8 is None:
        raise RuntimeError("Missing link7/link8 in standard PiPER XML")

    link7.set("pos", "0 0 0.1358")
    link7.set("quat", _quat_from_rpy(math.pi / 2.0, 0.0, 0.0))
    ET.SubElement(
        link7,
        "joint",
        name="joint7",
        type="slide",
        axis="0 0 1",
        range=f"0 {C.GRIPPER_OPEN_M:.4f}",
        damping="1.5",
        armature="0.002",
        frictionloss="0.05",
    )
    for g in link7.findall("geom"):
        if g.get("contype") == "1":
            g.set("name", "finger_left_pad")
            g.set("friction", "1.4 0.02 0.002")
            g.set("condim", "4")

    link8.set("pos", "0 0 0.1358")
    link8.set("quat", _quat_from_rpy(math.pi / 2.0, 0.0, -math.pi))
    ET.SubElement(
        link8,
        "joint",
        name="joint8",
        type="slide",
        axis="0 0 -1",
        range=f"{-C.GRIPPER_OPEN_M:.4f} 0",
        damping="1.5",
        armature="0.002",
        frictionloss="0.05",
    )
    for g in link8.findall("geom"):
        if g.get("contype") == "1":
            g.set("name", "finger_right_pad")
            g.set("friction", "1.4 0.02 0.002")
            g.set("condim", "4")

    # Couple joint8 = -joint7 symmetrically via equality constraint
    eq = root.find("equality")
    if eq is None:
        eq = ET.SubElement(root, "equality")
    ET.SubElement(
        eq,
        "joint",
        name="gripper_couple",
        joint1="joint8",
        joint2="joint7",
        polycoef="0 -1 0 0 0",
        solref="0.004 1",
        solimp="0.99 0.999 0.001",
    )

    # Exclude finger-to-finger self-collision when closed
    contact = root.find("contact")
    if contact is None:
        contact = ET.SubElement(root, "contact")
    ET.SubElement(contact, "exclude", body1="link7", body2="link8")

    # Replace arm position actuators with torque motors (so controller applies gravity-compensated PD)
    # and add gripper motor on joint7.
    actuator = root.find("actuator")
    if actuator is None:
        raise RuntimeError("Missing actuator section in standard PiPER XML")
    for elem in list(actuator):
        if elem.get("joint") in C.ARMS or elem.get("name") in C.ARMS:
            actuator.remove(elem)
    for jname in C.ARMS:
        ET.SubElement(
            actuator,
            "motor",
            name=jname,
            joint=jname,
            gear="1",
            ctrlrange=f"{-C.ARM_TORQUE_LIMIT:.1f} {C.ARM_TORQUE_LIMIT:.1f}",
        )
    ET.SubElement(
        actuator,
        "motor",
        name="gripper",
        joint="joint7",
        gear="1",
        ctrlrange=f"{-C.GRIPPER_FORCE_LIMIT:.1f} {C.GRIPPER_FORCE_LIMIT:.1f}",
    )

    ET.indent(root)
    ET.ElementTree(root).write(out_path, encoding="unicode")
    return out_path


def build_door_scene_xml(
    out_path: Path = C.DEFAULT_DOOR_SCENE_XML,
    robot_xml: Path = C.DEFAULT_ROBOT_XML,
    params: C.DoorSceneParams | None = None,
) -> Path:
    """Build complete MuJoCo scene combining standard Go2+PiPER gripper and physical latched lever door."""
    p = params if params is not None else C.DoorSceneParams()
    robot_xml = Path(robot_xml)
    if not robot_xml.is_file():
        build_standard_gripper_robot_xml(robot_xml)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rel_robot = Path(os.path.relpath(robot_xml.resolve(), out_path.resolve().parent)).as_posix()

    scene = ET.Element("mujoco", model="go2_standard_piper_door_scene")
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
        texrepeat="12 12",
        texuniform="true",
        reflectance="0.05",
    )
    ET.SubElement(asset, "material", name="door_paint", rgba="0.46 0.30 0.16 1")
    ET.SubElement(asset, "material", name="frame_mat", rgba="0.18 0.20 0.22 1")
    ET.SubElement(asset, "material", name="handle_metal", rgba="0.72 0.74 0.77 1", specular="0.7", shininess="0.8")

    w = ET.SubElement(scene, "worldbody")
    ET.SubElement(w, "light", pos="0.5 -1.5 3.2", dir="-0.1 0.3 -1", directional="true")
    ET.SubElement(w, "light", pos="2.0 1.5 3.0", dir="-0.3 -0.2 -1", directional="true", diffuse="0.35 0.35 0.35")
    ET.SubElement(
        w,
        "geom",
        name="ground",
        type="plane",
        size="0 0 0.05",
        material="floor_mat",
        friction="0.9 0.01 0.001",
    )

    x = float(p.door_x)
    y = float(p.door_y)
    door_yaw = float(p.door_yaw_rad)
    width = float(p.door_width)
    height = float(p.door_height)
    hy = width * 0.5
    handle_y_from_hinge = p.resolved_handle_y_from_hinge()

    # Entire doorway (frame + hinged door + lever handle) lives inside door_frame body so any (x, y, yaw) works!
    frame = ET.SubElement(
        w,
        "body",
        name="door_frame",
        pos=f"{x:.4f} {y:.4f} 0",
        quat=_quat_from_rpy(0.0, 0.0, door_yaw),
    )

    # Door frame (left/right jambs + header) in door_frame local coordinates
    for tag, y_pos in (("frame_right", -hy - 0.05), ("frame_left", hy + 0.07)):
        ET.SubElement(
            frame,
            "geom",
            name=tag,
            type="box",
            pos=f"0 {y_pos:.4f} {height / 2.0:.4f}",
            size=f"0.045 0.03 {height / 2.0:.4f}",
            material="frame_mat",
        )
    ET.SubElement(
        frame,
        "geom",
        name="frame_top",
        type="box",
        pos=f"0 0.01 {height + 0.03:.4f}",
        size=f"0.045 {hy + 0.11:.4f} 0.03",
        material="frame_mat",
    )

    # Door leaf hinged at (0, +hy, 0) in door_frame: positive z-rotation swings leaf toward +x_door (push open!)
    door = ET.SubElement(frame, "body", name="door", pos=f"0 {hy:.4f} 0")
    ET.SubElement(
        door,
        "joint",
        name="door_hinge",
        type="hinge",
        axis="0 0 1",
        range=f"0 {p.door_open_limit_rad:.4f}",
        damping=f"{p.door_damping:.4f}",
        frictionloss=f"{p.door_frictionloss:.4f}",
        stiffness="0",
        springref="0",
        armature="0.03",
    )
    ET.SubElement(
        door,
        "geom",
        name="door_panel",
        type="box",
        pos=f"0 {-width / 2.0:.4f} {height / 2.0:.4f}",
        size=f"0.022 {width / 2.0 - 0.008:.4f} {height / 2.0 - 0.02:.4f}",
        mass=f"{p.door_mass:.3f}",
        material="door_paint",
        friction="0.7 0.01 0.001",
    )

    # Horizontal lever handle on -x side of door; negative x-rotation presses lever downward
    lever = ET.SubElement(
        door,
        "body",
        name="handle",
        pos=f"{p.handle_x_offset:.4f} {handle_y_from_hinge:.4f} {p.handle_height:.4f}",
    )
    ET.SubElement(
        lever,
        "joint",
        name="handle_hinge",
        type="hinge",
        axis="1 0 0",
        range="-0.65 0.05",
        stiffness=f"{p.handle_stiffness:.4f}",
        springref="0",
        damping=f"{p.handle_damping:.4f}",
        armature="0.002",
    )
    ET.SubElement(
        lever,
        "geom",
        name="handle_hub",
        type="cylinder",
        pos="0 0 0",
        size="0.025 0.022",
        quat="0.70710678 0 0.70710678 0",
        mass="0.08",
        material="handle_metal",
    )
    ET.SubElement(
        lever,
        "geom",
        name="handle_lever",
        type="capsule",
        fromto=f"0 0 0 0 {p.handle_lever_length:.4f} 0",
        size=f"{p.handle_radius:.4f}",
        mass="0.10",
        material="handle_metal",
        friction="1.4 0.03 0.003",
        condim="4",
    )
    ET.SubElement(
        lever,
        "site",
        name="handle_grasp",
        pos=f"0 {p.handle_grasp_offset:.4f} 0",
        size="0.008",
        rgba="1 0.2 0.2 0.8",
    )

    # Physical latch equality constraint: holds door_hinge=0 until handle is genuinely grasped & depressed
    eq = ET.SubElement(scene, "equality")
    ET.SubElement(
        eq,
        "joint",
        name="physical_latch",
        joint1="door_hinge",
        polycoef="0 0 0 0 0",
        active="true",
        solref="0.004 1",
        solimp="0.99 0.999 0.001",
    )

    ET.indent(scene)
    ET.ElementTree(scene).write(out_path, encoding="unicode")
    return out_path
