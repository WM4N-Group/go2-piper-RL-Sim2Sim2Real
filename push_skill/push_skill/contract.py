"""PushSkill contract aligned with locomotion_policy (go2_piper_hip095), nav_skill, climb_skill, and door_skill."""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_ROOT.parent
DEFAULT_LOCOMOTION_POLICY_DIR = SKILL_ROOT / "policy/locomotion"
SHARED_ASSETS_DIR = REPO_ROOT / "locomotion_policy/sim2sim/assets"
STANDARD_BASE_XML = SHARED_ASSETS_DIR / "go2_piper_standard.xml"
MUJOCO_ASSETS_DIR = SKILL_ROOT / "assets/mujoco"
DEFAULT_ROBOT_XML = MUJOCO_ASSETS_DIR / "go2_piper_standard_push.xml"
DEFAULT_BOX_SCENE_XML = MUJOCO_ASSETS_DIR / "box_scene.xml"

LEGS = (
    "FL_hip_joint", "FR_hip_joint", "RL_hip_joint", "RR_hip_joint",
    "FL_thigh_joint", "FR_thigh_joint", "RL_thigh_joint", "RR_thigh_joint",
    "FL_calf_joint", "FR_calf_joint", "RL_calf_joint", "RR_calf_joint",
)
ARMS = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")

HOME_LEGS = np.array([0.0] * 4 + [0.9] * 4 + [-1.8] * 4, dtype=np.float32)
HOME_ARM = np.array([0.0, 1.0, -1.2, 0.0, 0.2, 0.0], dtype=np.float32)
ARM_OBSERVATION_REFERENCE = np.zeros(6, dtype=np.float32)

DT = 0.005
DECIMATION = 4
CONTROL_DT = DT * DECIMATION  # 0.02 s (50 Hz)
HISTORY = 5
FRAME_SIZE = 60
GAIT_FREQ_HZ = 2.0
ACTION_SCALE = 0.5
ACTION_CLIP = 6.0
ACTION_ALPHA = 0.8
LEG_KP = 20.0
LEG_KD = 1.5
ARM_KP = 80.0
ARM_KD = 6.0
ARM_TORQUE_LIMIT = 20.0
GRIPPER_KP = 800.0
GRIPPER_KD = 12.0
GRIPPER_FORCE_LIMIT = 25.0
PUSH_GRIPPER_OPEN_M = 0.015  # 30 mm steady two-finger pushing pad spacing

COMMAND_LOW = np.array([-0.5, -0.25, -0.5, -0.3, -0.08], dtype=np.float32)
COMMAND_HIGH = np.array([0.5, 0.25, 0.5, 0.3, 0.05], dtype=np.float32)
COMMAND_RATE = np.array([0.5, 0.5, 0.8, 0.3, 0.04], dtype=np.float32)

PUSH_DIRECTIONS = {
    "forward": 0.0,
    "left": math.pi * 0.5,
    "right": -math.pi * 0.5,
}

PUSH_PHASES = (
    "navigate",
    "align",
    "pre_reach",
    "contact",
    "push",
    "stop",
    "backoff",
    "retract",
    "success",
)

# Dual depth camera specs for future DAgger Student distillation
HEAD_DEPTH_HW = (64, 88)
WRIST_DEPTH_HW = (64, 88)
HEAD_DEPTH_RANGE_M = (0.10, 3.50)
WRIST_DEPTH_RANGE_M = (0.05, 1.50)

# Clearance_v2 safety audit margins (meters)
SELF_CLEARANCE_MIN_M = 0.015
ARM_FLOOR_MIN_M = 0.060
BODY_BOX_MIN_M = 0.140


@dataclass
class BoxSceneParams:
    """Physical box parameters (supports full size/mass/friction/yaw domain randomization)."""

    box_pos_xy: tuple[float, float] = (1.15, 0.0)
    box_size_xyz: tuple[float, float, float] = (0.40, 0.50, 0.40)
    box_yaw_rad: float = 0.0
    box_mass: float = 2.0
    box_friction: float = 0.35
    push_direction: str = "forward"  # "forward", "left", "right"
    target_push_dist_m: float = 0.55


@dataclass
class PushRobotState:
    base_pos_w: np.ndarray
    base_quat_wxyz: np.ndarray
    lin_vel_b: np.ndarray
    ang_vel_b: np.ndarray
    gravity_b: np.ndarray
    leg_pos: np.ndarray
    leg_vel: np.ndarray
    arm_pos: np.ndarray
    arm_vel: np.ndarray
    tcp_pos_w: np.ndarray
    tcp_rot_w: np.ndarray


@dataclass
class BoxTarget:
    box_pos_w: np.ndarray
    box_quat_wxyz: np.ndarray
    box_size_xyz: np.ndarray
    initial_box_pos_w: np.ndarray
    push_dir_xy: np.ndarray     # unit 2D vector in world XY
    push_yaw: float             # atan2(push_dir_y, push_dir_x)
    target_push_dist_m: float
    pad_box_force_n: float = 0.0
    non_arm_impulse_ns: float = 0.0
