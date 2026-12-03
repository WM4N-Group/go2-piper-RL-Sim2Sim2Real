"""MuJoCo 3-direction (forward/left/right) anti-collision box-pushing simulation & MP4 recorder."""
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

from push_skill import (  # noqa: E402
    ARMS,
    CONTROL_DT,
    DEFAULT_BOX_SCENE_XML,
    DEFAULT_LOCOMOTION_POLICY_DIR,
    DEFAULT_ROBOT_XML,
    HOME_ARM,
    HOME_LEGS,
    LEGS,
    PUSH_DIRECTIONS,
    BoxSceneParams,
    BoxTarget,
    PushRobotState,
    PushSkill,
    PushTeacherConfig,
    build_box_scene_xml,
)
from push_skill import contract as C  # noqa: E402


def _body_com_vel_in_base(model: mujoco.MjModel, data: mujoco.MjData, base_id: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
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


def sample_random_box_params(
    rng: np.random.Generator,
    direction: str = "forward",
    target_dist_m: float = 0.55,
) -> BoxSceneParams:
    """Sample diverse randomized pushable box dimensions, yaw, mass (1..3 kg), and friction (0.22..0.42)."""
    return BoxSceneParams(
        box_pos_xy=(float(rng.uniform(1.06, 1.28)), float(rng.uniform(-0.12, 0.12))),
        box_size_xyz=(
            float(rng.uniform(0.28, 0.46)),
            float(rng.uniform(0.34, 0.56)),
            float(rng.uniform(0.26, 0.46)),
        ),
        box_yaw_rad=float(rng.uniform(-math.radians(18.0), math.radians(18.0))),
        box_mass=float(rng.uniform(1.0, 3.0)),
        box_friction=float(rng.uniform(0.22, 0.42)),
        push_direction=direction,
        target_push_dist_m=target_dist_m,
    )


def run_episode(
    direction: str = "forward",
    side_mode: str = "face_forward",
    seed: int = 0,
    max_seconds: float = 45.0,
    target_dist_m: float = 0.55,
    scene_params: BoxSceneParams | None = None,
    randomize_pose: bool = True,
    randomize_domain: bool = False,
    video_path: Path | None = None,
    show_depth_pip: bool = True,
    backend: str = "auto",
) -> dict:
    """Run one 3-direction box-pushing episode in MuJoCo with clearance_v2 collision auditing."""
    if direction not in PUSH_DIRECTIONS:
        raise ValueError(f"Unsupported push direction {direction!r}; expected one of {list(PUSH_DIRECTIONS)}")
    rng = np.random.default_rng(seed)

    if scene_params is not None:
        params = scene_params
        direction = params.push_direction
        target_dist_m = params.target_push_dist_m
    elif randomize_domain:
        params = sample_random_box_params(rng, direction=direction, target_dist_m=target_dist_m)
    else:
        params = BoxSceneParams(push_direction=direction, target_push_dist_m=target_dist_m)
    scene_xml = build_box_scene_xml(DEFAULT_BOX_SCENE_XML, DEFAULT_ROBOT_XML, params=params)
    model = mujoco.MjModel.from_xml_path(str(scene_xml))
    data = mujoco.MjData(model)

    base_id = model.body("base").id
    site_tcp_id = model.site("attachment_site").id
    box_j = model.joint("box_freejoint")
    box_q = box_j.qposadr[0]
    box_geom_id = model.geom("box_geom").id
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

    pad_ids = {model.geom("finger_left_pad").id, model.geom("finger_right_pad").id}

    skill = PushSkill(
        kinematics_model=model,
        locomotion_policy_dir=DEFAULT_LOCOMOTION_POLICY_DIR,
        teacher_cfg=PushTeacherConfig(side_mode=side_mode),
        backend=backend,
    )

    # Reset robot facing +x in front of the box (wide pose randomization when randomize_domain=True)
    mujoco.mj_resetData(model, data)
    if randomize_domain:
        start_x = float(rng.uniform(-0.15, 0.12))
        start_y = float(rng.uniform(-0.18, 0.18))
        start_yaw = float(rng.uniform(-math.radians(18.0), math.radians(18.0)))
        bx, by = float(params.box_pos_xy[0]), float(params.box_pos_xy[1])
        byaw0 = float(params.box_yaw_rad)
    else:
        start_x = 0.0 + (float(rng.uniform(-0.05, 0.05)) if randomize_pose else 0.0)
        start_y = 0.0 + (float(rng.uniform(-0.05, 0.05)) if randomize_pose else 0.0)
        start_yaw = float(rng.uniform(-0.08, 0.08)) if randomize_pose else 0.0
        bx = params.box_pos_xy[0] + (float(rng.uniform(-0.04, 0.04)) if randomize_pose else 0.0)
        by = params.box_pos_xy[1] + (float(rng.uniform(-0.04, 0.04)) if randomize_pose else 0.0)
        byaw0 = float(params.box_yaw_rad)
    data.qpos[0:3] = [start_x, start_y, 0.31]
    data.qpos[3:7] = [math.cos(start_yaw * 0.5), 0.0, 0.0, math.sin(start_yaw * 0.5)]
    data.qpos[leg_q_ids] = HOME_LEGS
    data.qpos[arm_q_ids] = HOME_ARM
    data.qpos[j7_q] = C.PUSH_GRIPPER_OPEN_M
    data.qpos[j8_q] = -C.PUSH_GRIPPER_OPEN_M
    data.qpos[box_q : box_q + 3] = [bx, by, params.box_size_xyz[2] * 0.5]
    data.qpos[box_q + 3 : box_q + 7] = [math.cos(byaw0 * 0.5), 0.0, 0.0, math.sin(byaw0 * 0.5)]
    mujoco.mj_forward(model, data)

    substeps = int(round(CONTROL_DT / model.opt.timestep))  # 10 x 2 ms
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
                    C.GRIPPER_KP * (C.PUSH_GRIPPER_OPEN_M - data.qpos[j7_q]) - C.GRIPPER_KD * data.qvel[j7_v],
                    -C.GRIPPER_FORCE_LIMIT,
                    C.GRIPPER_FORCE_LIMIT,
                )
            )
            mujoco.mj_step(model, data)

    skill.reset(arm_q_init=data.qpos[arm_q_ids])
    initial_box_pos = data.qpos[box_q : box_q + 3].copy()
    push_yaw = PUSH_DIRECTIONS[direction]
    push_dir = np.array([math.cos(push_yaw), math.sin(push_yaw)], dtype=np.float64)
    lat_dir = np.array([-push_dir[1], push_dir[0]], dtype=np.float64)

    pad_force = 0.0
    max_pad_force = 0.0
    arm_contact_s = 0.0
    non_arm_impulse = 0.0
    min_body_behind_box_front_m = 10.0
    max_front_body_x_m = -10.0
    min_head_cam_box_px = 10**9
    box_half_x = float(params.box_size_xyz[0]) * 0.5
    box_half_y = float(params.box_size_xyz[1]) * 0.5
    vis_renderer = mujoco.Renderer(model, height=64, width=88)
    vis_renderer.enable_segmentation_rendering()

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
        cam.lookat[:] = [1.05, 0.0, 0.35]
        cam.distance = 3.15
        cam.azimuth = 45 if direction != "right" else -45
        cam.elevation = -28

    n_steps = int(round(max_seconds / CONTROL_DT))
    failure = None
    last_info: dict = {}

    try:
        for step_i in range(n_steps):
            lin_b, ang_b, grav_b = _body_com_vel_in_base(model, data, base_id)
            state = PushRobotState(
                base_pos_w=data.qpos[0:3].copy(),
                base_quat_wxyz=data.qpos[3:7].copy(),
                lin_vel_b=lin_b,
                ang_vel_b=ang_b,
                gravity_b=grav_b,
                leg_pos=data.qpos[leg_q_ids].copy(),
                leg_vel=data.qvel[leg_v_ids].copy(),
                arm_pos=data.qpos[arm_q_ids].copy(),
                arm_vel=data.qvel[arm_v_ids].copy(),
                tcp_pos_w=data.site_xpos[site_tcp_id].copy(),
                tcp_rot_w=data.site_xmat[site_tcp_id].reshape(3, 3).copy(),
            )
            target = BoxTarget(
                box_pos_w=data.qpos[box_q : box_q + 3].copy(),
                box_quat_wxyz=data.qpos[box_q + 3 : box_q + 7].copy(),
                box_size_xyz=np.asarray(params.box_size_xyz, dtype=np.float64),
                initial_box_pos_w=initial_box_pos,
                push_dir_xy=push_dir,
                push_yaw=push_yaw,
                target_push_dist_m=target_dist_m,
                pad_box_force_n=pad_force,
                non_arm_impulse_ns=non_arm_impulse,
            )

            leg_target, arm_target, grip_target, info = skill.step_teacher(state, target, data.qpos)
            last_info = info

            pad_force = 0.0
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

                sub_pad_f = 0.0
                for ci in range(data.ncon):
                    c = data.contact[ci]
                    g1, g2 = int(c.geom1), int(c.geom2)
                    if box_geom_id in (g1, g2):
                        other = g2 if g1 == box_geom_id else g1
                        if other in skill.guard.robot_geoms:
                            f6 = np.zeros(6, dtype=np.float64)
                            mujoco.mj_contactForce(model, data, ci, f6)
                            fn = max(0.0, float(f6[0]))
                            if other in pad_ids:
                                sub_pad_f += fn
                            elif other not in skill.guard.arm_geoms:
                                non_arm_impulse += fn * model.opt.timestep
                pad_force = max(pad_force, sub_pad_f)
                max_pad_force = max(max_pad_force, sub_pad_f)
                if sub_pad_f > 0.15:
                    arm_contact_s += model.opt.timestep

            skill.guard.audit_step(data)
            fbx = skill.guard.front_body_x(data)
            # Compute box's true frontmost x considering current box yaw
            bq = data.qpos[box_q + 3 : box_q + 7]
            byaw = math.atan2(2.0 * (bq[0] * bq[3] + bq[1] * bq[2]), 1.0 - 2.0 * (bq[2] * bq[2] + bq[3] * bq[3]))
            box_proj_x = abs(math.cos(byaw)) * box_half_x + abs(math.sin(byaw)) * box_half_y
            box_front_x = float(data.qpos[box_q]) - box_proj_x
            max_front_body_x_m = max(max_front_body_x_m, fbx)
            min_body_behind_box_front_m = min(min_body_behind_box_front_m, box_front_x - fbx)
            if step_i % 10 == 0 and info["phase"] in ("align", "pre_reach", "contact", "push", "stop"):
                vis_renderer.update_scene(data, camera="head_depth")
                seg = vis_renderer.render()
                bpx = int(np.sum((seg[:, :, 0] == box_geom_id) & (seg[:, :, 1] == int(mujoco.mjtObj.mjOBJ_GEOM))))
                min_head_cam_box_px = min(min_head_cam_box_px, bpx)

            if writer is not None and (step_i % 2 == 0):
                mid = 0.5 * (data.qpos[0:2] + data.qpos[box_q : box_q + 2])
                cam.lookat[0] = float(mid[0])
                cam.lookat[1] = float(mid[1])
                renderer.update_scene(data, camera=cam)
                frame = renderer.render().copy()
                if depth_renderer is not None:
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

            if not np.isfinite(data.qpos).all():
                failure = "nonfinite"
                break
            if data.qpos[2] < 0.14:
                failure = "fall"
                break
            if non_arm_impulse >= 0.5:
                failure = "body_box_bump"
                break
            if info["success"]:
                break
    finally:
        vis_renderer.close()
        if writer is not None:
            writer.close()
        if renderer is not None:
            renderer.close()
        if depth_renderer is not None:
            depth_renderer.close()

    disp = data.qpos[box_q : box_q + 2] - initial_box_pos[:2]
    push_dist_m = float(np.dot(disp, push_dir))
    lateral_drift_m = float(np.dot(disp, lat_dir))

    return {
        "direction": direction,
        "side_mode": side_mode,
        "seed": seed,
        "box_params": {
            "size_xyz": [round(float(v), 3) for v in params.box_size_xyz],
            "box_yaw_deg": round(math.degrees(params.box_yaw_rad), 1),
            "mass_kg": round(float(params.box_mass), 2),
            "friction": round(float(params.box_friction), 2),
            "start_xy": [round(bx, 3), round(by, 3)],
        },
        "success": bool(
            last_info.get("success", False)
            and failure is None
            and push_dist_m >= target_dist_m - 0.02
            and arm_contact_s >= 0.4
            and non_arm_impulse < 0.5
        ),
        "failure": failure,
        "final_phase": last_info.get("phase", "unknown"),
        "duration_s": round(skill.teacher.t, 2),
        "phase_times": last_info.get("phase_times", {}),
        "push_dist_m": round(push_dist_m, 3),
        "lateral_drift_m": round(lateral_drift_m, 3),
        "arm_contact_s": round(arm_contact_s, 2),
        "max_pad_force_n": round(max_pad_force, 2),
        "non_arm_impulse_ns": round(non_arm_impulse, 4),
        "self_force_peak_n": round(skill.guard.self_force_peak_n, 2),
        "forbidden_box_force_peak_n": round(skill.guard.forbidden_box_force_peak_n, 2),
        "max_front_body_x_m": round(max_front_body_x_m, 3),
        "min_body_behind_box_front_m": round(min_body_behind_box_front_m, 3),
        "min_head_cam_box_px": 0 if min_head_cam_box_px == 10**9 else int(min_head_cam_box_px),
        "min_clearances_mm": {k: round(v * 1000.0, 1) for k, v in skill.guard.min_clearances.items()},
        "video": None if video_path is None else str(video_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direction", choices=["forward", "left", "right", "all"], default="all")
    parser.add_argument("--side-mode", choices=["face_forward", "orbit"], default="face_forward")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--target-dist", type=float, default=0.55)
    parser.add_argument("--max-seconds", type=float, default=45.0)
    parser.add_argument("--no-randomize", action="store_true")
    parser.add_argument("--randomize-domain", action="store_true")
    parser.add_argument("--video-dir", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--backend", choices=["auto", "onnx", "jit"], default="auto")
    args = parser.parse_args()

    dirs = ["forward", "left", "right"] if args.direction == "all" else [args.direction]
    results = []
    for d in dirs:
        vid = None if args.video_dir is None else (args.video_dir / f"push_{d}_teacher_mujoco.mp4")
        res = run_episode(
            direction=d,
            side_mode=args.side_mode,
            seed=args.seed,
            max_seconds=args.max_seconds,
            target_dist_m=args.target_dist,
            randomize_pose=not args.no_randomize,
            randomize_domain=args.randomize_domain,
            video_path=vid,
            backend=args.backend,
        )
        print(json.dumps(res, ensure_ascii=False))
        results.append(res)

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(
                {"passed": sum(1 for r in results if r["success"]), "total": len(results), "results": results},
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )
    return 0 if all(r["success"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
