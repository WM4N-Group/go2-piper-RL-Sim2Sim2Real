"""MuJoCo keyboard control, headless evaluation, suite testing, and offline video recording for Go2 + standard PiPER."""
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
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sim2sim")]
import policy_contract as spec
from legacy_features import terrain_pitch_from_heights
from motion import Motion
from mujoco_state import refresh_base_state
from standard_runtime import StandardPolicy, observation

DEFAULT_POLICY = ROOT / "policies" / "go2_piper_hip095"


class KeyboardCommands:
    """Share a latched five-axis target [vx, vy, wz, pitch, dh] between viewer and control loop."""

    bindings = {
        ord("W"): (0, 0.05),
        ord("S"): (0, -0.05),
        ord("A"): (1, 0.05),
        ord("D"): (1, -0.05),
        ord("Q"): (2, 0.10),
        ord("E"): (2, -0.10),
        ord("I"): (3, 0.05),
        ord("K"): (3, -0.05),
        ord("U"): (4, 0.01),
        ord("O"): (4, -0.01),
    }

    def __init__(self, initial):
        self._target = np.array(initial, dtype=float)
        self._lock = Lock()

    def target(self) -> np.ndarray:
        with self._lock:
            return self._target.copy()

    def clear(self) -> None:
        with self._lock:
            self._target.fill(0.0)

    def on_key(self, key: int) -> None:
        if key != ord("0") and key not in self.bindings:
            return
        with self._lock:
            if key == ord("0"):
                self._target.fill(0.0)
            else:
                axis, delta = self.bindings[key]
                self._target[axis] = np.clip(
                    self._target[axis] + delta, spec.COMMAND_LOW[axis], spec.COMMAND_HIGH[axis]
                )
            vx, vy, wz, pitch, height = self._target
        print(
            f"target vx={vx:+.2f} vy={vy:+.2f} wz={wz:+.2f} pitch={pitch:+.2f} dh={height:+.2f}",
            flush=True,
        )


def rollout(args: argparse.Namespace, commands: list[float], case: str) -> dict:
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    scene_xml = spec.MODEL.parent / f"scene_{args.terrain}.xml"
    model = mujoco.MjModel.from_xml_path(str(scene_xml))
    data = mujoco.MjData(model)

    legs = [model.joint(n).qposadr[0] for n in spec.LEGS]
    leg_v = [model.joint(n).dofadr[0] for n in spec.LEGS]
    arms = [model.joint(n).qposadr[0] for n in spec.ARMS]
    leg_act = [model.actuator(n).id for n in spec.LEGS]
    arm_act = [model.actuator(n).id for n in spec.ARMS]
    arm_body = {model.body(n).id for n in ("piper_base", "gripper_base", *(f"link{i}" for i in range(1, 9)))}
    foot_body = {model.body(n + "_foot").id for n in ("FL", "FR", "RL", "RR")}

    payload_id = model.body("payload").id
    model.body_inertia[payload_id] *= args.payload / model.body_mass[payload_id]
    model.body_mass[payload_id] = args.payload
    mujoco.mj_setConst(model, data)

    motion = Motion(1, "cpu")
    policy = StandardPolicy(args.policy)

    def reset_robot():
        mujoco.mj_resetData(model, data)
        data.qpos[2] = 0.32
        data.qpos[3] = 1.0
        data.qpos[legs] = spec.HOME_LEGS
        data.qpos[arms] = spec.HOME_ARM
        mujoco.mj_forward(model, data)
        motion.reset(torch.tensor([0]), random_arm=False)
        policy.reset()

    reset_robot()
    initial_phase = (np.array([0.0, 0.5, 0.5, 0.0]) + 1.4 * spec.CONTROL_DT) % 1.0
    phase = initial_phase.copy()
    base_id = model.body("base").id

    squared_errors = np.zeros(5)
    samples = 0
    simulated_steps = 0
    reset_events = []
    failure = None
    collision_pairs = []
    arm_error_time = 0.0

    use_gui = (not args.headless) and (args.keyboard or args.viewer)
    keyboard = KeyboardCommands(commands) if (use_gui and args.keyboard) else None
    fixed_target = np.array(commands, dtype=float)
    viewer = None
    if use_gui:
        from mujoco import viewer as mjviewer

        if keyboard is not None:
            print(
                "Keyboard: W/S vx, A/D vy, Q/E wz, I/K pitch, U/O dh, 0 zero-all",
                flush=True,
            )
        viewer = mjviewer.launch_passive(model, data, key_callback=keyboard.on_key if keyboard else None)

    renderer = None
    video_frames = []
    if args.video is not None:
        renderer = mujoco.Renderer(model, height=480, width=640)
        cam = mujoco.MjvCamera()
        cam.type = mujoco.mjtCamera.mjCAMERA_TRACKING
        cam.trackbodyid = base_id
        cam.distance = 1.8
        cam.elevation = -22.0
        cam.azimuth = 135.0

    previous_target = np.array(spec.HOME_LEGS, dtype=float)
    steps = count() if args.seconds is None else range(round(args.seconds / spec.CONTROL_DT))
    hold_arm = not args.arm_motion

    try:
        for step in steps:
            if viewer and not viewer.is_running():
                break
            start = time.monotonic()
            rotation, linear_b, angular_b, base_position = refresh_base_state(model, data, base_id)
            clocks = phase if motion.commands[0, :3].norm() > 0.01 else np.full(4, -1.0)
            frame = observation(
                linear_b,
                angular_b,
                rotation.T @ np.array([0.0, 0.0, -1.0]),
                motion.commands[0].numpy(),
                data.qpos[legs],
                data.qvel[leg_v],
                policy.previous,
                clocks,
                data.qpos[arms],
            )
            target = policy.infer(frame)
            motion.advance(
                torch.tensor(data.qpos[arms], dtype=torch.float32).reshape(1, 6),
                spec.CONTROL_DT,
                random_commands=False,
                update_commands=False,
                update_arm=not hold_arm,
            )
            for sub in range(spec.DECIMATION):
                delayed = previous_target if args.motor_delay and sub == 0 else target
                leg_tau = spec.LEG_KP * (delayed - data.qpos[legs]) - spec.LEG_KD * data.qvel[leg_v]
                data.ctrl[leg_act] = np.clip(
                    leg_tau,
                    model.actuator_ctrlrange[leg_act, 0],
                    model.actuator_ctrlrange[leg_act, 1],
                )
                data.ctrl[arm_act] = spec.HOME_ARM if hold_arm else motion.arm[0].numpy()
                mujoco.mj_step(model, data)

            simulated_steps = step + 1
            previous_target = target.copy()
            rotation, linear_b, angular_b, base_position = refresh_base_state(model, data, base_id)
            pitch = math.asin(np.clip(-rotation[2, 0], -1.0, 1.0))
            roll = math.atan2(rotation[2, 1], rotation[2, 2])

            ground_hits = []
            yaw = math.atan2(rotation[1, 0], rotation[0, 0])
            for x in np.linspace(-0.3, 0.3, 4):
                for y in np.linspace(-0.3, 0.3, 4):
                    point = base_position + np.array(
                        [math.cos(yaw) * x - math.sin(yaw) * y, math.sin(yaw) * x + math.cos(yaw) * y, 1.0]
                    )
                    geomid = np.array([-1], dtype=np.int32)
                    ray = mujoco.mj_ray(
                        model,
                        data,
                        point,
                        np.array([0.0, 0.0, -1.0]),
                        np.array([1, 0, 0, 0, 0, 0], dtype=np.uint8),
                        1,
                        -1,
                        geomid,
                    )
                    if ray >= 0:
                        ground_hits.append(point[2] - ray)
            ground = float(np.mean(ground_hits)) if ground_hits else float("nan")
            terrain_pitch = (
                float(terrain_pitch_from_heights(torch.tensor([ground_hits])).item())
                if len(ground_hits) == 16
                else float("nan")
            )

            contacts = False
            for contact_id, contact in enumerate(data.contact):
                a, b = int(model.geom_bodyid[contact.geom1]), int(model.geom_bodyid[contact.geom2])
                force = np.zeros(6)
                mujoco.mj_contactForce(model, data, contact_id, force)
                if np.linalg.norm(force[:3]) > 5.0:
                    if a in arm_body or b in arm_body or (a == 0 and b not in foot_body) or (b == 0 and a not in foot_body):
                        contacts = True
                        collision_pairs.append([model.body(a).name, model.body(b).name])

            command = motion.commands[0].numpy()
            arm_ref = np.asarray(spec.HOME_ARM) if hold_arm else motion.arm[0].numpy()
            if data.time > args.settle + 2.0 and np.isfinite(terrain_pitch):
                errors = np.array(
                    [
                        np.linalg.norm(linear_b[:2] - command[:2]),
                        abs(angular_b[2] - command[2]),
                        abs(pitch - terrain_pitch - command[3]),
                        abs(base_position[2] - ground - spec.BASE_HEIGHT - command[4]),
                        np.max(np.abs(data.qpos[arms] - arm_ref)),
                    ]
                )
                if np.isfinite(errors).all():
                    squared_errors += errors**2
                    samples += 1

            arm_error_time = (
                arm_error_time + spec.CONTROL_DT if np.max(np.abs(data.qpos[arms] - arm_ref)) > 0.12 else 0.0
            )
            if not np.isfinite(data.qpos).all() or not np.isfinite(data.qvel).all() or not np.isfinite(ground) or not np.isfinite(terrain_pitch):
                failure = "nonfinite"
            elif abs(roll) > 0.8 or abs(pitch) > 0.8 or base_position[2] - ground < 0.08:
                failure = "fall"
            elif contacts:
                failure = "undesired_contact"
            elif (not hold_arm) and motion.fault.item():
                failure = "arm_arrival_timeout"
            elif arm_error_time > 0.5:
                failure = "arm_tracking_error"

            if failure:
                if keyboard is None:
                    break
                elapsed = simulated_steps * spec.CONTROL_DT
                reset_events.append(
                    dict(
                        simulated_seconds=elapsed,
                        failure=failure,
                        collision_pairs=collision_pairs,
                        target_commands=keyboard.target().tolist(),
                    )
                )
                print(f"{elapsed:.2f}s: {failure}; resetting robot and clearing commands", flush=True)
                with viewer.lock():
                    reset_robot()
                keyboard.clear()
                phase = initial_phase.copy()
                previous_target = np.array(spec.HOME_LEGS, dtype=float)
                arm_error_time = 0.0
                failure = None
                collision_pairs = []

            requested = keyboard.target() if keyboard is not None else fixed_target
            if data.time < args.settle:
                requested = np.zeros(5)
            motion.set_commands(torch.tensor(requested, dtype=torch.float32).reshape(1, 5))
            motion.advance(
                torch.tensor(data.qpos[arms], dtype=torch.float32).reshape(1, 6),
                spec.CONTROL_DT,
                random_commands=False,
                update_arm=False,
            )
            phase = (phase + 1.4 * spec.CONTROL_DT) % 1.0

            if renderer is not None and step % 2 == 0:  # 25 fps
                renderer.update_scene(data, camera=cam)
                video_frames.append(renderer.render().copy())
            if viewer:
                if not viewer.is_running():
                    break
                viewer.sync()
            if args.realtime or viewer:
                time.sleep(max(0.0, spec.CONTROL_DT - (time.monotonic() - start)))
    except KeyboardInterrupt:
        if keyboard is None:
            raise
    finally:
        if viewer:
            viewer.close()
        if renderer is not None:
            renderer.close()

    if args.video is not None and video_frames:
        import imageio.v2 as imageio

        args.video.parent.mkdir(parents=True, exist_ok=True)
        imageio.mimsave(str(args.video), video_frames, fps=25)
        print(f"Saved video to {args.video} ({len(video_frames)} frames)", flush=True)

    rms = np.sqrt(squared_errors / samples).tolist() if samples else None
    passed = failure is None and rms is not None and all(v < t for v, t in zip(rms, [0.25, 0.2, 0.12, 0.04, 0.06]))
    result = dict(
        case=case,
        terrain=args.terrain,
        commands=commands,
        hold_arm=hold_arm,
        seed=args.seed,
        payload_kg=args.payload,
        simulated_seconds=float(data.time),
        failure=failure,
        collision_pairs=collision_pairs,
        rmse=dict(zip(["velocity_m_s", "yaw_rad_s", "pitch_rad", "height_m", "arm_rad"], rms)) if rms else None,
        passed=passed,
        kind="policy_keyboard" if keyboard is not None else "policy_sim2sim",
    )
    if keyboard is not None:
        result.update(
            passed=None,
            simulated_seconds=simulated_steps * spec.CONTROL_DT,
            final_target_commands=keyboard.target().tolist(),
            reset_events=reset_events,
        )
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--policy", type=Path, default=DEFAULT_POLICY, help="Exported policy directory (default: latest hip095)")
    p.add_argument("--terrain", choices=["flat", "rough"], default="flat")
    p.add_argument("--commands", type=float, nargs=5, default=[0.0, 0.0, 0.0, 0.0, 0.0], metavar=("VX", "VY", "WZ", "PITCH", "DH"))
    p.add_argument("--seconds", type=float, default=None, help="Simulation duration (default: 15s headless / unlimited keyboard)")
    p.add_argument("--settle", type=float, default=2.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--payload", type=float, default=0.1)
    p.add_argument("--motor-delay", type=int, choices=[0, 1], default=1)
    p.add_argument("--keyboard", action="store_true", help="Open MuJoCo viewer with 5-axis keyboard control")
    p.add_argument("--viewer", action="store_true", help="Open passive MuJoCo viewer")
    p.add_argument("--headless", action="store_true", help="Disable GUI viewer")
    p.add_argument("--realtime", action="store_true")
    p.add_argument("--arm-motion", action="store_true", help="Enable random arm motion (default holds HOME_ARM)")
    p.add_argument("--suite", action="store_true", help="Run 10-case flat validation suite")
    p.add_argument("--video", type=Path, default=None, help="Optional output MP4 path")
    p.add_argument("--report", type=Path, default=None, help="Optional JSON report path")
    args = p.parse_args()

    if not args.headless and not args.suite and not args.viewer and not args.keyboard and args.video is None:
        args.keyboard = True
    if args.seconds is None and not (args.keyboard and not args.headless):
        args.seconds = 10.0 if args.suite else 15.0

    if not np.isfinite(args.commands).all() or np.any(np.array(args.commands) < spec.COMMAND_LOW) or np.any(np.array(args.commands) > spec.COMMAND_HIGH):
        p.error("commands outside policy training ranges")

    cases = (
        [("custom", args.commands)]
        if not args.suite
        else [
            ("stand", [0, 0, 0, 0, 0]),
            ("pitch_forward", [0, 0, 0, 0.2, 0]),
            ("pitch_back", [0, 0, 0, -0.2, 0]),
            ("lower", [0, 0, 0, 0, -0.06]),
            ("pose_combined", [0, 0, 0, 0.15, -0.05]),
            ("forward", [0.2, 0, 0, 0, 0]),
            ("backward", [-0.15, 0, 0, 0, 0]),
            ("lateral", [0, 0.1, 0, 0, 0]),
            ("turn", [0, 0, 0.2, 0, 0]),
            ("walk_pose", [0.1, 0, 0.1, 0.1, -0.03]),
        ]
    )
    results = [rollout(args, cmds, name) for name, cmds in cases]
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(results, indent=2, allow_nan=False) + "\n")
    print(json.dumps(results, indent=2, allow_nan=False))
    if args.keyboard and not args.headless:
        return int(results[0]["failure"] is not None)
    return 0 if all(x["passed"] for x in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
