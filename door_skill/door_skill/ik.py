"""6D damped-least-squares IK solver for standard 6-DoF PiPER mounted on Go2."""
from __future__ import annotations

import mujoco
import numpy as np
from scipy.spatial.transform import Rotation

from . import contract as C


class Piper6DIK:
    """Fast MuJoCo-kinematics 6D DLS IK solver operating on an isolated MjData scratch buffer."""

    def __init__(self, model: mujoco.MjModel, site_name: str = "attachment_site"):
        self.model = model
        self.work = mujoco.MjData(model)
        self.site_id = model.site(site_name).id
        self.arm_jids = [model.joint(n).id for n in C.ARMS]
        self.arm_q_adr = np.array([model.jnt_qposadr[j] for j in self.arm_jids], dtype=int)
        self.arm_v_adr = np.array([model.jnt_dofadr[j] for j in self.arm_jids], dtype=int)
        self.q_min = model.jnt_range[self.arm_jids, 0] + 0.015
        self.q_max = model.jnt_range[self.arm_jids, 1] - 0.015
        self._jacp = np.zeros((3, model.nv), dtype=np.float64)
        self._jacr = np.zeros((3, model.nv), dtype=np.float64)

    def solve(
        self,
        qpos_full: np.ndarray,
        target_pos_w: np.ndarray,
        target_rot_w: np.ndarray | None = None,
        *,
        seed_q: np.ndarray | None = None,
        iterations: int = 65,
        rot_weight: float = 0.28,
        damping: float = 0.0025,
        step_limit: float = 0.12,
    ) -> tuple[np.ndarray, float, float]:
        """Solve 6-DoF arm joint angles for target TCP pose.

        Returns:
            (arm_q_6, pos_err_m, rot_err_rad)
        """
        m = self.model
        d = self.work
        d.qpos[:] = qpos_full
        if seed_q is not None:
            d.qpos[self.arm_q_adr] = np.clip(np.asarray(seed_q, dtype=np.float64), self.q_min, self.q_max)

        pos_t = np.asarray(target_pos_w, dtype=np.float64)
        rot_t = None if target_rot_w is None else np.asarray(target_rot_w, dtype=np.float64)

        for _ in range(iterations):
            mujoco.mj_kinematics(m, d)
            mujoco.mj_comPos(m, d)
            ep = pos_t - d.site_xpos[self.site_id]
            mujoco.mj_jacSite(m, d, self._jacp, self._jacr, self.site_id)
            if rot_t is None:
                err = ep
                J = self._jacp[:, self.arm_v_adr]
            else:
                er = Rotation.from_matrix(rot_t @ d.site_xmat[self.site_id].reshape(3, 3).T).as_rotvec()
                err = np.r_[ep, rot_weight * er]
                J = np.vstack([self._jacp[:, self.arm_v_adr], rot_weight * self._jacr[:, self.arm_v_adr]])
            if float(np.linalg.norm(err)) < 0.0025:
                break
            dq = J.T @ np.linalg.solve(J @ J.T + damping * np.eye(J.shape[0]), err)
            d.qpos[self.arm_q_adr] = np.clip(
                d.qpos[self.arm_q_adr] + np.clip(dq, -step_limit, step_limit),
                self.q_min,
                self.q_max,
            )

        mujoco.mj_kinematics(m, d)
        pos_err = float(np.linalg.norm(pos_t - d.site_xpos[self.site_id]))
        rot_err = (
            0.0
            if rot_t is None
            else float(
                np.linalg.norm(
                    Rotation.from_matrix(rot_t @ d.site_xmat[self.site_id].reshape(3, 3).T).as_rotvec()
                )
            )
        )
        return d.qpos[self.arm_q_adr].copy(), pos_err, rot_err
