"""Unified ABI constants and state container for the Go2 + Standard PiPER navigation skill."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import numpy as np

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_DIR = PACKAGE_ROOT / "policy"
DEFAULT_MUJOCO_DIR = PACKAGE_ROOT / "assets" / "mujoco"
DEFAULT_ISAAC_USD = PACKAGE_ROOT / "assets" / "isaac" / "go2_piper_standard.usd"

LEGS: tuple[str, ...] = tuple(
    f"{leg}_{joint}_joint" for joint in ("hip", "thigh", "calf") for leg in ("FL", "FR", "RL", "RR")
)
ARMS: tuple[str, ...] = tuple(f"joint{i}" for i in range(1, 7))

# Exact leg default stance and PiPER stow pose shared with the stair-climbing (climb) skill.
HOME_LEGS = np.array([0.0] * 4 + [0.9] * 4 + [-1.8] * 4, dtype=np.float32)
HOME_ARM = np.array([0.0, 1.0, -1.2, 0.0, 0.2, 0.0], dtype=np.float32)
ARM_OBSERVATION_REFERENCE = np.zeros(6, dtype=np.float32)

COMMAND_LOW = np.array([-0.5, -0.25, -0.5, -0.3, -0.08], dtype=np.float32)
COMMAND_HIGH = np.array([0.5, 0.25, 0.5, 0.3, 0.05], dtype=np.float32)
COMMAND_RATE = np.array([0.5, 0.5, 0.8, 0.3, 0.04], dtype=np.float32)

DT = 0.005
DECIMATION = 4
CONTROL_DT = DT * DECIMATION  # 0.02 s (50 Hz)

HISTORY = 5
FRAME_SIZE = 60
ACTION_SCALE = 0.5
ACTION_CLIP = 6.0
ACTION_ALPHA = 0.8

LEG_KP = 20.0
LEG_KD = 1.5
ARM_KP = 200.0
ARM_KD = 10.0
BASE_HEIGHT = 0.30
GAIT_FREQ_HZ = 1.4


@dataclass
class NavState:
    """Robot proprioceptive and pose state at one 50 Hz control step."""

    base_pos_w: np.ndarray  # (3,) world position [x, y, z] in meters
    base_yaw: float  # world heading yaw in radians
    lin_vel_b: np.ndarray  # (3,) base linear velocity in base frame [vx, vy, vz] (m/s)
    ang_vel_b: np.ndarray  # (3,) base angular velocity in base frame [wx, wy, wz] (rad/s)
    gravity_b: np.ndarray  # (3,) unit gravity vector projected into base frame
    leg_pos: np.ndarray  # (12,) leg joint positions in LEGS order (rad)
    leg_vel: np.ndarray  # (12,) leg joint velocities in LEGS order (rad/s)
    arm_pos: np.ndarray  # (6,) PiPER joint positions in ARMS order (rad)
