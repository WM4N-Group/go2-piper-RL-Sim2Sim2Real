"""DoorSkill contract aligned identically with locomotion_policy (go2_piper_hip095), nav_skill, and climb_skill."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_ROOT.parent
DEFAULT_LOCOMOTION_POLICY_DIR = SKILL_ROOT / "policy/locomotion"
SHARED_ASSETS_DIR = REPO_ROOT / "locomotion_policy/sim2sim/assets"
STANDARD_BASE_XML = SHARED_ASSETS_DIR / "go2_piper_standard.xml"
MUJOCO_ASSETS_DIR = SKILL_ROOT / "assets/mujoco"
ISAAC_ASSETS_DIR = SKILL_ROOT / "assets/isaac"
DEFAULT_ROBOT_XML = MUJOCO_ASSETS_DIR / "go2_piper_standard_gripper.xml"
DEFAULT_DOOR_SCENE_XML = MUJOCO_ASSETS_DIR / "door_scene.xml"
DEFAULT_ISAAC_USD = REPO_ROOT / "nav_skill/assets/isaac/go2_piper_standard.usd"

# Exact joint order matching locomotion_policy / nav_skill / climb_skill
LEGS = (
    "FL_hip_joint", "FR_hip_joint", "RL_hip_joint", "RR_hip_joint",
    "FL_thigh_joint", "FR_thigh_joint", "RL_thigh_joint", "RR_thigh_joint",
    "FL_calf_joint", "FR_calf_joint", "RL_calf_joint", "RR_calf_joint",
)
ARMS = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")
GRIPPER_JOINTS = ("joint7", "joint8")

# Unified home pose shared by nav_skill, climb_skill, door_skill, and push_skill
HOME_LEGS = np.array([0.0] * 4 + [0.9] * 4 + [-1.8] * 4, dtype=np.float32)
HOME_ARM = np.array([0.0, 1.0, -1.2, 0.0, 0.2, 0.0], dtype=np.float32)
ARM_OBSERVATION_REFERENCE = np.zeros(6, dtype=np.float32)

# Standard PiPER gripper half-opening range [0.0, 0.035] m per finger (0..70 mm total opening)
GRIPPER_OPEN_M = 0.035
GRIPPER_CLOSED_M = 0.002

# Frozen go2_piper_hip095 locomotion contract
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

COMMAND_LOW = np.array([-0.5, -0.25, -0.5, -0.3, -0.08], dtype=np.float32)
COMMAND_HIGH = np.array([0.5, 0.25, 0.5, 0.3, 0.05], dtype=np.float32)
COMMAND_RATE = np.array([0.5, 0.5, 0.8, 0.3, 0.04], dtype=np.float32)

# Door task phases (9 active stages + terminal success)
DOOR_PHASES = (
    "approach",
    "pregrasp",
    "insert",
    "grasp",
    "press",
    "push",
    "release",
    "retract",
    "traverse",
    "success",
)

# Gripper TCP alignment in door frame (+x=door normal, +y=lever axis, +z=up):
# x_tcp along +y (lever), y_tcp along +z (finger closing vertical), z_tcp along +x (approach forward)
GRIP_R = np.array(
    [
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
    ],
    dtype=np.float64,
)

# Dual pure-depth camera specs for future DAgger Student distillation
HEAD_DEPTH_HW = (64, 88)
WRIST_DEPTH_HW = (64, 88)
HEAD_DEPTH_RANGE_M = (0.10, 3.50)
WRIST_DEPTH_RANGE_M = (0.05, 1.50)


@dataclass
class DoorSceneParams:
    """Physical parameters for the push-to-open lever door scene (supports full domain randomization)."""

    door_x: float = 0.90
    door_y: float = 0.0
    door_yaw_rad: float = 0.0
    door_width: float = 0.90
    door_height: float = 1.65
    door_mass: float = 8.0
    door_damping: float = 0.05
    door_frictionloss: float = 0.02
    handle_height: float = 0.83
    handle_x_offset: float = -0.065
    handle_y_from_hinge: float | None = None  # defaults to -(door_width - 0.17) so handle tracks latch edge
    handle_lever_length: float = 0.145
    handle_grasp_offset: float = 0.105
    handle_radius: float = 0.012
    handle_stiffness: float = 1.0
    handle_damping: float = 0.12
    door_open_limit_rad: float = 1.65  # ~95 deg

    def resolved_handle_y_from_hinge(self) -> float:
        if self.handle_y_from_hinge is not None:
            return float(self.handle_y_from_hinge)
        return -(float(self.door_width) - 0.17)


@dataclass
class DoorRobotState:
    """50 Hz proprioceptive robot state for DoorSkill."""

    base_pos_w: np.ndarray        # (3,) world base position [m]
    base_quat_wxyz: np.ndarray    # (4,) world orientation [w, x, y, z]
    lin_vel_b: np.ndarray         # (3,) base COM linear vel in base frame [m/s]
    ang_vel_b: np.ndarray         # (3,) base angular vel in base frame [rad/s]
    gravity_b: np.ndarray         # (3,) projected gravity in base frame
    leg_pos: np.ndarray           # (12,) LEGS order [rad]
    leg_vel: np.ndarray           # (12,) LEGS order [rad/s]
    arm_pos: np.ndarray           # (6,) ARMS order [rad]
    arm_vel: np.ndarray           # (6,) ARMS order [rad/s]
    gripper_pos: float            # joint7 half-opening [m] in [0, 0.035]
    tcp_pos_w: np.ndarray         # (3,) attachment_site world pos [m]
    tcp_rot_w: np.ndarray         # (3, 3) attachment_site world rotation


@dataclass
class DoorTarget:
    """Door handle and hinge geometry observation (privileged truth in Teacher; replaceable by perception)."""

    handle_grasp_pos_w: np.ndarray  # (3,) world grasp point on lever [m]
    hinge_pos_w: np.ndarray         # (3,) world door hinge origin [m]
    door_angle_rad: float           # door_hinge angle [rad], 0=closed, >0=pushed open
    handle_angle_rad: float         # handle_hinge angle [rad], 0=level, <0=pressed down
    bilateral_contact: bool         # both finger pads touching handle (>0.15 N)
    grasp_valid: bool               # stable bilateral low-slip grasp >= 0.25 s
    latch_unlocked: bool            # physical door latch released
    finger_forces_n: tuple[float, float] = (0.0, 0.0)
    rear_robot_x_w: float = -1.0    # legacy world-x rear collider (used if rear_robot_along_door_m is None)
    door_frame_yaw_rad: float = 0.0
    door_center_xy_w: np.ndarray | None = None
    door_width_m: float = 0.90
    handle_grasp_offset_m: float = 0.105
    rear_robot_along_door_m: float | None = None  # signed projection of rearmost collider along closed door normal
