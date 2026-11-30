"""High-level NavSkill wrapping the Go2 + Standard PiPER locomotion policy."""
from __future__ import annotations

from pathlib import Path
import numpy as np

from . import contract as C
from .backend import LocomotionBackend
from .controller import NavGoalConfig, PositionGoalController


class NavSkill:
    """Navigation skill with velocity & position interfaces and fixed climb-compatible arm stow pose.

    Always outputs arm joint targets locked to ``HOME_ARM = (0, 1.0, -1.2, 0, 0.2, 0)`` so the
    robot can transition seamlessly into the stair-climbing (``climb``) skill.
    """

    def __init__(
        self,
        policy_dir: Path | str = C.DEFAULT_POLICY_DIR,
        backend: str = "auto",
        device: str = "cpu",
        goal_cfg: NavGoalConfig | None = None,
    ):
        self.backend = LocomotionBackend(policy_dir=policy_dir, backend=backend, device=device)
        self.pos_controller = PositionGoalController(cfg=goal_cfg)
        self.mode: str = "velocity"
        self._vel_cmd = np.zeros(5, dtype=np.float32)
        self._pending_robot_goal: tuple[float, float, float | None] | None = None
        self._last_pose: tuple[np.ndarray, float] | None = None

    def reset(self) -> None:
        self.backend.reset()
        self.pos_controller.reset()
        self.mode = "velocity"
        self._vel_cmd = np.zeros(5, dtype=np.float32)
        self._pending_robot_goal = None
        self._last_pose = None

    def set_velocity(
        self,
        vx: float,
        vy: float = 0.0,
        wz: float = 0.0,
        pitch: float = 0.0,
        dh: float = 0.0,
    ) -> None:
        """Velocity command interface (body frame). Defaults pitch=0, dh=0 for upright navigation."""
        self.mode = "velocity"
        self._pending_robot_goal = None
        self.pos_controller.reset()
        raw = np.array([vx, vy, wz, pitch, dh], dtype=np.float32)
        self._vel_cmd = np.clip(raw, C.COMMAND_LOW, C.COMMAND_HIGH)

    def set_goal(
        self,
        x: float,
        y: float,
        yaw: float | None = None,
        frame: str = "world",
        cur_pos: np.ndarray | None = None,
        cur_yaw: float | None = None,
    ) -> None:
        """Position command interface.

        Args:
            x, y: Target coordinates in meters.
            yaw: Optional target heading in radians. If None, stops once (x, y) is reached.
            frame: ``"world"`` for absolute world coordinates or ``"robot"`` for robot-relative offset.
            cur_pos, cur_yaw: Optional current world pose when ``frame="robot"``. If omitted,
                the robot-frame offset is resolved automatically on the next ``step()`` call.
        """
        self.mode = "position"
        if frame == "robot":
            if cur_pos is None or cur_yaw is None:
                if self._last_pose is not None:
                    cur_pos, cur_yaw = self._last_pose
                else:
                    self._pending_robot_goal = (float(x), float(y), yaw)
                    self.pos_controller.reset()
                    return
            self._pending_robot_goal = None
            self.pos_controller.set_goal(x, y, yaw=yaw, frame="robot", cur_pos=cur_pos, cur_yaw=cur_yaw)
        elif frame == "world":
            self._pending_robot_goal = None
            self.pos_controller.set_goal(x, y, yaw=yaw, frame="world")
        else:
            raise ValueError(f"Unsupported frame={frame!r}; expected 'world' or 'robot'")

    def step(self, state: C.NavState, dt: float = C.CONTROL_DT) -> tuple[np.ndarray, np.ndarray, dict]:
        """Advance one 50 Hz control step.

        Returns:
            leg_target: (12,) leg joint position targets in ``contract.LEGS`` order.
            arm_target: (6,) PiPER arm targets fixed to ``contract.HOME_ARM``.
            info: Diagnostics dict with ``mode``, ``cmd_5d``, ``reached``, ``pos_err``, ``yaw_err``, ``stage``.
        """
        self._last_pose = (np.asarray(state.base_pos_w, dtype=np.float64).copy(), float(state.base_yaw))

        if self.mode == "position":
            if self._pending_robot_goal is not None:
                rx, ry, ryaw = self._pending_robot_goal
                self.pos_controller.set_goal(
                    rx, ry, yaw=ryaw, frame="robot", cur_pos=state.base_pos_w, cur_yaw=state.base_yaw
                )
                self._pending_robot_goal = None
            vel_3d, ctrl_info = self.pos_controller.compute(state.base_pos_w, state.base_yaw)
            cmd_5d = np.array([vel_3d[0], vel_3d[1], vel_3d[2], 0.0, 0.0], dtype=np.float32)
        else:
            cmd_5d = self._vel_cmd
            ctrl_info = dict(reached=False, pos_err=0.0, yaw_err=0.0, stage="velocity")

        leg_target, applied_cmd = self.backend.infer(state, cmd_5d, dt=dt)
        arm_target = C.HOME_ARM.copy()
        info = dict(
            mode=self.mode,
            cmd_5d=applied_cmd,
            target_cmd_5d=cmd_5d.copy(),
            goal_xy=None if self.pos_controller.goal_xy is None else self.pos_controller.goal_xy.copy(),
            goal_yaw=self.pos_controller.goal_yaw,
            **ctrl_info,
        )
        return leg_target, arm_target, info
