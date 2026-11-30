"""Standalone Isaac Lab simulation runner for NavSkill (zero dependency on locomotion_policy)."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from nav_skill import (
    ARMS,
    ARM_KD,
    ARM_KP,
    COMMAND_HIGH,
    COMMAND_LOW,
    CONTROL_DT,
    DECIMATION,
    DEFAULT_ISAAC_USD,
    DEFAULT_POLICY_DIR,
    DT,
    HOME_ARM,
    HOME_LEGS,
    LEGS,
    LEG_KD,
    LEG_KP,
    NavGoalConfig,
    NavSkill,
    NavState,
)

from isaaclab.app import AppLauncher

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_DIR)
parser.add_argument("--usd", type=Path, default=DEFAULT_ISAAC_USD)
parser.add_argument("--backend", choices=["auto", "onnx", "jit"], default="auto")
parser.add_argument("--mode", choices=["vel", "pos"], default="vel")
parser.add_argument("--vel", type=float, nargs=3, default=[0.0, 0.0, 0.0], metavar=("VX", "VY", "WZ"))
parser.add_argument("--goal", type=float, nargs="+", default=[1.5, 0.0, 0.0], help="X Y [YAW]")
parser.add_argument("--frame", choices=["world", "robot"], default="world")
parser.add_argument("--pos-tol", type=float, default=0.08)
parser.add_argument("--yaw-tol", type=float, default=0.08)
parser.add_argument("--seconds", type=float, default=None)
parser.add_argument("--settle", type=float, default=1.0)
parser.add_argument("--stop-on-reach", action="store_true")
parser.add_argument("--real-time", action="store_true", default=False)
parser.add_argument("--video", type=Path, default=None, help="Optional MP4 path (enables cameras)")
parser.add_argument("--report", type=Path, default=None)
AppLauncher.add_app_launcher_args(parser)
args_cli = parser.parse_args()
if args_cli.mode == "pos" and len(args_cli.goal) not in (2, 3):
    parser.error("--goal expects 2 (X Y) or 3 (X Y YAW) floats")
if args_cli.video is not None:
    args_cli.enable_cameras = True

app_launcher = AppLauncher(args_cli)
simulation_app = app_launcher.app

import numpy as np
import torch

import isaaclab.sim as sim_utils
from isaaclab.actuators import DCMotorCfg, ImplicitActuatorCfg
from isaaclab.assets import ArticulationCfg, AssetBaseCfg
from isaaclab.scene import InteractiveScene, InteractiveSceneCfg
from isaaclab.utils import configclass
from isaaclab.utils.math import euler_xyz_from_quat


def build_robot_cfg(usd_path: Path) -> ArticulationCfg:
    return ArticulationCfg(
        prim_path="{ENV_REGEX_NS}/Robot",
        spawn=sim_utils.UsdFileCfg(
            usd_path=str(usd_path),
            activate_contact_sensors=False,
            rigid_props=sim_utils.RigidBodyPropertiesCfg(
                disable_gravity=False,
                retain_accelerations=False,
                linear_damping=0.0,
                angular_damping=0.0,
                max_linear_velocity=1000.0,
                max_angular_velocity=1000.0,
                max_depenetration_velocity=1.0,
            ),
            articulation_props=sim_utils.ArticulationRootPropertiesCfg(
                enabled_self_collisions=True,
                solver_position_iteration_count=8,
                solver_velocity_iteration_count=2,
            ),
        ),
        init_state=ArticulationCfg.InitialStateCfg(
            pos=(0.0, 0.0, 0.34),
            joint_pos={
                ".*_hip_joint": 0.0,
                ".*_thigh_joint": 0.9,
                ".*_calf_joint": -1.8,
                "joint1": float(HOME_ARM[0]),
                "joint2": float(HOME_ARM[1]),
                "joint3": float(HOME_ARM[2]),
                "joint4": float(HOME_ARM[3]),
                "joint5": float(HOME_ARM[4]),
                "joint6": float(HOME_ARM[5]),
            },
            joint_vel={".*": 0.0},
        ),
        actuators={
            "hip": DCMotorCfg(
                joint_names_expr=[".*_hip_joint"],
                effort_limit=23.7,
                saturation_effort=23.7,
                velocity_limit=30.1,
                stiffness=LEG_KP,
                damping=LEG_KD,
            ),
            "thigh": DCMotorCfg(
                joint_names_expr=[".*_thigh_joint"],
                effort_limit=23.7,
                saturation_effort=23.7,
                velocity_limit=30.1,
                stiffness=LEG_KP,
                damping=LEG_KD,
            ),
            "calf": DCMotorCfg(
                joint_names_expr=[".*_calf_joint"],
                effort_limit=45.43,
                saturation_effort=45.43,
                velocity_limit=15.7,
                stiffness=LEG_KP,
                damping=LEG_KD,
            ),
            "arm": ImplicitActuatorCfg(
                joint_names_expr=["joint[1-6]"],
                effort_limit_sim=20.0,
                velocity_limit_sim=1.0,
                stiffness=ARM_KP,
                damping=ARM_KD,
            ),
        },
    )


@configclass
class NavSceneCfg(InteractiveSceneCfg):
    ground = AssetBaseCfg(
        prim_path="/World/defaultGroundPlane",
        spawn=sim_utils.GroundPlaneCfg(
            physics_material=sim_utils.RigidBodyMaterialCfg(
                static_friction=1.0,
                dynamic_friction=1.0,
                restitution=0.0,
                friction_combine_mode="multiply",
                restitution_combine_mode="multiply",
            )
        ),
    )
    dome_light = AssetBaseCfg(
        prim_path="/World/Light",
        spawn=sim_utils.DomeLightCfg(intensity=2500.0, color=(0.85, 0.85, 0.85)),
    )
    robot: ArticulationCfg = None  # populated dynamically


class IsaacNavKeyboard:
    """GUI viewport keyboard control for velocity mode (W/S vx, A/D vy, Q/E wz, KEY_0 stop)."""

    def __init__(self, initial: list[float]):
        self.vel = np.array(initial[:3], dtype=np.float32)
        try:
            import carb.input
            import omni.appwindow

            win = omni.appwindow.get_default_app_window()
            if win is not None:
                self._input = carb.input.acquire_input_interface()
                self._kb = win.get_keyboard()
                self._key = carb.input.KeyboardInput
                self._ev = carb.input.KeyboardEventType
                self._bindings = {
                    self._key.W: (0, 0.05),
                    self._key.S: (0, -0.05),
                    self._key.A: (1, 0.05),
                    self._key.D: (1, -0.05),
                    self._key.Q: (2, 0.10),
                    self._key.E: (2, -0.10),
                }
                self._sub = self._input.subscribe_to_keyboard_events(self._kb, self._on_event)
                print("Isaac Nav Keyboard: W/S vx, A/D vy, Q/E wz, KEY_0 stop", flush=True)
        except Exception as exc:
            print(f"[INFO] Viewport keyboard unavailable ({exc}); using CLI --vel/--goal.", flush=True)

    def _on_event(self, event, *args, **kwargs):
        if event.type != self._ev.KEY_PRESS:
            return True
        if event.input == self._key.KEY_0:
            self.vel.fill(0.0)
        elif event.input in self._bindings:
            axis, delta = self._bindings[event.input]
            self.vel[axis] = float(np.clip(self.vel[axis] + delta, COMMAND_LOW[axis], COMMAND_HIGH[axis]))
        else:
            return True
        print(f"[IsaacNavKeyboard] vx={self.vel[0]:+.2f} vy={self.vel[1]:+.2f} wz={self.vel[2]:+.2f}", flush=True)
        return True


def main() -> int:
    sim_cfg = sim_utils.SimulationCfg(dt=DT, device=args_cli.device)
    sim = sim_utils.SimulationContext(sim_cfg)
    if not args_cli.headless:
        sim.set_camera_view(eye=[2.2, 2.2, 1.5], target=[0.0, 0.0, 0.3])

    scene_cfg = NavSceneCfg(num_envs=1, env_spacing=4.0)
    scene_cfg.robot = build_robot_cfg(args_cli.usd.resolve())
    scene = InteractiveScene(scene_cfg)

    sim.reset()
    robot = scene["robot"]
    device = robot.device

    leg_ids, _ = robot.find_joints(list(LEGS), preserve_order=True)
    arm_ids, _ = robot.find_joints(list(ARMS), preserve_order=True)
    arm_home_t = torch.tensor(HOME_ARM, dtype=torch.float32, device=device).unsqueeze(0)

    # Reset robot to exact default stance
    root_state = robot.data.default_root_state.clone()
    robot.write_root_pose_to_sim(root_state[:, :7])
    robot.write_root_velocity_to_sim(root_state[:, 7:])
    robot.write_joint_state_to_sim(robot.data.default_joint_pos.clone(), torch.zeros_like(robot.data.default_joint_vel))
    robot.set_joint_position_target(arm_home_t, joint_ids=arm_ids)
    scene.write_data_to_sim()
    sim.step(render=not args_cli.headless)
    scene.update(dt=DT)

    goal_cfg = NavGoalConfig(pos_tol=args_cli.pos_tol, yaw_tol=args_cli.yaw_tol)
    skill = NavSkill(policy_dir=args_cli.policy, backend=args_cli.backend, goal_cfg=goal_cfg)
    skill.reset()

    kbd = IsaacNavKeyboard(args_cli.vel) if (not args_cli.headless and args_cli.mode == "vel") else None
    total_seconds = args_cli.seconds if args_cli.seconds is not None else (
        20.0 if args_cli.mode == "pos" else (10.0 if args_cli.headless else 3600.0)
    )
    total_steps = round(total_seconds / CONTROL_DT)

    goal_set = False
    max_arm_err = 0.0
    fell = False
    reached_time = None
    last_info = {}
    sim_time = 0.0

    for step in range(total_steps):
        if not simulation_app.is_running():
            break
        t0 = time.monotonic()

        pos_w = robot.data.root_pos_w[0].detach().cpu().numpy()
        roll_t, pitch_t, yaw_t = euler_xyz_from_quat(robot.data.root_quat_w)
        roll = float(roll_t[0].item())
        pitch = float(pitch_t[0].item())
        yaw = float(yaw_t[0].item())
        lin_vel_b = robot.data.root_lin_vel_b[0].detach().cpu().numpy()
        ang_vel_b = robot.data.root_ang_vel_b[0].detach().cpu().numpy()
        gravity_b = robot.data.projected_gravity_b[0].detach().cpu().numpy()
        leg_pos = robot.data.joint_pos[0, leg_ids].detach().cpu().numpy()
        leg_vel = robot.data.joint_vel[0, leg_ids].detach().cpu().numpy()
        arm_pos = robot.data.joint_pos[0, arm_ids].detach().cpu().numpy()

        state = NavState(
            base_pos_w=pos_w,
            base_yaw=yaw,
            lin_vel_b=lin_vel_b,
            ang_vel_b=ang_vel_b,
            gravity_b=gravity_b,
            leg_pos=leg_pos,
            leg_vel=leg_vel,
            arm_pos=arm_pos,
        )

        if sim_time < args_cli.settle:
            skill.set_velocity(0.0, 0.0, 0.0)
        elif args_cli.mode == "vel":
            v = kbd.vel if kbd is not None else np.array(args_cli.vel, dtype=float)
            skill.set_velocity(float(v[0]), float(v[1]), float(v[2]))
        elif not goal_set:
            gx, gy = float(args_cli.goal[0]), float(args_cli.goal[1])
            gyaw = float(args_cli.goal[2]) if len(args_cli.goal) >= 3 else None
            skill.set_goal(gx, gy, yaw=gyaw, frame=args_cli.frame, cur_pos=pos_w, cur_yaw=yaw)
            goal_set = True

        leg_target, arm_target, info = skill.step(state, dt=CONTROL_DT)
        last_info = info
        if info.get("reached") and reached_time is None and goal_set:
            reached_time = sim_time

        leg_t = torch.tensor(leg_target, dtype=torch.float32, device=device).unsqueeze(0)
        arm_t = torch.tensor(arm_target, dtype=torch.float32, device=device).unsqueeze(0)
        for sub in range(DECIMATION):
            robot.set_joint_position_target(leg_t, joint_ids=leg_ids)
            robot.set_joint_position_target(arm_t, joint_ids=arm_ids)
            scene.write_data_to_sim()
            sim.step(render=(not args_cli.headless) and (sub == DECIMATION - 1))
            scene.update(dt=DT)

        sim_time += CONTROL_DT
        max_arm_err = max(max_arm_err, float(np.max(np.abs(arm_pos - HOME_ARM))))
        if abs(roll) > 0.8 or abs(pitch) > 0.8 or pos_w[2] < 0.12:
            fell = True
            if args_cli.headless:
                break

        if args_cli.real_time or not args_cli.headless:
            sleep_t = CONTROL_DT - (time.monotonic() - t0)
            if sleep_t > 0:
                time.sleep(sleep_t)

        if args_cli.stop_on_reach and reached_time is not None and (sim_time - reached_time) >= 1.5:
            break

    pos_w = robot.data.root_pos_w[0].detach().cpu().numpy()
    _, _, yaw_t = euler_xyz_from_quat(robot.data.root_quat_w)
    yaw = float(yaw_t[0].item())
    lin_vel_b = robot.data.root_lin_vel_b[0].detach().cpu().numpy()

    summary = dict(
        simulator="isaac",
        mode=args_cli.mode,
        simulated_seconds=round(sim_time, 3),
        fell=fell,
        final_pos_w=[round(float(x), 4) for x in pos_w],
        final_yaw_rad=round(yaw, 4),
        final_lin_vel_b=[round(float(x), 4) for x in lin_vel_b],
        max_arm_err_rad=round(max_arm_err, 4),
        reached=bool(last_info.get("reached", False)) if args_cli.mode == "pos" else None,
        reached_time_s=None if reached_time is None else round(reached_time, 3),
        pos_err_m=round(float(last_info.get("pos_err", 0.0)), 4),
        yaw_err_rad=round(float(last_info.get("yaw_err", 0.0)), 4),
    )
    if args_cli.report is not None:
        args_cli.report.parent.mkdir(parents=True, exist_ok=True)
        args_cli.report.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if (not fell and (args_cli.mode != "pos" or summary["reached"])) else 1


if __name__ == "__main__":
    code = main()
    simulation_app.close()
    raise SystemExit(code)
