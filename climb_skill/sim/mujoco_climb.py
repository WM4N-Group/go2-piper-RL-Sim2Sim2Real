"""MuJoCo visual stair-climbing simulator powered by self-contained ClimbSkill."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sim")]

from climb_skill import (
    ARMS,
    CAMERA_RAW_H,
    CAMERA_RAW_W,
    CONTROL_DT,
    DECIMATION,
    DEFAULT_CMD_VX,
    DEFAULT_MUJOCO_DIR,
    DEFAULT_POLICY_DIR,
    DT,
    EFFORT_LIMIT,
    FOOT_GEOMS,
    HOME_ARM,
    HOME_LEGS,
    LEG_KD,
    LEG_KP,
    LEGS,
    ClimbConfig,
    ClimbSkill,
    ClimbState,
    overlay_depth_pip,
    wrap_to_pi,
)
from stairs_scene import build_mujoco_stairs_xml


def get_base_state(model: mujoco.MjModel, data: mujoco.MjData, base_id: int):
    mujoco.mj_forward(model, data)
    rot = data.xmat[base_id].reshape(3, 3).copy()
    spatial_w = np.empty(6, dtype=np.float64)
    mujoco.mj_objectVelocity(model, data, mujoco.mjtObj.mjOBJ_BODY, base_id, spatial_w, 0)
    ang_vel_b = (rot.T @ spatial_w[:3]).astype(np.float32)
    lin_vel_b = (rot.T @ spatial_w[3:]).astype(np.float32)
    pos_w = data.xpos[base_id].astype(np.float32).copy()
    roll = wrap_to_pi(math.atan2(float(rot[2, 1]), float(rot[2, 2])))
    pitch = wrap_to_pi(math.asin(float(np.clip(-rot[2, 0], -1.0, 1.0))))
    yaw = wrap_to_pi(math.atan2(float(rot[1, 0]), float(rot[0, 0])))
    return pos_w, roll, pitch, yaw, lin_vel_b, ang_vel_b


def get_foot_contacts(model: mujoco.MjModel, data: mujoco.MjData, foot_geom_ids: list[int]) -> np.ndarray:
    forces = np.zeros(4, dtype=np.float32)
    force6 = np.zeros(6, dtype=np.float64)
    geom_to_idx = {gid: i for i, gid in enumerate(foot_geom_ids)}
    for ci in range(data.ncon):
        con = data.contact[ci]
        i1 = geom_to_idx.get(con.geom1)
        i2 = geom_to_idx.get(con.geom2)
        if i1 is None and i2 is None:
            continue
        mujoco.mj_contactForce(model, data, ci, force6)
        fnorm = float(np.linalg.norm(force6[:3]))
        if i1 is not None:
            forces[i1] += fnorm
        if i2 is not None:
            forces[i2] += fnorm
    return forces > 2.0


def run_episode(
    policy_dir: Path = DEFAULT_POLICY_DIR,
    assets_dir: Path = DEFAULT_MUJOCO_DIR,
    num_steps: int = 6,
    step_height: float = 0.15,
    step_depth: float = 0.30,
    stair_width: float = 3.2,
    top_platform_len: float = 4.5,
    wider_top_extra: float = 1.0,
    start_dist: float = 1.2,
    start_y: float = 0.0,
    start_yaw_deg: float = 0.0,
    cmd_vx: float = DEFAULT_CMD_VX,
    seconds: float = 14.0,
    settle_s: float = 0.5,
    use_delay: bool = True,
    depth_mode: str = "distance",
    video_path: Path | None = None,
    use_viewer: bool = False,
    realtime: bool = False,
    backend: str = "auto",
    device: str = "cpu",
) -> dict:
    # Create temporary scene XML inside assets_dir so relative robot/mesh paths resolve cleanly, and unlink on exit
    fd, tmp_xml_str = tempfile.mkstemp(prefix="_tmp_stairs_", suffix=".xml", dir=str(assets_dir))
    Path(tmp_xml_str).unlink(missing_ok=True)
    tmp_xml = Path(tmp_xml_str)
    import os
    os.close(fd)

    depth_renderer = None
    rgb_renderer = None
    viewer = None
    frames = []
    try:
        meta = build_mujoco_stairs_xml(
            tmp_xml,
            robot_xml="go2_piper_climb.xml",
            stair_start_x=start_dist,
            num_steps=num_steps,
            step_height=step_height,
            step_depth=step_depth,
            stair_width=stair_width,
            top_platform_len=top_platform_len,
            wider_top_extra=wider_top_extra,
        )
        model = mujoco.MjModel.from_xml_path(str(tmp_xml))
        data = mujoco.MjData(model)

        leg_q_ids = [model.joint(n).qposadr[0] for n in LEGS]
        leg_v_ids = [model.joint(n).dofadr[0] for n in LEGS]
        arm_q_ids = [model.joint(n).qposadr[0] for n in ARMS]
        leg_act_ids = [model.actuator(n).id for n in LEGS]
        arm_act_ids = [model.actuator(n).id for n in ARMS]
        foot_geom_ids = [model.geom(n).id for n in FOOT_GEOMS]
        base_id = model.body("base").id

        skill = ClimbSkill(
            policy_dir=policy_dir,
            cfg=ClimbConfig(cmd_vx=cmd_vx, use_action_delay=use_delay),
            backend=backend,
            device=device,
        )
        skill.reset()

        mujoco.mj_resetData(model, data)
        yaw0 = math.radians(start_yaw_deg)
        data.qpos[0] = 0.0
        data.qpos[1] = start_y
        data.qpos[2] = 0.34
        data.qpos[3] = math.cos(yaw0 * 0.5)
        data.qpos[4] = 0.0
        data.qpos[5] = 0.0
        data.qpos[6] = math.sin(yaw0 * 0.5)
        data.qpos[leg_q_ids] = HOME_LEGS
        data.qpos[arm_q_ids] = HOME_ARM
        mujoco.mj_forward(model, data)

        for _ in range(round(settle_s / DT)):
            q = data.qpos[leg_q_ids].astype(np.float32)
            qd = data.qvel[leg_v_ids].astype(np.float32)
            data.ctrl[leg_act_ids] = np.clip(LEG_KP * (HOME_LEGS - q) - LEG_KD * qd, -EFFORT_LIMIT, EFFORT_LIMIT)
            data.ctrl[arm_act_ids] = HOME_ARM
            mujoco.mj_step(model, data)
        mujoco.mj_forward(model, data)

        depth_opt = mujoco.MjvOption()
        depth_opt.geomgroup[:] = 0
        depth_opt.geomgroup[0] = 1
        depth_renderer = mujoco.Renderer(model, height=CAMERA_RAW_H, width=CAMERA_RAW_W)
        depth_renderer.enable_depth_rendering()

        rgb_cam = None
        if video_path is not None:
            rgb_renderer = mujoco.Renderer(model, height=480, width=640)
            rgb_cam = mujoco.MjvCamera()
            rgb_cam.type = mujoco.mjtCamera.mjCAMERA_TRACKING
            rgb_cam.trackbodyid = base_id
            rgb_cam.distance = 2.6
            rgb_cam.elevation = -22.0
            rgb_cam.azimuth = 128.0

        if use_viewer:
            from mujoco import viewer as mjviewer

            viewer = mjviewer.launch_passive(model, data)

        total_steps = round(seconds / CONTROL_DT)
        fell = False
        max_arm_err = 0.0
        max_z = 0.0
        topped_time = None
        last_depth_58x87 = None

        for step in range(total_steps):
            if viewer is not None and not viewer.is_running():
                break
            t0 = time.monotonic()

            pos_w, roll, pitch, yaw, lin_vel_b, ang_vel_b = get_base_state(model, data, base_id)
            leg_q = data.qpos[leg_q_ids].astype(np.float32)
            leg_qd = data.qvel[leg_v_ids].astype(np.float32)
            arm_q = data.qpos[arm_q_ids].astype(np.float32)
            max_arm_err = max(max_arm_err, float(np.max(np.abs(arm_q - HOME_ARM))))
            max_z = max(max_z, float(pos_w[2]))

            state = ClimbState(
                roll=roll,
                pitch=pitch,
                ang_vel_b=ang_vel_b,
                leg_pos=leg_q,
                leg_vel=leg_qd,
                foot_contact=get_foot_contacts(model, data, foot_geom_ids),
                arm_pos=arm_q,
            )

            raw_depth = None
            if step % 5 == 0:
                depth_renderer.update_scene(data, camera="d435i_camera", scene_option=depth_opt)
                raw_depth = depth_renderer.render().astype(np.float32)

            leg_target, arm_target, info = skill.step(
                state,
                raw_depth,
                depth_is_zplane=(depth_mode == "distance"),
            )
            last_depth_58x87 = info["depth_58x87"]

            for _ in range(DECIMATION):
                q_sub = data.qpos[leg_q_ids].astype(np.float32)
                qd_sub = data.qvel[leg_v_ids].astype(np.float32)
                data.ctrl[leg_act_ids] = skill.compute_leg_torque(leg_target, q_sub, qd_sub)
                data.ctrl[arm_act_ids] = arm_target
                mujoco.mj_step(model, data)

            sim_t = (step + 1) * CONTROL_DT
            if (pos_w[0] >= meta["last_riser_x"] + 0.15) and (pos_w[2] >= meta["top_height"] + 0.20):
                if topped_time is None:
                    topped_time = round(sim_t, 2)

            if abs(roll) > 1.2 or abs(pitch) > 1.2 or pos_w[2] < 0.12:
                fell = True
                if not use_viewer:
                    break

            if rgb_renderer is not None and step % 2 == 0:
                rgb_renderer.update_scene(data, camera=rgb_cam)
                frames.append(overlay_depth_pip(rgb_renderer.render(), last_depth_58x87))
            if viewer is not None:
                viewer.sync()
            if realtime or viewer is not None:
                time.sleep(max(0.0, CONTROL_DT - (time.monotonic() - t0)))

        pos_w, _, _, yaw, lin_vel_b, _ = get_base_state(model, data, base_id)
        dz = float(pos_w[2] - meta["top_height"])
        dx_past_riser = float(pos_w[0] - meta["last_riser_x"])
        dx_past = float(pos_w[0] - meta["stair_end_x"])
        half_top_w = stair_width * 0.5 + wider_top_extra
        feet_on_top_count = 0
        for gid in foot_geom_ids:
            fp = data.geom_xpos[gid]
            if (
                fp[0] >= meta["last_riser_x"] - 0.02
                and fp[0] <= meta["top_end_x"] + 0.02
                and abs(fp[1]) <= half_top_w + 0.02
                and fp[2] >= meta["top_height"] - 0.03
            ):
                feet_on_top_count += 1
        topped = bool(
            (not fell)
            and (dz >= 0.20)
            and (dx_past_riser >= 0.15)
            and (pos_w[0] <= meta["top_end_x"] - 0.05)
            and (abs(pos_w[1]) <= half_top_w)
            and (feet_on_top_count == 4)
        )
        stopped = bool(float(np.linalg.norm(lin_vel_b[:2])) < 0.15)
    finally:
        if depth_renderer is not None:
            depth_renderer.close()
        if rgb_renderer is not None:
            rgb_renderer.close()
        if viewer is not None:
            viewer.close()
        tmp_xml.unlink(missing_ok=True)

    if video_path is not None and frames:
        import imageio.v2 as imageio

        video_path.parent.mkdir(parents=True, exist_ok=True)
        imageio.mimsave(str(video_path), frames, fps=25)
        print(f"Saved MuJoCo climb video to {video_path} ({len(frames)} frames)", flush=True)

    return dict(
        simulator="mujoco",
        backend=skill.backend_name,
        num_steps=int(num_steps),
        step_height_m=float(step_height),
        step_depth_m=float(step_depth),
        stair_width_m=float(stair_width),
        top_height_m=round(float(meta["top_height"]), 3),
        start_dist_m=float(start_dist),
        start_yaw_deg=float(start_yaw_deg),
        cmd_vx=float(cmd_vx),
        fell=bool(fell),
        topped=bool(topped),
        topped_and_stopped=bool(topped and stopped),
        feet_on_top_count=int(feet_on_top_count),
        topped_time_s=topped_time,
        final_pos_w=[round(float(v), 3) for v in pos_w],
        dz_above_top_m=round(dz, 3),
        dx_past_riser_m=round(dx_past_riser, 3),
        dx_past_stair_end_m=round(dx_past, 3),
        final_yaw_deg=round(float(math.degrees(yaw)), 2),
        final_speed_mps=round(float(np.linalg.norm(lin_vel_b[:2])), 3),
        max_z_m=round(float(max_z), 3),
        max_arm_err_rad=round(float(max_arm_err), 4),
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--policy", type=Path, default=DEFAULT_POLICY_DIR)
    p.add_argument("--assets", type=Path, default=DEFAULT_MUJOCO_DIR)
    p.add_argument("--num-steps", type=int, default=6)
    p.add_argument("--step-height", type=float, default=0.15)
    p.add_argument("--step-depth", type=float, default=0.30)
    p.add_argument("--stair-width", type=float, default=3.2)
    p.add_argument("--top-len", type=float, default=4.5)
    p.add_argument("--wider-top-extra", type=float, default=1.0)
    p.add_argument("--start-dist", type=float, default=1.2)
    p.add_argument("--start-y", type=float, default=0.0)
    p.add_argument("--start-yaw-deg", type=float, default=0.0)
    p.add_argument("--cmd-vx", type=float, default=DEFAULT_CMD_VX)
    p.add_argument("--seconds", type=float, default=14.0)
    p.add_argument("--no-delay", action="store_true")
    p.add_argument("--depth-mode", choices=["distance", "zplane"], default="distance")
    p.add_argument("--backend", choices=["auto", "onnx", "jit"], default="auto")
    p.add_argument("--device", default="cpu")
    p.add_argument("--viewer", action="store_true")
    p.add_argument("--headless", action="store_true")
    p.add_argument("--realtime", action="store_true")
    p.add_argument("--video", type=Path, default=None)
    p.add_argument("--suite", action="store_true", help="Run 4-stair validation suite (10cm/14cm@15deg/16cm/18cm)")
    p.add_argument(
        "--general-suite",
        action="store_true",
        help="Run 13-scenario GeneralClimb validation suite (stairs + 20-35cm wide/narrow ledges + 2-stage platforms)",
    )
    p.add_argument("--report", type=Path, default=None)
    args = p.parse_args()

    if not args.headless and not args.viewer and not args.suite and not args.general_suite and args.video is None:
        args.viewer = True

    if args.suite or args.general_suite:
        if args.general_suite:
            cases = [
                # (name, num_steps, step_height, step_depth, stair_width, top_len, wider_top_extra, dist, yaw_deg, seconds)
                ("stairs_10cm_x6", 6, 0.10, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, 14.0),
                ("stairs_14cm_x6_yaw15", 6, 0.14, 0.30, 3.2, 4.5, 1.0, 1.2, 15.0, 14.0),
                ("stairs_16cm_x6", 6, 0.16, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, 14.0),
                ("stairs_18cm_x6", 6, 0.18, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, 14.0),
                ("ledge_20cm_wide", 1, 0.20, 0.30, 2.4, 3.0, 0.0, 1.2, 0.0, 10.0),
                ("ledge_25cm_wide", 1, 0.25, 0.30, 2.4, 3.0, 0.0, 1.2, 0.0, 10.0),
                ("ledge_25cm_narrow60", 1, 0.25, 0.30, 0.60, 2.6, 0.0, 1.2, 0.0, 10.0),
                ("ledge_30cm_wide", 1, 0.30, 0.30, 2.4, 3.0, 0.0, 1.2, 0.0, 10.0),
                ("ledge_35cm_wide", 1, 0.35, 0.30, 2.4, 3.0, 0.0, 1.2, 0.0, 10.0),
                ("ledge_35cm_narrow60", 1, 0.35, 0.30, 0.60, 2.6, 0.0, 1.2, 0.0, 10.0),
                ("multi_25cm_x2", 2, 0.25, 1.40, 1.6, 2.8, 0.0, 1.2, 0.0, 14.0),
                ("multi_30cm_x2", 2, 0.30, 1.40, 1.6, 2.8, 0.0, 1.2, 0.0, 14.0),
                ("multi_35cm_x2", 2, 0.35, 1.40, 1.6, 2.8, 0.0, 1.2, 0.0, 14.0),
            ]
        else:
            cases = [
                ("h10cm_6steps_straight", 6, 0.10, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, args.seconds),
                ("h14cm_6steps_angled15", 6, 0.14, 0.30, 3.2, 4.5, 1.0, 1.2, 15.0, args.seconds),
                ("h16cm_6steps_straight", 6, 0.16, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, args.seconds),
                ("h18cm_6steps_straight", 6, 0.18, 0.30, 3.2, 4.5, 1.0, 1.2, 0.0, args.seconds),
            ]
        results = {}
        for name, n_st, sh, sd, sw, tlen, wext, dist, yaw_deg, secs in cases:
            vid = (ROOT / "reports" / f"mujoco_climb_{name}.mp4") if args.video is not None else None
            res = run_episode(
                policy_dir=args.policy,
                assets_dir=args.assets,
                num_steps=n_st,
                step_height=sh,
                step_depth=sd,
                stair_width=sw,
                top_platform_len=tlen,
                wider_top_extra=wext,
                start_dist=dist,
                start_yaw_deg=yaw_deg,
                cmd_vx=args.cmd_vx,
                seconds=secs,
                use_delay=not args.no_delay,
                depth_mode=args.depth_mode,
                video_path=vid,
                use_viewer=False,
                backend=args.backend,
                device=args.device,
            )
            results[name] = res
            print(
                f"[{name}] topped={res['topped']} stopped={res['topped_and_stopped']} fell={res['fell']} "
                f"feet={res['feet_on_top_count']}/4 dx={res['dx_past_riser_m']:+.2f}m "
                f"z={res['final_pos_w'][2]:.2f}m (top={res['top_height_m']:.2f}m, dz={res['dz_above_top_m']:+.2f}m) "
                f"yaw={res['final_yaw_deg']:+.1f}deg v={res['final_speed_mps']:.2f}m/s",
                flush=True,
            )
        if args.report is not None:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(results, indent=2) + "\n")
        return 0 if all(r["topped"] for r in results.values()) else 1

    res = run_episode(
        policy_dir=args.policy,
        assets_dir=args.assets,
        num_steps=args.num_steps,
        step_height=args.step_height,
        step_depth=args.step_depth,
        stair_width=args.stair_width,
        top_platform_len=args.top_len,
        wider_top_extra=args.wider_top_extra,
        start_dist=args.start_dist,
        start_y=args.start_y,
        start_yaw_deg=args.start_yaw_deg,
        cmd_vx=args.cmd_vx,
        seconds=args.seconds,
        use_delay=not args.no_delay,
        depth_mode=args.depth_mode,
        video_path=args.video,
        use_viewer=args.viewer and not args.headless,
        realtime=args.realtime,
        backend=args.backend,
        device=args.device,
    )
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))
    return 0 if res["topped"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
