"""MuJoCo physical door-opening simulation, multi-seed evaluation, and MP4 recording for DoorSkill."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys

os.environ.setdefault("MUJOCO_GL", "egl")

import imageio.v2 as imageio
import mujoco
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from door_skill import (  # noqa: E402
    ARMS,
    CONTROL_DT,
    DEFAULT_DOOR_SCENE_XML,
    DEFAULT_LOCOMOTION_POLICY_DIR,
    DEFAULT_ROBOT_XML,
    GRIPPER_OPEN_M,
    HOME_ARM,
    HOME_LEGS,
    LEGS,
    DoorRobotState,
    DoorSceneParams,
    DoorSkill,
    DoorTarget,
    DoorTeacherConfig,
    build_door_scene_xml,
    build_standard_gripper_robot_xml,
)
from door_skill import contract as C  # noqa: E402


def _body_com_vel_in_base(model: mujoco.MjModel, data: mujoco.MjData, base_id: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Match locomotion_policy ABI: root COM linear vel, angular vel, and gravity in base frame."""
    rot = data.xmat[base_id].reshape(3, 3)
    v6 = np.zeros(6, dtype=np.float64)
    mujoco.mj_objectVelocity(model, data, mujoco.mjtObj.mjOBJ_BODY, base_id, v6, 0)
    ang_b = rot.T @ v6[:3]
    lin_b = rot.T @ v6[3:]
    grav_b = rot.T @ np.array([0.0, 0.0, -1.0], dtype=np.float64)
    return lin_b, ang_b, grav_b


def _depth_pip(depth_m: np.ndarray, d_min: float, d_max: float, out_h: int = 128, out_w: int = 176) -> np.ndarray:
    norm = np.clip((depth_m - d_min) / max(d_max - d_min, 1e-6), 0.0, 1.0)
    u8 = (norm * 255.0).astype(np.uint8)
    ys = np.linspace(0, u8.shape[0] - 1, out_h).astype(int)
    xs = np.linspace(0, u8.shape[1] - 1, out_w).astype(int)
    g = u8[np.ix_(ys, xs)]
    return np.stack([g, g, g], axis=-1)


def sample_random_door_params(rng: np.random.Generator) -> DoorSceneParams:
    """Sample diverse randomized doorway geometry and dynamics to stress-test privileged IK generalization."""
    door_width = float(rng.uniform(0.80, 1.05))
    return DoorSceneParams(
        door_x=float(rng.uniform(0.90, 1.25)),
        door_y=float(rng.uniform(-0.15, 0.15)),
        door_yaw_rad=float(rng.uniform(-math.radians(20.0), math.radians(20.0))),
        door_width=door_width,
        door_mass=float(rng.uniform(6.0, 15.0)),
        door_damping=float(rng.uniform(0.05, 1.80)),
        door_frictionloss=float(rng.uniform(0.02, 0.50)),
        handle_height=float(rng.uniform(0.74, 0.94)),
        handle_stiffness=float(rng.uniform(0.8, 2.4)),
    )


def run_episode(
    seed: int = 0,
    max_seconds: float = 42.0,
    scene_params: DoorSceneParams | None = None,
    randomize_pose: bool = True,
    randomize_domain: bool = False,
    video_path: Path | None = None,
    show_depth_pip: bool = True,
    backend: str = "auto",
) -> dict:
    """Run one complete physical door-opening rollout in MuJoCo (zero shortcuts, real contact latch)."""
    rng = np.random.default_rng(seed)
    p = scene_params if scene_params is not None else (sample_random_door_params(rng) if randomize_domain else DoorSceneParams())
    build_standard_gripper_robot_xml(DEFAULT_ROBOT_XML)
    scene_xml = build_door_scene_xml(DEFAULT_DOOR_SCENE_XML, DEFAULT_ROBOT_XML, params=p)
    model = mujoco.MjModel.from_xml_path(str(scene_xml))
    data = mujoco.MjData(model)

    base_id = model.body("base").id
    door_frame_id = model.body("door_frame").id
    door_body_id = model.body("door").id
    site_tcp_id = model.site("attachment_site").id
    site_handle_id = model.site("handle_grasp").id
    door_hinge_q = model.joint("door_hinge").qposadr[0]
    handle_hinge_q = model.joint("handle_hinge").qposadr[0]
    latch_eq_id = model.equality("physical_latch").id
    j7_q = model.joint("joint7").qposadr[0]
    j7_v = model.joint("joint7").dofadr[0]
    j8_q = model.joint("joint8").qposadr[0]

    leg_q_ids = np.array([model.joint(n).qposadr[0] for n in LEGS], dtype=int)
    leg_v_ids = np.array([model.joint(n).dofadr[0] for n in LEGS], dtype=int)
    leg_act_ids = np.array([model.actuator(n).id for n in LEGS], dtype=int)
    arm_q_ids = np.array([model.joint(n).qposadr[0] for n in ARMS], dtype=int)
    arm_v_ids = np.array([model.joint(n).dofadr[0] for n in ARMS], dtype=int)
    arm_act_ids = np.array([model.actuator(n).id for n in ARMS], dtype=int)
    grip_act_id = model.actuator("gripper").id

    pad_l_id = model.geom("finger_left_pad").id
    pad_r_id = model.geom("finger_right_pad").id
    handle_geom_ids = {model.geom("handle_lever").id, model.geom("handle_hub").id}

    def _on_robot(bid: int) -> bool:
        while bid > 0:
            if bid == base_id:
                return True
            bid = int(model.body_parentid[bid])
        return False

    robot_coll_geoms = [
        g for g in range(model.ngeom) if model.geom_contype[g] and _on_robot(int(model.geom_bodyid[g]))
    ]

    # Reset robot in front of the closed latched door (wide randomization when randomize_domain=True)
    mujoco.mj_resetData(model, data)
    u_fwd = np.array([math.cos(p.door_yaw_rad), math.sin(p.door_yaw_rad)], dtype=np.float64)
    u_left = np.array([-math.sin(p.door_yaw_rad), math.cos(p.door_yaw_rad)], dtype=np.float64)
    door_center_xy = np.array([p.door_x, p.door_y], dtype=np.float64)
    if randomize_domain:
        stand_back = float(rng.uniform(0.85, 1.15))
        lat_off = float(rng.uniform(-0.28, 0.15))
        start_xy = door_center_xy - u_fwd * stand_back + u_left * lat_off
        start_x, start_y = float(start_xy[0]), float(start_xy[1])
        start_yaw = p.door_yaw_rad + float(rng.uniform(-math.radians(22.0), math.radians(22.0)))
    else:
        start_x = 0.05 + (float(rng.uniform(-0.08, 0.08)) if randomize_pose else 0.0)
        start_y = -0.175 + (float(rng.uniform(-0.06, 0.06)) if randomize_pose else 0.0)
        start_yaw = float(rng.uniform(-0.10, 0.10)) if randomize_pose else 0.0
    data.qpos[0:3] = [start_x, start_y, 0.31]
    data.qpos[3:7] = [math.cos(start_yaw * 0.5), 0.0, 0.0, math.sin(start_yaw * 0.5)]
    data.qpos[leg_q_ids] = HOME_LEGS
    data.qpos[arm_q_ids] = HOME_ARM
    data.qpos[j7_q] = GRIPPER_OPEN_M
    data.qpos[j8_q] = -GRIPPER_OPEN_M
    data.eq_active[latch_eq_id] = 1
    mujoco.mj_forward(model, data)

    # Short stand settle (0.5 s) with stiff PD so feet settle before policy starts
    substeps = int(round(CONTROL_DT / model.opt.timestep))  # 10 substeps at 2 ms
    for _ in range(25):
        for _ in range(substeps):
            data.ctrl[leg_act_ids] = np.clip(
                60.0 * (HOME_LEGS - data.qpos[leg_q_ids]) - 5.0 * data.qvel[leg_v_ids],
                model.actuator_ctrlrange[leg_act_ids, 0],
                model.actuator_ctrlrange[leg_act_ids, 1],
            )
            data.ctrl[arm_act_ids] = np.clip(
                C.ARM_KP * (HOME_ARM - data.qpos[arm_q_ids])
                - C.ARM_KD * data.qvel[arm_v_ids]
                + data.qfrc_bias[arm_v_ids],
                model.actuator_ctrlrange[arm_act_ids, 0],
                model.actuator_ctrlrange[arm_act_ids, 1],
            )
            data.ctrl[grip_act_id] = float(
                np.clip(
                    C.GRIPPER_KP * (GRIPPER_OPEN_M - data.qpos[j7_q]) - C.GRIPPER_KD * data.qvel[j7_v],
                    -C.GRIPPER_FORCE_LIMIT,
                    C.GRIPPER_FORCE_LIMIT,
                )
            )
            mujoco.mj_step(model, data)

    skill = DoorSkill(
        kinematics_model=model,
        locomotion_policy_dir=DEFAULT_LOCOMOTION_POLICY_DIR,
        teacher_cfg=DoorTeacherConfig(),
        backend=backend,
    )
    skill.reset(arm_q_init=data.qpos[arm_q_ids])

    # Physical grasp & latch state
    unlocked = False
    grasp_hold_s = 0.0
    grasp_valid = False
    grasp_ever_valid = False
    bilateral = False
    finger_forces = np.zeros(2, dtype=np.float64)
    max_door_angle = 0.0
    max_handle_down = 0.0
    max_finger_force = 0.0

    renderer = None
    depth_renderer = None
    writer = None
    cam = None
    if video_path is not None:
        video_path = Path(video_path)
        video_path.parent.mkdir(parents=True, exist_ok=True)
        renderer = mujoco.Renderer(model, height=720, width=1280)
        if show_depth_pip:
            depth_renderer = mujoco.Renderer(model, height=96, width=128)
        writer = imageio.get_writer(str(video_path), fps=25, codec="libx264", quality=8)
        cam = mujoco.MjvCamera()
        cam.lookat[:] = [0.75, -0.08, 0.68]
        cam.distance = 2.65
        cam.azimuth = 45
        cam.elevation = -20

    n_steps = int(round(max_seconds / CONTROL_DT))
    failure = None
    last_info: dict = {}

    try:
        for step_i in range(n_steps):
            lin_b, ang_b, grav_b = _body_com_vel_in_base(model, data, base_id)
            rear_x = min(float(data.geom_xpos[g, 0] - model.geom_rbound[g]) for g in robot_coll_geoms)
            door_center_live = data.xpos[door_frame_id][:2].copy()
            rear_along_door = min(
                float(np.dot(data.geom_xpos[g, :2] - door_center_live, u_fwd) - model.geom_rbound[g])
                for g in robot_coll_geoms
            )

            state = DoorRobotState(
                base_pos_w=data.qpos[0:3].copy(),
                base_quat_wxyz=data.qpos[3:7].copy(),
                lin_vel_b=lin_b,
                ang_vel_b=ang_b,
                gravity_b=grav_b,
                leg_pos=data.qpos[leg_q_ids].copy(),
                leg_vel=data.qvel[leg_v_ids].copy(),
                arm_pos=data.qpos[arm_q_ids].copy(),
                arm_vel=data.qvel[arm_v_ids].copy(),
                gripper_pos=float(data.qpos[j7_q]),
                tcp_pos_w=data.site_xpos[site_tcp_id].copy(),
                tcp_rot_w=data.site_xmat[site_tcp_id].reshape(3, 3).copy(),
            )
            target = DoorTarget(
                handle_grasp_pos_w=data.site_xpos[site_handle_id].copy(),
                hinge_pos_w=data.xpos[door_body_id].copy(),
                door_angle_rad=float(data.qpos[door_hinge_q]),
                handle_angle_rad=float(data.qpos[handle_hinge_q]),
                bilateral_contact=bilateral,
                grasp_valid=grasp_valid,
                latch_unlocked=unlocked,
                finger_forces_n=(float(finger_forces[0]), float(finger_forces[1])),
                rear_robot_x_w=rear_x,
                door_frame_yaw_rad=float(p.door_yaw_rad),
                door_center_xy_w=door_center_live,
                door_width_m=float(p.door_width),
                handle_grasp_offset_m=float(p.handle_grasp_offset),
                rear_robot_along_door_m=rear_along_door,
            )

            leg_target, arm_target, grip_target, info = skill.step_teacher(state, target, data.qpos)
            last_info = info

            # Step 20 ms physics (10 x 2 ms substeps) with genuine physical contact tracking
            for _ in range(substeps):
                data.ctrl[leg_act_ids] = np.clip(
                    C.LEG_KP * (leg_target - data.qpos[leg_q_ids]) - C.LEG_KD * data.qvel[leg_v_ids],
                    model.actuator_ctrlrange[leg_act_ids, 0],
                    model.actuator_ctrlrange[leg_act_ids, 1],
                )
                data.ctrl[arm_act_ids] = np.clip(
                    C.ARM_KP * (arm_target - data.qpos[arm_q_ids])
                    - C.ARM_KD * data.qvel[arm_v_ids]
                    + data.qfrc_bias[arm_v_ids],
                    model.actuator_ctrlrange[arm_act_ids, 0],
                    model.actuator_ctrlrange[arm_act_ids, 1],
                )
                data.ctrl[grip_act_id] = float(
                    np.clip(
                        C.GRIPPER_KP * (grip_target - data.qpos[j7_q]) - C.GRIPPER_KD * data.qvel[j7_v],
                        -C.GRIPPER_FORCE_LIMIT,
                        C.GRIPPER_FORCE_LIMIT,
                    )
                )
                mujoco.mj_step(model, data)

                finger_forces[:] = 0.0
                for ci in range(data.ncon):
                    c = data.contact[ci]
                    g1, g2 = int(c.geom1), int(c.geom2)
                    if g1 in handle_geom_ids or g2 in handle_geom_ids:
                        other = g2 if g1 in handle_geom_ids else g1
                        if other in (pad_l_id, pad_r_id):
                            f6 = np.zeros(6, dtype=np.float64)
                            mujoco.mj_contactForce(model, data, ci, f6)
                            idx = 0 if other == pad_l_id else 1
                            finger_forces[idx] += max(0.0, float(f6[0]))

                max_finger_force = max(max_finger_force, float(np.max(finger_forces)))
                bilateral = bool(np.all(finger_forces > 0.15))

                hv = np.zeros(6, dtype=np.float64)
                tv = np.zeros(6, dtype=np.float64)
                mujoco.mj_objectVelocity(model, data, mujoco.mjtObj.mjOBJ_SITE, site_handle_id, hv, 0)
                mujoco.mj_objectVelocity(model, data, mujoco.mjtObj.mjOBJ_SITE, site_tcp_id, tv, 0)
                rel_speed = float(np.linalg.norm(hv[3:] - tv[3:]))

                if bilateral and rel_speed < 0.08 and grip_target < 0.018:
                    grasp_hold_s += model.opt.timestep
                else:
                    grasp_hold_s = 0.0
                grasp_valid = bool(grasp_hold_s >= 0.25)
                grasp_ever_valid |= grasp_valid

                if not unlocked and bilateral and float(data.qpos[handle_hinge_q]) < -0.32:
                    unlocked = True
                    data.eq_active[latch_eq_id] = 0

            max_door_angle = max(max_door_angle, float(data.qpos[door_hinge_q]))
            max_handle_down = max(max_handle_down, -float(data.qpos[handle_hinge_q]))

            # Record 25 fps video (every 2 control steps)
            if writer is not None and (step_i % 2 == 0):
                # Smoothly follow robot along the doorway axis (works for any door_x, door_y, door_yaw!)
                mid = 0.55 * data.xpos[door_frame_id][:2] + 0.45 * data.qpos[0:2]
                cam.lookat[0] = float(mid[0])
                cam.lookat[1] = float(mid[1])
                cam.azimuth = float(45.0 + math.degrees(p.door_yaw_rad))
                renderer.update_scene(data, camera=cam)
                frame = renderer.render().copy()
                if depth_renderer is not None:
                    # Overlay dual depth cameras (head + wrist) in top-right corner
                    depth_renderer.enable_depth_rendering()
                    depth_renderer.update_scene(data, camera="head_depth")
                    hd = _depth_pip(depth_renderer.render(), *C.HEAD_DEPTH_RANGE_M)
                    depth_renderer.update_scene(data, camera="wrist_depth")
                    wd = _depth_pip(depth_renderer.render(), *C.WRIST_DEPTH_RANGE_M)
                    depth_renderer.disable_depth_rendering()
                    pad = 12
                    h_p, w_p = hd.shape[:2]
                    x1 = frame.shape[1] - pad - w_p
                    x0 = x1 - pad - w_p
                    frame[pad - 2 : pad + h_p + 2, x0 - 2 : x0 + w_p + 2] = 255
                    frame[pad : pad + h_p, x0 : x0 + w_p] = hd
                    frame[pad - 2 : pad + h_p + 2, x1 - 2 : x1 + w_p + 2] = 255
                    frame[pad : pad + h_p, x1 : x1 + w_p] = wd
                writer.append_data(frame)

            # Check fall / nonfinite
            if not np.isfinite(data.qpos).all():
                failure = "nonfinite"
                break
            if data.qpos[2] < 0.14:
                failure = "fall"
                break
            if info["success"]:
                break
    finally:
        if writer is not None:
            writer.close()
        if renderer is not None:
            renderer.close()
        if depth_renderer is not None:
            depth_renderer.close()

    return {
        "seed": seed,
        "success": bool(last_info.get("success", False) and failure is None),
        "failure": failure,
        "final_phase": last_info.get("phase", "unknown"),
        "duration_s": round(skill.teacher.t, 2),
        "phase_times": last_info.get("phase_times", {}),
        "door_params": {
            "door_x": round(p.door_x, 3),
            "door_y": round(p.door_y, 3),
            "door_yaw_deg": round(math.degrees(p.door_yaw_rad), 1),
            "door_width": round(p.door_width, 3),
            "handle_height": round(p.handle_height, 3),
            "door_mass": round(p.door_mass, 2),
            "door_damping": round(p.door_damping, 2),
            "door_frictionloss": round(p.door_frictionloss, 2),
            "handle_stiffness": round(p.handle_stiffness, 2),
        },
        "grasp_ever_valid": grasp_ever_valid,
        "latch_unlocked": unlocked,
        "max_handle_down_deg": round(math.degrees(max_handle_down), 1),
        "max_door_angle_deg": round(math.degrees(max_door_angle), 1),
        "final_door_angle_deg": round(math.degrees(float(data.qpos[door_hinge_q])), 1),
        "final_base_pos": [round(float(v), 3) for v in data.qpos[0:3]],
        "max_finger_force_n": round(max_finger_force, 2),
        "video": None if video_path is None else str(video_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--episodes", type=int, default=1)
    parser.add_argument("--max-seconds", type=float, default=42.0)
    parser.add_argument("--handle-height", type=float, default=0.83)
    parser.add_argument("--no-randomize", action="store_true")
    parser.add_argument("--randomize-domain", action="store_true")
    parser.add_argument("--video", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--backend", choices=["auto", "onnx", "jit"], default="auto")
    args = parser.parse_args()

    params = None if args.randomize_domain else DoorSceneParams(handle_height=args.handle_height)
    results = []
    for i in range(args.episodes):
        vid = args.video if (args.video is not None and i == 0) else None
        res = run_episode(
            seed=args.seed + i,
            max_seconds=args.max_seconds,
            scene_params=params,
            randomize_pose=not args.no_randomize,
            randomize_domain=args.randomize_domain,
            video_path=vid,
            backend=args.backend,
        )
        print(json.dumps(res, ensure_ascii=False))
        results.append(res)

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        summary = {
            "episodes": len(results),
            "success_count": sum(1 for r in results if r["success"]),
            "results": results,
        }
        args.report.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return 0 if all(r["success"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
