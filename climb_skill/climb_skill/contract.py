"""Shared constants and contract for Go2 + Standard PiPER visual stair-climbing skill."""
from __future__ import annotations

from pathlib import Path
import numpy as np

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_DIR = PACKAGE_ROOT / "policy"
DEFAULT_MUJOCO_DIR = PACKAGE_ROOT / "assets" / "mujoco"
DEFAULT_ISAAC_USD = PACKAGE_ROOT / "assets" / "isaac" / "go2_piper_standard.usd"

# Exact IsaacLab / MuJoCo joint order (matches nav_skill & locomotion_policy)
LEGS = (
    "FL_hip_joint",
    "FR_hip_joint",
    "RL_hip_joint",
    "RR_hip_joint",
    "FL_thigh_joint",
    "FR_thigh_joint",
    "RL_thigh_joint",
    "RR_thigh_joint",
    "FL_calf_joint",
    "FR_calf_joint",
    "RL_calf_joint",
    "RR_calf_joint",
)
ARMS = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")
FOOT_BODIES = ("FL_foot", "FR_foot", "RL_foot", "RR_foot")
FOOT_GEOMS = ("FL", "FR", "RL", "RR")

# Exact home posture aligned with nav_skill & locomotion_policy (hip095)
HOME_LEGS = np.array([0.0] * 4 + [0.9] * 4 + [-1.8] * 4, dtype=np.float32)
HOME_ARM = np.array([0.0, 1.0, -1.2, 0.0, 0.2, 0.0], dtype=np.float32)

# Simulation & control timing (50 Hz policy, 200 Hz physics)
DT = 0.005
DECIMATION = 4
CONTROL_DT = DT * DECIMATION  # 0.02 s

# ParkourDCMotor actuator gains & limits (identical to training & nav_skill)
LEG_KP = 20.0
LEG_KD = 1.5
ARM_KP = 200.0
ARM_KD = 10.0
EFFORT_LIMIT = np.array([23.7] * 8 + [45.43] * 4, dtype=np.float32)
SATURATION_EFFORT = EFFORT_LIMIT.copy()
VELOCITY_LIMIT = np.array([30.1] * 8 + [15.7] * 4, dtype=np.float32)

# Policy observation / action dimensions
ACTION_SCALE = 0.25
ACTION_CLIP = 4.8
OBS_CLIP = 100.0
NUM_PROP = 53
NUM_SCAN = 198
NUM_PRIV_EXPLICIT = 9
NUM_PRIV_LATENT = 29
NUM_HIST = 10
NUM_OBS = NUM_PROP + NUM_SCAN + NUM_PRIV_EXPLICIT + NUM_PRIV_LATENT + NUM_PROP * NUM_HIST  # 819
DEPTH_LATENT_DIM = 32
DEPTH_YAW_DIM = 2
DEPTH_OUT_DIM = DEPTH_LATENT_DIM + DEPTH_YAW_DIM  # 34
DEPTH_GRU_HIDDEN_SIZE = 512

# Speed command range from training CommandsCfg
CMD_VX_MIN = 0.30
CMD_VX_MAX = 0.60
DEFAULT_CMD_VX = 0.45

# Front D435i depth camera intrinsics & mount (pos=(0.33, 0, 0.08), 20 deg down pitch)
CAMERA_POS_B = (0.33, 0.0, 0.08)
CAMERA_PITCH_DOWN_DEG = 20.0
CAMERA_RAW_H = 60
CAMERA_RAW_W = 106
CAMERA_OUT_H = 58
CAMERA_OUT_W = 87
CAMERA_FOCAL_MM = 11.041
CAMERA_H_APERTURE_MM = 20.955
CAMERA_V_APERTURE_MM = 12.240
CAMERA_FOVY_DEG = 58.0
DEPTH_MAX_DIST = 3.5
DEPTH_UPDATE_DECIMATION = 5  # 50 Hz / 5 = 10 Hz
