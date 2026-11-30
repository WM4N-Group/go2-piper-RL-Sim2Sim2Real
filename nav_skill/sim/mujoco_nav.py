"""MuJoCo simulation runner for NavSkill (velocity interface, position goal interface, keyboard, headless, video)."""
from __future__ import annotations

import argparse
from itertools import count
import json
import math
from pathlib import Path
import sys
from threading import Lock
import time

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nav_skill import (
    ARMS,
    ARM_KP,
    BASE_HEIGHT,
    COMMAND_HIGH,
    COMMAND_LOW,
    CONTROL_DT,
    DECIMATION,
    DEFAULT_MUJOCO_DIR,
    DEFAULT_POLICY_DIR,
    HOME_ARM,
    HOME_LEGS,
    LEGS,
    LEG_KD,
    LEG_KP,
    NavGoalConfig,
    NavSkill,
    NavState,
)


def refresh_base_state(model, data, body_id: int):
    mujoco.mj_forward(model, data)
    rotation = data.xmat[body_id].reshape(3, 3).copy()
    spatial_world = np.empty(6)
    mujoco.mj_objectVelocity(model, data, mujoco.mjtObj.mjOBJ_BODY, body_id, spatial_world, 0)
    lin_vel_b = rotation.T @ spatial_world[3:]
    ang_vel_b = rotation.T @ spatial_world[:3]
    pos_w = data.xpos[body_id].copy()
    yaw = math.atan2(float(rotation[1, 0]), float(rotation[0, 0]))
    gravity_b = rotation.T @ np.array([0.0, 0.0, -1.0])
    return rotation, pos_w, yaw, lin_vel_b, ang_vel_b, gravity_b


class NavKeyboard:
    """GUI keyboard listener for velocity mode (W/S vx, A/D vy, Q/E wz, 0 stop)."""

    bindings = {
        ord("W"): (0, 0.05),
        ord("S"): (0, -0.05),
        ord("A"): (1, 0.05),
        ord("D"): (1, -0.05),
        ord("Q"): (2, 0.10),
        ord("E"): (2, -0.10),
    }

    def __init__(self, initial: list[float]):
        self._vel = np.array(initial[:3], dtype=float)
        self._lock = Lock()

    def vel(self) -> np.ndarray:
        with self._lock:
            return self._vel.copy()

    def clear(self) -> None:
        with self._lock:
            self._vel.fill(0.0)

    def on_key(self, key: int) -> None:
        if key != ord("0") and key not in self.bindings:
            return
        with self._lock:
            if key == ord("0"):
                self._vel.fill(0.0)
            else:
                axis, delta = self.bindings[key]
                self._vel[axis] = np.clip(self._vel[axis] + delta, COMMAND_LOW[axis], COMMAND_HIGH[axis])
            vx, vy, wz = self._vel
        print(f"[NavKeyboard] vx={vx:+.2f} vy={vy:+.2f} wz={wz:+.2f}", flush=True)


def run_sim(args: argparse.Namespace) -> dict:
    scene_xml = args.assets / f"scene_{args.terrain}.xml"
    model = mujoco.MjModel.from_xml_path(str(scene_xml))
    data = mujoco.MjData(model)

    leg_q = [model.joint(n).qposadr[0] for n in LEGS]
    leg_v = [model.joint(n).dofadr[0] for n in LEGS]
    arm_q = [model.joint(n).qposadr[0] for n in ARMS]
    leg_act = [model.actuator(n).id for n in LEGS]
    arm_act = [model.actuator(n).id for n in ARMS]
    base_id = model.body("base").id

    goal_cfg = NavGoalConfig(pos_tol=args.pos_tol, yaw_tol=args.yaw_tol)
    skill = NavSkill(policy_dir=args.policy, backend=args.backend, goal_cfg=goal_cfg)

    def reset_robot():
        mujoco.mj_resetData(model, data)
        data.qpos[2] = 0.32
        data.qpos[3] = 1.0
        data.qpos[leg_q] = HOME_LEGS
        data.qpos[arm_q] = HOME_ARM
        mujoco.mj_forward(model, data)
        skill.reset()

    reset_robot()

    use_gui = (not args.headless) and (args.keyboard or args.viewer)
    kbd = NavKeyboard(args.vel) if (use_gui and args.keyboard and args.mode == "vel") else None
    viewer = None
    if use_gui:
        from mujoco import viewer as mjviewer

        if kbd is not None:
            print("Nav MuJoCo Keyboard: W/S vx, A/D vy, Q/E wz, 0 zero", flush=True)
        viewer = mjviewer.launch_passive(model, data, key_callback=kbd.on_key if kbd else None)

    renderer = None
    frames = []
    if args.video is not None:
        renderer = mujoco.Renderer(model, height=480, width=640)
        cam = mujoco.MjvCamera()
        cam.type = mujoco.mjtCamera.mjCAMERA_TRACKING
        cam.trackbodyid = base_id
        cam.distance = 2.0
        cam.elevation = -25.0
        cam.azimuth = 135.0

    # Configure initial command after settle
    goal_set = False
    previous_leg_target = HOME_LEGS.copy()
    max_arm_err = 0.0
    last_info = {}
    fell = False
    reached_time = None
    steps = count() if args.seconds is None else range(round(args.seconds / CONTROL_DT))

    try:
        for step in steps:
            if viewer and not viewer.is_running():
                break
            t0 = time.monotonic()
            rotation, pos_w, yaw, lin_vel_b, ang_vel_b, gravity_b = refresh_base_state(model, data, base_id)
            state = NavState(
                base_pos_w=pos_w,
                base_yaw=yaw,
                lin_vel_b=lin_vel_b,
                ang_vel_b=ang_vel_b,
                gravity_b=gravity_b,
                leg_pos=data.qpos[leg_q].copy(),
                leg_vel=data.qvel[leg_v].copy(),
                arm_pos=data.qpos[arm_q].copy(),
            )

            if data.time < args.settle:
                skill.set_velocity(0.0, 0.0, 0.0)
            elif args.mode == "vel":
                v = kbd.vel() if kbd is not None else np.array(args.vel, dtype=float)
                skill.set_velocity(float(v[0]), float(v[1]), float(v[2]))
            elif not goal_set:
                gx, gy = float(args.goal[0]), float(args.goal[1])
                gyaw = float(args.goal[2]) if len(args.goal) >= 3 else None
                skill.set_goal(gx, gy, yaw=gyaw, frame=args.frame, cur_pos=pos_w, cur_yaw=yaw)
                goal_set = True

            leg_target, arm_target, info = skill.step(state, dt=CONTROL_DT)
            last_info = info
            if info.get("reached") and reached_time is None and goal_set:
                reached_time = float(data.time)

            for sub in range(DECIMATION):
                delayed = previous_leg_target if (args.motor_delay and sub == 0) else leg_target
                leg_tau = LEG_KP * (delayed - data.qpos[leg_q]) - LEG_KD * data.qvel[leg_v]
                data.ctrl[leg_act] = np.clip(
                    leg_tau, model.actuator_ctrlrange[leg_act, 0], model.actuator_ctrlrange[leg_act, 1]
                )
                # Always keep PiPER locked at climb-compatible HOME_ARM
                data.ctrl[arm_act] = arm_target
                mujoco.mj_step(model, data)

            previous_leg_target = leg_target.copy()
            max_arm_err = max(max_arm_err, float(np.max(np.abs(data.qpos[arm_q] - HOME_ARM))))

            pitch = math.asin(np.clip(-rotation[2, 0], -1.0, 1.0))
            roll = math.atan2(rotation[2, 1], rotation[2, 2])
            if abs(roll) > 0.8 or abs(pitch) > 0.8 or pos_w[2] < 0.12:
                fell = True
                if not use_gui:
                    break

            if renderer is not None and step % 2 == 0:
                renderer.update_scene(data, camera=cam)
                frames.append(renderer.render().copy())
            if viewer:
                if not viewer.is_running():
                    break
                viewer.sync()
            if args.realtime or viewer:
                time.sleep(max(0.0, CONTROL_DT - (time.monotonic() - t0)))

            if args.stop_on_reach and reached_time is not None and (data.time - reached_time) >= 1.5:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if viewer:
            viewer.close()
        if renderer is not None:
            renderer.close()

    if args.video is not None and frames:
        import imageio.v2 as imageio

        args.video.parent.mkdir(parents=True, exist_ok=True)
        imageio.mimsave(str(args.video), frames, fps=25)
        print(f"Saved MuJoCo nav video to {args.video} ({len(frames)} frames)", flush=True)

    _, pos_w, yaw, lin_vel_b, ang_vel_b, _ = refresh_base_state(model, data, base_id)
    summary = dict(
        simulator="mujoco",
        mode=args.mode,
        terrain=args.terrain,
        simulated_seconds=round(float(data.time), 3),
        fell=fell,
        final_pos_w=[round(float(x), 4) for x in pos_w],
        final_yaw_rad=round(float(yaw), 4),
        final_lin_vel_b=[round(float(x), 4) for x in lin_vel_b],
        max_arm_err_rad=round(max_arm_err, 4),
        reached=bool(last_info.get("reached", False)) if args.mode == "pos" else None,
        reached_time_s=None if reached_time is None else round(reached_time, 3),
        pos_err_m=round(float(last_info.get("pos_err", 0.0)), 4),
        yaw_err_rad=round(float(last_info.get("yaw_err", 0.0)), 4),
    )
    return summary


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--policy", type=Path, default=DEFAULT_POLICY_DIR)
    p.add_argument("--assets", type=Path, default=DEFAULT_MUJOCO_DIR)
    p.add_argument("--backend", choices=["auto", "onnx", "jit"], default="auto")
    p.add_argument("--terrain", choices=["flat", "rough"], default="flat")
    p.add_argument("--mode", choices=["vel", "pos"], default="vel")
    p.add_argument("--vel", type=float, nargs=3, default=[0.0, 0.0, 0.0], metavar=("VX", "VY", "WZ"))
    p.add_argument("--goal", type=float, nargs="+", default=[1.5, 0.0, 0.0], help="X Y [YAW]")
    p.add_argument("--frame", choices=["world", "robot"], default="world")
    p.add_argument("--pos-tol", type=float, default=0.08)
    p.add_argument("--yaw-tol", type=float, default=0.08)
    p.add_argument("--seconds", type=float, default=None)
    p.add_argument("--settle", type=float, default=1.0)
    p.add_argument("--motor-delay", type=int, choices=[0, 1], default=1)
    p.add_argument("--stop-on-reach", action="store_true", help="Exit 1.5s after reaching position goal")
    p.add_argument("--keyboard", action="store_true")
    p.add_argument("--viewer", action="store_true")
    p.add_argument("--headless", action="store_true")
    p.add_argument("--realtime", action="store_true")
    p.add_argument("--video", type=Path, default=None)
    p.add_argument("--report", type=Path, default=None)
    args = p.parse_args()

    if args.mode == "pos" and len(args.goal) not in (2, 3):
        p.error("--goal expects 2 (X Y) or 3 (X Y YAW) floats")
    if not args.headless and not args.viewer and not args.keyboard and args.video is None:
        args.keyboard = args.mode == "vel"
        args.viewer = True
    if args.seconds is None and (args.headless or args.mode == "pos" or args.video is not None):
        args.seconds = 20.0 if args.mode == "pos" else 10.0

    summary = run_sim(args)
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    if summary["fell"]:
        return 1
    if args.mode == "pos" and not summary["reached"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
