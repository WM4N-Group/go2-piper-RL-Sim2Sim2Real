"""Two-stage position-goal controller for Go2 + PiPER navigation."""
from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np


def wrap_to_pi(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


@dataclass
class NavGoalConfig:
    """Tuning parameters for the two-stage position controller."""

    near_radius: float = 0.35  # Switch from turn-and-walk to omnidirectional fine positioning (m)
    turn_in_place_angle: float = 0.45  # Turn in place first if heading error > 26 deg when far (rad)
    pos_tol: float = 0.08  # Arrival position tolerance (m)
    yaw_tol: float = 0.08  # Arrival yaw tolerance (~4.6 deg) when target yaw is specified (rad)
    hysteresis_factor: float = 1.8  # Prevent boundary chatter after arrival
    kp_vx_far: float = 0.9
    kp_vy_far: float = 0.5
    kp_wz_far: float = 1.3
    kp_vx_near: float = 1.1
    kp_vy_near: float = 1.0
    kp_wz_near: float = 1.3
    max_vx_far: float = 0.45
    max_vy_far: float = 0.15
    max_vx_near: float = 0.25
    max_vy_near: float = 0.20
    max_wz: float = 0.48


class PositionGoalController:
    """Converts a target pose (x, y, yaw=None) into smooth body-frame velocity commands (vx, vy, wz)."""

    def __init__(self, cfg: NavGoalConfig | None = None):
        self.cfg = cfg or NavGoalConfig()
        self.reset()

    def reset(self) -> None:
        self.goal_xy: np.ndarray | None = None
        self.goal_yaw: float | None = None
        self.reached: bool = False

    def set_goal(
        self,
        x: float,
        y: float,
        yaw: float | None = None,
        frame: str = "world",
        cur_pos: np.ndarray | None = None,
        cur_yaw: float | None = None,
    ) -> tuple[np.ndarray, float | None]:
        """Set a navigation goal in 'world' or 'robot' frame."""
        if frame == "world":
            self.goal_xy = np.array([float(x), float(y)], dtype=np.float64)
            self.goal_yaw = None if yaw is None else wrap_to_pi(float(yaw))
        elif frame == "robot":
            if cur_pos is None or cur_yaw is None:
                raise ValueError("frame='robot' requires cur_pos and cur_yaw (or call set_goal after first step)")
            c, s = math.cos(float(cur_yaw)), math.sin(float(cur_yaw))
            gx = float(cur_pos[0]) + c * float(x) - s * float(y)
            gy = float(cur_pos[1]) + s * float(x) + c * float(y)
            self.goal_xy = np.array([gx, gy], dtype=np.float64)
            self.goal_yaw = None if yaw is None else wrap_to_pi(float(cur_yaw) + float(yaw))
        else:
            raise ValueError(f"Unsupported frame={frame!r}; expected 'world' or 'robot'")
        self.reached = False
        return self.goal_xy.copy(), self.goal_yaw

    def compute(self, cur_pos_w: np.ndarray, cur_yaw: float) -> tuple[np.ndarray, dict]:
        """Compute body-frame [vx, vy, wz] and tracking diagnostics."""
        if self.goal_xy is None:
            return np.zeros(3, dtype=np.float32), dict(reached=True, pos_err=0.0, yaw_err=0.0, stage="idle")

        dx_w = float(self.goal_xy[0] - cur_pos_w[0])
        dy_w = float(self.goal_xy[1] - cur_pos_w[1])
        dist = math.hypot(dx_w, dy_w)

        c, s = math.cos(float(cur_yaw)), math.sin(float(cur_yaw))
        dx_b = c * dx_w + s * dy_w
        dy_b = -s * dx_w + c * dy_w

        yaw_err = 0.0 if self.goal_yaw is None else wrap_to_pi(self.goal_yaw - float(cur_yaw))

        # Arrival latch with hysteresis
        if self.reached:
            if dist > self.cfg.pos_tol * self.cfg.hysteresis_factor or (
                self.goal_yaw is not None and abs(yaw_err) > self.cfg.yaw_tol * self.cfg.hysteresis_factor
            ):
                self.reached = False
            else:
                return np.zeros(3, dtype=np.float32), dict(
                    reached=True, pos_err=dist, yaw_err=yaw_err, stage="reached"
                )

        if dist <= self.cfg.pos_tol and (self.goal_yaw is None or abs(yaw_err) <= self.cfg.yaw_tol):
            self.reached = True
            return np.zeros(3, dtype=np.float32), dict(
                reached=True, pos_err=dist, yaw_err=yaw_err, stage="reached"
            )

        if dist > self.cfg.near_radius:
            # Stage 1 (far): face target first so forward camera sees the path, then cruise smoothly.
            heading_to_goal = math.atan2(dy_w, dx_w)
            alpha = wrap_to_pi(heading_to_goal - float(cur_yaw))
            if abs(alpha) > self.cfg.turn_in_place_angle:
                vx = 0.0
                vy = 0.0
                wz = float(np.clip(self.cfg.kp_wz_far * alpha, -self.cfg.max_wz, self.cfg.max_wz))
                stage = "turn_to_goal"
            else:
                vx = float(np.clip(self.cfg.kp_vx_far * dist * max(0.0, math.cos(alpha)), 0.0, self.cfg.max_vx_far))
                vy = float(np.clip(self.cfg.kp_vy_far * dy_b, -self.cfg.max_vy_far, self.cfg.max_vy_far))
                wz = float(np.clip(self.cfg.kp_wz_far * alpha, -self.cfg.max_wz, self.cfg.max_wz))
                stage = "approach"
        else:
            # Stage 2 (near): smooth omnidirectional fine positioning + optional final yaw alignment.
            vx = float(np.clip(self.cfg.kp_vx_near * dx_b, -self.cfg.max_vx_near, self.cfg.max_vx_near))
            vy = float(np.clip(self.cfg.kp_vy_near * dy_b, -self.cfg.max_vy_near, self.cfg.max_vy_near))
            wz = (
                0.0
                if self.goal_yaw is None
                else float(np.clip(self.cfg.kp_wz_near * yaw_err, -self.cfg.max_wz, self.cfg.max_wz))
            )
            stage = "fine_align"

        return np.array([vx, vy, wz], dtype=np.float32), dict(
            reached=False, pos_err=dist, yaw_err=yaw_err, stage=stage
        )
