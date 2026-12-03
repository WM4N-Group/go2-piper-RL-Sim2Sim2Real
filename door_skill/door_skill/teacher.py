"""9-stage physical door-opening IK Teacher controller for Go2 + Standard PiPER."""
from __future__ import annotations

from dataclasses import dataclass
import math
import numpy as np
from scipy.spatial.transform import Rotation

from . import contract as C
from .ik import Piper6DIK


def wrap_to_pi(angle: float) -> float:
    return (float(angle) + math.pi) % (2.0 * math.pi) - math.pi


def yaw_from_quat_wxyz(q: np.ndarray) -> float:
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def world_xy_to_body(dx_w: float, dy_w: float, yaw: float) -> tuple[float, float]:
    c, s = math.cos(yaw), math.sin(yaw)
    return c * dx_w + s * dy_w, -s * dx_w + c * dy_w


def _smoothstep(u: float) -> float:
    u = float(np.clip(u, 0.0, 1.0))
    return u * u * (3.0 - 2.0 * u)


@dataclass
class DoorTeacherConfig:
    """Tuning parameters for the frame-invariant 9-stage physical lever-door IK teacher."""

    stand_dist_m: float = 0.50
    pregrasp_backoff_m: float = 0.105
    insert_duration_s: float = 1.4
    grasp_close_s: float = 0.65
    press_duration_s: float = 2.3
    press_target_rad: float = -0.52       # extra press margin for high-stiffness handle springs
    push_lead_rad: float = 0.11
    push_lead_max_rad: float = 0.22       # adaptive extra lead for heavy / high-damping doors
    push_goal_angle_rad: float = 1.20     # ~69 deg wide open
    release_backoff_m: float = 0.085
    traverse_speed_mps: float = 0.26
    traverse_clear_margin_m: float = 0.20
    max_arm_speed_rad_s: float = 0.70
    control_dt: float = C.CONTROL_DT


class DoorIKTeacher:
    """Frame-invariant privileged-geometry 9-stage IK teacher producing (base_cmd_5d, arm_q_6, gripper_m, info)."""

    def __init__(self, ik_solver: Piper6DIK, cfg: DoorTeacherConfig | None = None):
        self.ik = ik_solver
        self.cfg = cfg if cfg is not None else DoorTeacherConfig()
        self.reset()

    def reset(self, arm_q_init: np.ndarray | None = None) -> None:
        self.phase_idx = 0
        self.t = 0.0
        self.phase_start_t = 0.0
        self.hold_steps = 0
        self.phase_times: dict[str, float] = {"approach": 0.0}
        self.commanded_arm = (
            C.HOME_ARM.astype(np.float64).copy()
            if arm_q_init is None
            else np.asarray(arm_q_init, dtype=np.float64).copy()
        )
        self.press_start_theta = 0.0
        self.press_pivot_w: np.ndarray | None = None
        self.traverse_stop_timer = 0.0
        self._push_lead_boost = 0.0
        self._prev_door_angle = 0.0

    @property
    def phase_name(self) -> str:
        return C.DOOR_PHASES[self.phase_idx]

    def _stand_dist_for_height(self, handle_z: float) -> float:
        """Height-adaptive standing offset so Standard PiPER stays in comfortable reach across 0.70..0.96 m."""
        return float(
            np.clip(
                self.cfg.stand_dist_m
                - 0.35 * max(0.0, handle_z - 0.85)
                - 0.18 * max(0.0, 0.76 - handle_z),
                0.43,
                0.52,
            )
        )

    def _advance(self, target: C.DoorTarget) -> None:
        if self.phase_idx < len(C.DOOR_PHASES) - 1:
            self.phase_idx += 1
            self.phase_start_t = self.t
            self.hold_steps = 0
            self.phase_times[self.phase_name] = round(self.t, 3)
            if self.phase_name == "press":
                total_yaw = float(target.door_frame_yaw_rad) + float(target.door_angle_rad)
                Rz = Rotation.from_euler("z", total_yaw).as_matrix()
                lever_arm = float(target.handle_grasp_offset_m)
                self.press_pivot_w = target.handle_grasp_pos_w - Rz @ Rotation.from_euler(
                    "x", target.handle_angle_rad
                ).apply([0.0, lever_arm, 0.0])
                self.press_start_theta = float(target.handle_angle_rad)
            elif self.phase_name == "push":
                self._push_lead_boost = 0.0
                self._prev_door_angle = float(target.door_angle_rad)

    def step(
        self,
        state: C.DoorRobotState,
        target: C.DoorTarget,
        qpos_full: np.ndarray,
        residual_action_10d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float, dict]:
        """Compute one 50 Hz frame-invariant teacher step (optionally adding 10D residual PPO correction)."""
        a = np.zeros(10, dtype=np.float64)
        if residual_action_10d is not None:
            a = np.clip(np.asarray(residual_action_10d, dtype=np.float64).reshape(10), -1.0, 1.0)

        tau = self.t - self.phase_start_t
        yaw = yaw_from_quat_wxyz(state.base_quat_wxyz)
        pos = np.asarray(target.handle_grasp_pos_w, dtype=np.float64)
        hinge = np.asarray(target.hinge_pos_w, dtype=np.float64)
        frame_yaw = float(target.door_frame_yaw_rad)
        angle = float(target.door_angle_rad)
        theta = float(target.handle_angle_rad)
        lever_arm = float(target.handle_grasp_offset_m)
        door_width = float(target.door_width_m)

        # Closed doorway frame basis (u_fwd points through doorway; u_left points toward hinge side)
        u_fwd = np.array([math.cos(frame_yaw), math.sin(frame_yaw)], dtype=np.float64)
        u_left = np.array([-math.sin(frame_yaw), math.cos(frame_yaw)], dtype=np.float64)
        if target.door_center_xy_w is not None:
            door_center_xy = np.asarray(target.door_center_xy_w, dtype=np.float64)
        else:
            door_center_xy = hinge[:2] - u_left * (0.5 * door_width)

        # Live rotating door leaf frame in world coordinates
        Rz = Rotation.from_euler("z", frame_yaw + angle).as_matrix()
        normal = Rz[:, 0]
        cur_rot = Rz @ Rotation.from_euler("x", theta).as_matrix() @ C.GRIP_R
        stand_dist = self._stand_dist_for_height(float(pos[2]))

        cmd_5d = np.zeros(5, dtype=np.float64)
        goal_pos: np.ndarray | None = None
        goal_rot: np.ndarray | None = None
        desired_arm = C.HOME_ARM.astype(np.float64).copy()
        opening = C.GRIPPER_OPEN_M

        phase = self.phase_name

        if phase == "approach":
            stand_xy = pos[:2] - u_fwd * stand_dist
            dx_w = float(stand_xy[0] - state.base_pos_w[0])
            dy_w = float(stand_xy[1] - state.base_pos_w[1])
            dist_xy = math.hypot(dx_w, dy_w)
            eyaw = wrap_to_pi(frame_yaw - yaw)
            ex_b, ey_b = world_xy_to_body(dx_w, dy_w, yaw)
            if dist_xy > 0.35:
                heading = math.atan2(dy_w, dx_w)
                alpha = wrap_to_pi(heading - yaw)
                if abs(alpha) > 0.55:
                    cmd_5d[2] = float(np.clip(1.1 * alpha, -0.38, 0.38))
                else:
                    cmd_5d[0] = float(np.clip(0.9 * ex_b, -0.10, 0.28))
                    cmd_5d[1] = float(np.clip(0.8 * ey_b, -0.14, 0.14))
                    cmd_5d[2] = float(np.clip(1.0 * alpha, -0.32, 0.32))
            else:
                cmd_5d[0] = float(np.clip(0.95 * ex_b, -0.12, 0.22))
                cmd_5d[1] = float(np.clip(0.95 * ey_b, -0.14, 0.14))
                cmd_5d[2] = float(np.clip(1.15 * eyaw, -0.28, 0.28))

            # Check error in door frame coordinates
            err_fwd = float(np.dot(stand_xy - state.base_pos_w[:2], u_fwd))
            err_lat = float(np.dot(stand_xy - state.base_pos_w[:2], u_left))
            if abs(err_fwd) < 0.04 and abs(err_lat) < 0.045 and abs(eyaw) < 0.06:
                self.hold_steps += 1
                if self.hold_steps >= 10:
                    self._advance(target)
            else:
                self.hold_steps = 0

        elif phase == "pregrasp":
            stand_xy = pos[:2] - u_fwd * stand_dist
            dx_w = float(stand_xy[0] - state.base_pos_w[0])
            dy_w = float(stand_xy[1] - state.base_pos_w[1])
            eyaw = wrap_to_pi(frame_yaw - yaw)
            ex_b, ey_b = world_xy_to_body(dx_w, dy_w, yaw)
            if math.hypot(dx_w, dy_w) > 0.055 or abs(eyaw) > 0.08:
                cmd_5d[0] = float(np.clip(0.6 * ex_b, -0.06, 0.08))
                cmd_5d[1] = float(np.clip(0.6 * ey_b, -0.06, 0.06))
                cmd_5d[2] = float(np.clip(0.9 * eyaw, -0.18, 0.18))
            goal_pos = pos - normal * self.cfg.pregrasp_backoff_m
            goal_rot = cur_rot

        elif phase == "insert":
            u = _smoothstep(tau / self.cfg.insert_duration_s)
            goal_pos = pos - normal * self.cfg.pregrasp_backoff_m * (1.0 - u)
            goal_rot = cur_rot

        elif phase == "grasp":
            goal_pos = pos.copy()
            goal_rot = cur_rot
            u = _smoothstep(tau / self.cfg.grasp_close_s)
            closed_target = float(np.clip(C.GRIPPER_CLOSED_M + 0.002 * a[9], 0.0, 0.005))
            opening = (1.0 - u) * C.GRIPPER_OPEN_M + u * closed_target

        elif phase == "press":
            u = _smoothstep(tau / self.cfg.press_duration_s)
            desired_theta = self.press_start_theta + (self.cfg.press_target_rad - self.press_start_theta) * u
            pivot = self.press_pivot_w
            if pivot is None:
                pivot = pos - Rz @ Rotation.from_euler("x", theta).apply([0.0, lever_arm, 0.0])
            goal_pos = pivot + Rz @ Rotation.from_euler("x", desired_theta).apply([0.0, lever_arm, 0.0])
            goal_rot = Rz @ Rotation.from_euler("x", desired_theta).as_matrix() @ C.GRIP_R
            opening = float(np.clip(C.GRIPPER_CLOSED_M + 0.002 * a[9], 0.0, 0.005))

        elif phase == "push":
            # Adaptive push lead: automatically ramps up on heavier / higher-damping doors!
            door_rate = (angle - self._prev_door_angle) / max(self.cfg.control_dt, 1e-6)
            self._prev_door_angle = angle
            if door_rate < 0.22:
                self._push_lead_boost = min(self.cfg.push_lead_max_rad - self.cfg.push_lead_rad, self._push_lead_boost + 0.002)
            else:
                self._push_lead_boost = max(0.0, self._push_lead_boost - 0.001)

            pivot = pos - Rz @ Rotation.from_euler("x", theta).apply([0.0, lever_arm, 0.0])
            lead_angle = angle + self.cfg.push_lead_rad + self._push_lead_boost
            desired_Rz = Rotation.from_euler("z", frame_yaw + lead_angle).as_matrix()
            pivot_local = Rz.T @ (pivot - hinge)
            hold_theta = max(self.cfg.press_target_rad, min(-0.35, theta - 0.03))
            goal_pos = hinge + desired_Rz @ (
                pivot_local + Rotation.from_euler("x", hold_theta).apply([0.0, lever_arm, 0.0])
            )
            goal_rot = desired_Rz @ Rotation.from_euler("x", hold_theta).as_matrix() @ C.GRIP_R
            opening = float(np.clip(C.GRIPPER_CLOSED_M + 0.002 * a[9], 0.0, 0.005))

            # Door-frame-invariant base tracking behind the moving handle (clamped safely inside doorway width!)
            handle_rel = pos[:2] - door_center_xy
            h_fwd = float(np.dot(handle_rel, u_fwd))
            h_lat = float(np.dot(handle_rel, u_left))
            safe_lat_lo = -(0.5 * door_width - 0.23)
            safe_lat_hi = +(0.5 * door_width - 0.30)
            target_fwd = h_fwd - max(0.42, stand_dist - 0.04)
            target_lat = float(np.clip(h_lat, safe_lat_lo, safe_lat_hi))
            target_base_xy = door_center_xy + u_fwd * target_fwd + u_left * target_lat
            desired_yaw = wrap_to_pi(frame_yaw + float(np.clip(0.28 * angle, -0.10, 0.35)))
            ex_b, ey_b = world_xy_to_body(
                float(target_base_xy[0] - state.base_pos_w[0]),
                float(target_base_xy[1] - state.base_pos_w[1]),
                yaw,
            )
            eyaw = wrap_to_pi(desired_yaw - yaw)
            cmd_5d[0] = float(np.clip(0.95 * ex_b + 0.05, -0.06, 0.24))
            cmd_5d[1] = float(np.clip(0.85 * ey_b, -0.12, 0.12))
            cmd_5d[2] = float(np.clip(1.0 * eyaw, -0.28, 0.28))

        elif phase == "release":
            goal_pos = pos - normal * self.cfg.release_backoff_m
            goal_rot = cur_rot
            opening = C.GRIPPER_OPEN_M

        elif phase == "retract":
            desired_arm = C.HOME_ARM.astype(np.float64).copy()
            opening = C.GRIPPER_OPEN_M
            eyaw = wrap_to_pi(frame_yaw - yaw)
            cmd_5d[2] = float(np.clip(0.9 * eyaw, -0.22, 0.22))

        elif phase == "traverse":
            desired_arm = C.HOME_ARM.astype(np.float64).copy()
            opening = C.GRIPPER_OPEN_M
            if target.rear_robot_along_door_m is not None:
                rear_along = float(target.rear_robot_along_door_m)
            else:
                rear_along = float(target.rear_robot_x_w - hinge[0])
            if rear_along > self.cfg.traverse_clear_margin_m:
                self.traverse_stop_timer += self.cfg.control_dt
                if self.traverse_stop_timer >= 0.8 and float(np.linalg.norm(state.lin_vel_b[:2])) < 0.08:
                    self._advance(target)
            else:
                # Follow doorway centerline at arbitrary door_frame_yaw_rad and door_center_xy!
                rel_xy = state.base_pos_w[:2] - door_center_xy
                lat_err = -float(np.dot(rel_xy, u_left))
                # Shift target slightly away from hinged door leaf (-u_left) if narrow door
                lat_bias = -0.04 if door_width < 0.85 else 0.0
                vel_w = u_fwd * self.cfg.traverse_speed_mps + u_left * float(np.clip(0.65 * (lat_err + lat_bias), -0.12, 0.12))
                vx_b, vy_b = world_xy_to_body(float(vel_w[0]), float(vel_w[1]), yaw)
                eyaw = wrap_to_pi(frame_yaw - yaw)
                cmd_5d[0] = float(np.clip(vx_b, -0.10, self.cfg.traverse_speed_mps))
                cmd_5d[1] = float(np.clip(vy_b, -0.12, 0.12))
                cmd_5d[2] = float(np.clip(1.0 * eyaw, -0.25, 0.25))

        elif phase == "success":
            desired_arm = C.HOME_ARM.astype(np.float64).copy()
            opening = C.GRIPPER_OPEN_M

        # Apply optional residual PPO actions on active stages
        if phase in ("approach", "pregrasp", "insert", "grasp", "press", "push", "traverse"):
            cmd_5d[:3] += a[:3] * np.array([0.03, 0.03, 0.08])
            cmd_5d[:3] = np.clip(cmd_5d[:3], [-0.10, -0.12, -0.30], [0.28, 0.12, 0.30])

        ik_pos_err = 0.0
        ik_rot_err = 0.0
        if goal_pos is not None and goal_rot is not None:
            goal_pos = goal_pos + a[3:6] * 0.012
            goal_rot = Rotation.from_rotvec(a[6:9] * 0.07).as_matrix() @ goal_rot
            desired_arm, ik_pos_err, ik_rot_err = self.ik.solve(
                qpos_full, goal_pos, goal_rot, seed_q=self.commanded_arm, iterations=65
            )

        max_dq = self.cfg.max_arm_speed_rad_s * self.cfg.control_dt
        target_arm = self.commanded_arm + np.clip(desired_arm - self.commanded_arm, -max_dq, max_dq)
        self.commanded_arm = target_arm.copy()

        # Actual TCP tracking errors for stage gating
        tcp_err = float(np.linalg.norm(state.tcp_pos_w - goal_pos)) if goal_pos is not None else 0.0
        ori_err = (
            float(np.linalg.norm(Rotation.from_matrix(goal_rot @ state.tcp_rot_w.T).as_rotvec()))
            if goal_rot is not None
            else 0.0
        )

        # Stage transitions
        if phase == "pregrasp":
            if tcp_err < 0.015 and ori_err < 0.14:
                self.hold_steps += 1
                if self.hold_steps >= 10:
                    self._advance(target)
            else:
                self.hold_steps = 0
        elif phase == "insert":
            if tau >= self.cfg.insert_duration_s and tcp_err < 0.014 and ori_err < 0.14:
                self.hold_steps += 1
                if self.hold_steps >= 8:
                    self._advance(target)
            else:
                self.hold_steps = 0
        elif phase == "grasp":
            if target.grasp_valid:
                self._advance(target)
        elif phase == "press":
            if target.latch_unlocked:
                self._advance(target)
        elif phase == "push":
            if angle >= self.cfg.push_goal_angle_rad:
                self._advance(target)
        elif phase == "release":
            if tau >= 0.7 and not target.bilateral_contact:
                self._advance(target)
        elif phase == "retract":
            if float(np.max(np.abs(state.arm_pos - C.HOME_ARM))) < 0.14:
                self._advance(target)

        self.t += self.cfg.control_dt
        info = {
            "phase": self.phase_name,
            "phase_idx": self.phase_idx,
            "phase_times": dict(self.phase_times),
            "tcp_err_m": tcp_err,
            "ori_err_rad": ori_err,
            "ik_pos_err_m": ik_pos_err,
            "ik_rot_err_rad": ik_rot_err,
            "door_angle_deg": math.degrees(angle),
            "handle_angle_deg": math.degrees(theta),
            "bilateral_contact": target.bilateral_contact,
            "grasp_valid": target.grasp_valid,
            "latch_unlocked": target.latch_unlocked,
            "success": self.phase_name == "success",
            "cmd_5d": cmd_5d.tolist(),
        }
        return cmd_5d.astype(np.float32), target_arm.astype(np.float32), float(opening), info
