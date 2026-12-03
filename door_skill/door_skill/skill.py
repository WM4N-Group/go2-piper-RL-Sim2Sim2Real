"""Unified DoorSkill interface wrapping frozen go2_piper_hip095 legs + DoorIKTeacher (and future visual student)."""
from __future__ import annotations

from pathlib import Path
import mujoco
import numpy as np

from . import contract as C
from .backend import FrozenLocomotionBackend
from .ik import Piper6DIK
from .teacher import DoorIKTeacher, DoorTeacherConfig


class DoorSkill:
    """High-level physical door-opening skill for Go2 + Standard PiPER."""

    def __init__(
        self,
        kinematics_model: mujoco.MjModel,
        locomotion_policy_dir: Path | str = C.DEFAULT_LOCOMOTION_POLICY_DIR,
        teacher_cfg: DoorTeacherConfig | None = None,
        backend: str = "auto",
        device: str = "cpu",
    ):
        self.locomotion = FrozenLocomotionBackend(
            policy_dir=locomotion_policy_dir, backend=backend, device=device
        )
        self.ik = Piper6DIK(kinematics_model, site_name="attachment_site")
        self.teacher = DoorIKTeacher(self.ik, cfg=teacher_cfg)

    def reset(self, arm_q_init: np.ndarray | None = None) -> None:
        self.locomotion.reset()
        self.teacher.reset(arm_q_init=arm_q_init)

    def step_teacher(
        self,
        state: C.DoorRobotState,
        target: C.DoorTarget,
        qpos_full: np.ndarray,
        residual_action_10d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float, dict]:
        """Advance one 50 Hz control step using privileged Teacher + frozen go2_piper_hip095 legs.

        Returns:
            (leg_q_target_12, arm_q_target_6, gripper_target_m, info)
        """
        cmd_5d, arm_q_target, gripper_target, info = self.teacher.step(
            state, target, qpos_full, residual_action_10d=residual_action_10d
        )
        leg_q_target, ramped = self.locomotion.infer(
            lin_vel_b=state.lin_vel_b,
            ang_vel_b=state.ang_vel_b,
            gravity_b=state.gravity_b,
            leg_pos=state.leg_pos,
            leg_vel=state.leg_vel,
            arm_pos=state.arm_pos,
            target_cmd_5d=cmd_5d,
            dt=C.CONTROL_DT,
        )
        info["ramped_cmd_5d"] = ramped.tolist()
        return leg_q_target, arm_q_target, gripper_target, info
