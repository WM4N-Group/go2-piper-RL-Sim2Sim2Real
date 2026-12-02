"""Standalone Isaac Lab visual stair-climbing simulator for ClimbSkill (zero external repo dependency)."""
from __future__ import annotations

import argparse
from dataclasses import MISSING
import json
import math
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sim")]

from climb_skill import (
    ARM_KD,
    ARM_KP,
    ARMS,
    CAMERA_RAW_H,
    CAMERA_RAW_W,
    CONTROL_DT,
    DECIMATION,
    DEFAULT_CMD_VX,
    DEFAULT_ISAAC_USD,
    DEFAULT_POLICY_DIR,
    DEPTH_MAX_DIST,
    DT,
    FOOT_BODIES,
    HOME_ARM,
    HOME_LEGS,
    LEG_KD,
    LEG_KP,
    LEGS,
    ClimbConfig,
    ClimbSkill,
    ClimbState,
)
from stairs_scene import build_isaac_stairs_trimesh

from isaaclab.app import AppLauncher

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_DIR)
parser.add_argument("--usd", type=Path, default=DEFAULT_ISAAC_USD)
parser.add_argument("--num-steps", type=int, default=6)
parser.add_argument("--step-height", type=float, default=0.15)
parser.add_argument("--step-depth", type=float, default=0.30)
parser.add_argument("--stair-width", type=float, default=3.2)
parser.add_argument("--start-dist", type=float, default=1.2)
parser.add_argument("--start-yaw-deg", type=float, default=0.0)
parser.add_argument("--cmd-vx", type=float, default=DEFAULT_CMD_VX)
parser.add_argument("--seconds", type=float, default=14.0)
parser.add_argument("--no-delay", action="store_true")
parser.add_argument("--real-time", action="store_true", default=False)
parser.add_argument("--report", type=Path, default=None)
AppLauncher.add_app_launcher_args(parser)
args_cli = parser.parse_args()

app_launcher = AppLauncher(args_cli)
simulation_app = app_launcher.app

import numpy as np
import torch

import isaaclab.sim as sim_utils
from isaaclab.actuators import DCMotorCfg, ImplicitActuatorCfg
from isaaclab.assets import ArticulationCfg, AssetBaseCfg
from isaaclab.scene import InteractiveScene, InteractiveSceneCfg
from isaaclab.sensors import ContactSensorCfg, RayCasterCameraCfg
from isaaclab.sensors.ray_caster.patterns import PinholeCameraPatternCfg
from isaaclab.terrains import SubTerrainBaseCfg, TerrainGeneratorCfg, TerrainImporterCfg
from isaaclab.utils import configclass
from isaaclab.utils.math import euler_xyz_from_quat, quat_from_euler_xyz, wrap_to_pi


def _camera_ros_quat() -> tuple[float, float, float, float]:
    """Exact Isaaclab_Parkour CAMERA_CFG rotation: 20 deg downward pitch in ROS camera convention."""
    r, p, y = math.radians(180.0), math.radians(70.0), math.radians(-90.0)
    cy, sy = math.cos(y * 0.5), math.sin(y * 0.5)
    cr, sr = math.cos(r * 0.5), math.sin(r * 0.5)
    cp, sp = math.cos(p * 0.5), math.sin(p * 0.5)
    qw = cy * cr * cp + sy * sr * sp
    qx = cy * sr * cp - sy * cr * sp
    qy = cy * cr * sp + sy * sr * cp
    qz = sy * cr * cp - cy * sr * sp
    return (qw, qx, qy, -qz)


@configclass
class StraightStairsSubTerrainCfg(SubTerrainBaseCfg):
    function = build_isaac_stairs_trimesh
    approach_len: float = 4.0
    start_dist: float = 1.2
    num_steps: int = 6
    step_height: float = 0.15
    step_depth: float = 0.30
    stair_width: float = 3.2


def build_robot_cfg(usd_path: Path) -> ArticulationCfg:
    return ArticulationCfg(
        prim_path="{ENV_REGEX_NS}/Robot",
        spawn=sim_utils.UsdFileCfg(
            usd_path=str(usd_path),
            activate_contact_sensors=True,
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
class ClimbSceneCfg(InteractiveSceneCfg):
    terrain: TerrainImporterCfg = MISSING
    dome_light = AssetBaseCfg(
        prim_path="/World/Light",
        spawn=sim_utils.DomeLightCfg(intensity=2200.0, color=(0.88, 0.88, 0.88)),
    )
    robot: ArticulationCfg = MISSING
    contact_forces = ContactSensorCfg(
        prim_path="{ENV_REGEX_NS}/Robot/base/.*",
        history_length=2,
        track_air_time=True,
        debug_vis=False,
        force_threshold=1.0,
    )
    depth_camera = RayCasterCameraCfg(
        prim_path="{ENV_REGEX_NS}/Robot/base/base",
        update_period=CONTROL_DT,
        data_types=["distance_to_camera"],
        offset=RayCasterCameraCfg.OffsetCfg(
            pos=(0.33, 0.0, 0.08),
            rot=_camera_ros_quat(),
            convention="ros",
        ),
        depth_clipping_behavior="max",
        pattern_cfg=PinholeCameraPatternCfg(
            focal_length=11.041,
            horizontal_aperture=20.955,
            vertical_aperture=12.240,
            height=CAMERA_RAW_H,
            width=CAMERA_RAW_W,
        ),
        mesh_prim_paths=["/World/ground"],
        max_distance=DEPTH_MAX_DIST,
    )


def main() -> int:
    sim_cfg = sim_utils.SimulationCfg(dt=DT, device=args_cli.device)
    sim = sim_utils.SimulationContext(sim_cfg)

    approach_len = 4.0
    stair_len = args_cli.num_steps * args_cli.step_depth
    top_len = 5.0
    terrain_size = (approach_len + stair_len + top_len, max(6.0, args_cli.stair_width + 2.0))

    scene_cfg = ClimbSceneCfg(num_envs=1, env_spacing=4.0)
    scene_cfg.robot = build_robot_cfg(args_cli.usd.resolve())
    scene_cfg.terrain = TerrainImporterCfg(
        prim_path="/World/ground",
        terrain_type="generator",
        terrain_generator=TerrainGeneratorCfg(
            size=terrain_size,
            border_width=2.0,
            num_rows=1,
            num_cols=1,
            horizontal_scale=0.08,
            vertical_scale=0.005,
            sub_terrains={
                "stairs": StraightStairsSubTerrainCfg(
                    proportion=1.0,
                    approach_len=approach_len,
                    start_dist=args_cli.start_dist,
                    num_steps=args_cli.num_steps,
                    step_height=args_cli.step_height,
                    step_depth=args_cli.step_depth,
                    stair_width=args_cli.stair_width,
                )
            },
        ),
        physics_material=sim_utils.RigidBodyMaterialCfg(
            static_friction=1.0,
            dynamic_friction=1.0,
            restitution=0.0,
            friction_combine_mode="average",
            restitution_combine_mode="average",
        ),
        debug_vis=False,
    )

    scene = InteractiveScene(scene_cfg)
    sim.reset()

    robot = scene["robot"]
    contact_sensor = scene["contact_forces"]
    depth_cam = scene["depth_camera"]
    device = robot.device

    leg_ids, _ = robot.find_joints(list(LEGS), preserve_order=True)
    arm_ids, _ = robot.find_joints(list(ARMS), preserve_order=True)
    foot_ids, _ = contact_sensor.find_bodies(list(FOOT_BODIES), preserve_order=True)

    # Spawn robot at terrain origin (start_dist in front of first step) with optional yaw angle
    origin_w = scene.terrain.env_origins[0].clone()
    stair_start_x = float(origin_w[0].item()) + args_cli.start_dist
    stair_end_x = stair_start_x + args_cli.num_steps * args_cli.step_depth
    top_height = args_cli.num_steps * args_cli.step_height

    yaw0 = math.radians(args_cli.start_yaw_deg)
    root_state = robot.data.default_root_state.clone()
    root_state[0, 0] = origin_w[0]
    root_state[0, 1] = origin_w[1]
    root_state[0, 2] = 0.34
    q0 = quat_from_euler_xyz(
        torch.tensor([0.0], device=device),
        torch.tensor([0.0], device=device),
        torch.tensor([yaw0], device=device),
    )
    root_state[0, 3:7] = q0[0]
    root_state[0, 7:13] = 0.0
    robot.write_root_pose_to_sim(root_state[:, :7])
    robot.write_root_velocity_to_sim(root_state[:, 7:13])

    jpos = robot.data.default_joint_pos.clone()
    jvel = torch.zeros_like(jpos)
    robot.write_joint_state_to_sim(jpos, jvel)
    arm_home_t = torch.tensor(HOME_ARM, dtype=torch.float32, device=device).unsqueeze(0)
    leg_home_t = torch.tensor(HOME_LEGS, dtype=torch.float32, device=device).unsqueeze(0)
    robot.set_joint_position_target(leg_home_t, joint_ids=leg_ids)
    robot.set_joint_position_target(arm_home_t, joint_ids=arm_ids)
    scene.write_data_to_sim()

    if not args_cli.headless:
        ox, oy = float(origin_w[0].item()), float(origin_w[1].item())
        sim.set_camera_view(eye=[ox - 1.5, oy + 2.5, 1.5], target=[ox + 1.5, oy, 0.5])

    # Short settle on flat approach
    for _ in range(round(0.4 / DT)):
        robot.set_joint_position_target(leg_home_t, joint_ids=leg_ids)
        robot.set_joint_position_target(arm_home_t, joint_ids=arm_ids)
        scene.write_data_to_sim()
        sim.step(render=False)
        scene.update(dt=DT)

    skill = ClimbSkill(
        policy_dir=args_cli.policy,
        cfg=ClimbConfig(cmd_vx=args_cli.cmd_vx, use_action_delay=not args_cli.no_delay),
        device=str(device),
    )
    skill.reset()

    total_steps = round(args_cli.seconds / CONTROL_DT)
    fell = False
    max_arm_err = 0.0
    max_z = 0.0
    topped_time = None

    for step in range(total_steps):
        if not simulation_app.is_running():
            break
        t0 = time.monotonic()

        pos_w = robot.data.root_pos_w[0].detach().cpu().numpy()
        roll_t, pitch_t, yaw_t = euler_xyz_from_quat(robot.data.root_quat_w)
        roll = float(wrap_to_pi(roll_t)[0].item())
        pitch = float(wrap_to_pi(pitch_t)[0].item())
        yaw = float(wrap_to_pi(yaw_t)[0].item())
        ang_vel_b = robot.data.root_ang_vel_b[0].detach().cpu().numpy()
        leg_pos = robot.data.joint_pos[0, leg_ids].detach().cpu().numpy()
        leg_vel = robot.data.joint_vel[0, leg_ids].detach().cpu().numpy()
        arm_pos = robot.data.joint_pos[0, arm_ids].detach().cpu().numpy()
        max_arm_err = max(max_arm_err, float(np.max(np.abs(arm_pos - HOME_ARM))))
        max_z = max(max_z, float(pos_w[2]))

        f_cur = contact_sensor.data.net_forces_w_history[0, 0, foot_ids]
        foot_contact = (torch.norm(f_cur, dim=-1) > 2.0).detach().cpu().numpy()

        state = ClimbState(
            roll=roll,
            pitch=pitch,
            ang_vel_b=ang_vel_b,
            leg_pos=leg_pos,
            leg_vel=leg_vel,
            foot_contact=foot_contact,
            arm_pos=arm_pos,
        )

        raw_depth = None
        if step % 5 == 0:
            raw_depth = depth_cam.data.output["distance_to_camera"][0].squeeze(-1).detach().cpu().numpy()

        leg_target, arm_target, _ = skill.step(state, raw_depth, depth_is_zplane=False)

        leg_t = torch.tensor(leg_target, dtype=torch.float32, device=device).unsqueeze(0)
        arm_t = torch.tensor(arm_target, dtype=torch.float32, device=device).unsqueeze(0)
        for sub in range(DECIMATION):
            robot.set_joint_position_target(leg_t, joint_ids=leg_ids)
            robot.set_joint_position_target(arm_t, joint_ids=arm_ids)
            scene.write_data_to_sim()
            sim.step(render=(not args_cli.headless) and (sub == DECIMATION - 1))
            scene.update(dt=DT)

        sim_t = (step + 1) * CONTROL_DT
        if (pos_w[0] >= stair_end_x + 0.15) and (pos_w[2] >= top_height + 0.20):
            if topped_time is None:
                topped_time = round(sim_t, 2)

        if abs(roll) > 1.2 or abs(pitch) > 1.2 or pos_w[2] < 0.12:
            fell = True
            if args_cli.headless:
                break

        if args_cli.real_time or not args_cli.headless:
            sleep_t = CONTROL_DT - (time.monotonic() - t0)
            if sleep_t > 0:
                time.sleep(sleep_t)

    pos_w = robot.data.root_pos_w[0].detach().cpu().numpy()
    _, _, yaw_t = euler_xyz_from_quat(robot.data.root_quat_w)
    yaw = float(wrap_to_pi(yaw_t)[0].item())
    lin_vel_b = robot.data.root_lin_vel_b[0].detach().cpu().numpy()

    dz = float(pos_w[2] - top_height)
    dx_past = float(pos_w[0] - stair_end_x)
    topped = (not fell) and (dz >= 0.20) and (dx_past >= 0.15)
    stopped = float(np.linalg.norm(lin_vel_b[:2])) < 0.15

    summary = dict(
        simulator="isaac",
        num_steps=args_cli.num_steps,
        step_height_m=args_cli.step_height,
        step_depth_m=args_cli.step_depth,
        top_height_m=round(top_height, 3),
        start_dist_m=args_cli.start_dist,
        start_yaw_deg=args_cli.start_yaw_deg,
        cmd_vx=args_cli.cmd_vx,
        fell=fell,
        topped=topped,
        topped_and_stopped=bool(topped and stopped),
        topped_time_s=topped_time,
        final_pos_w=[round(float(v), 3) for v in pos_w],
        dz_above_top_m=round(dz, 3),
        dx_past_stair_end_m=round(dx_past, 3),
        final_yaw_deg=round(math.degrees(yaw), 2),
        final_speed_mps=round(float(np.linalg.norm(lin_vel_b[:2])), 3),
        max_z_m=round(max_z, 3),
        max_arm_err_rad=round(max_arm_err, 4),
    )
    if args_cli.report is not None:
        args_cli.report.parent.mkdir(parents=True, exist_ok=True)
        args_cli.report.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if topped else 1


if __name__ == "__main__":
    code = main()
    os._exit(code)
