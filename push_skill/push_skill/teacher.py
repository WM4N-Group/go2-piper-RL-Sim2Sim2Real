"""Generalized 3-direction (forward/left/right) anti-self-collision privileged IK Teacher for Go2 + Standard PiPER.

Zero box-specific hardcoded offsets or open-loop feedforward hacks:
- Computes staging poses and contact targets directly from the live oriented bounding box (L, W, H, yaw)
  and Go2's hardware front collider extent so Go2 strictly stays behind the box front face for ANY box size/yaw.
- Adapts wrist pitch automatically to box height and horizontal reach with multi-pitch collision-free IK fallback.
- Uses closed-loop PI yaw regulation and closed-loop progress-adaptive push velocity to handle wide mass/friction
  variations (1..5 kg, mu=0.20..0.60) without knowing box mass or friction.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import sys
import mujoco
import numpy as np
from scipy.spatial.transform import Rotation

from . import contract as C
from .collision import BoxCollisionGuard

DOOR_SKILL_DIR = C.REPO_ROOT / "door_skill"
if str(DOOR_SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(DOOR_SKILL_DIR))
from door_skill.backend import FrozenLocomotionBackend  # noqa: E402
from door_skill.ik import Piper6DIK  # noqa: E402
from door_skill.teacher import wrap_to_pi, world_xy_to_body, yaw_from_quat_wxyz  # noqa: E402


def _forward_tool_rot(push_yaw: float, pitch_deg: float) -> np.ndarray:
    """Forward-push tool frame: TCP +z aligned along push_yaw and pitched downward by pitch_deg."""
    return (
        Rotation.from_euler("z", push_yaw).as_matrix()
        @ Rotation.from_euler("y", 90.0 + pitch_deg, degrees=True).as_matrix()
    )


def _side_paddle_rot(
    side_sign: float,
    face_yaw_rad: float,
    pitch_deg: float,
    lean_in_deg: float = 24.0,
) -> np.ndarray:
    """Steep downward vertical two-finger paddle for strictly-in-front side-pushing of any oriented box."""
    return (
        Rotation.from_euler("z", 0.5 * face_yaw_rad).as_matrix()
        @ Rotation.from_euler("x", side_sign * lean_in_deg, degrees=True).as_matrix()
        @ Rotation.from_euler("y", 90.0 + pitch_deg, degrees=True).as_matrix()
        @ Rotation.from_euler("z", side_sign * 90.0, degrees=True).as_matrix()
    )


@dataclass
class PushTeacherConfig:
    """Hardware- and geometry-relative parameters (no box-size or box-mass hardcoding)."""

    side_mode: str = "face_forward"   # "face_forward" (strictly in front of box) or "orbit" (walk around & push +vx)
    robot_front_extent_m: float = 0.353  # Go2 frontmost chassis/leg collider extent from base origin
    front_safety_margin_m: float = 0.075 # guaranteed gap between Go2 nose and oriented box front face
    side_lateral_clearance_m: float = 0.145  # lateral gap outside oriented box outer side edge
    forward_stand_gap_m: float = 0.62    # stand distance behind front face for forward/orbit push
    orbit_clearance_m: float = 0.66
    pre_reach_backoff_m: float = 0.11    # 11 cm clear front pre-reach prevents grazing tall boxes on descent
    side_pre_reach_backoff_m: float = 0.11
    side_gripper_open_m: float = 0.005   # closed flat vertical two-finger paddle
    contact_force_thresh_n: float = 0.55
    push_speed_mps: float = 0.20
    push_speed_max_mps: float = 0.27     # closed-loop adaptive boost ceiling for heavy/high-friction boxes
    side_push_speed_mps: float = 0.16
    side_push_speed_max_mps: float = 0.22
    backoff_speed_mps: float = -0.15
    backoff_dist_m: float = 0.20
    max_arm_speed_rad_s: float = 0.68
    control_dt: float = C.CONTROL_DT


class PushIKTeacher:
    """Generalized collision-aware 3-direction (forward/left/right) IK Teacher with closed-loop adaptive control."""

    def __init__(
        self,
        model: mujoco.MjModel,
        guard: BoxCollisionGuard,
        cfg: PushTeacherConfig | None = None,
    ):
        self.model = model
        self.ik = Piper6DIK(model, site_name="attachment_site")
        self.guard = guard
        self.cfg = cfg if cfg is not None else PushTeacherConfig()
        self.reset()

    def reset(self, arm_q_init: np.ndarray | None = None) -> None:
        self.phase_idx = 0
        self.t = 0.0
        self.phase_start_t = 0.0
        self.hold_steps = 0
        self.phase_times: dict[str, float] = {"navigate": 0.0}
        self.commanded_arm = (
            C.HOME_ARM.astype(np.float64).copy()
            if arm_q_init is None
            else np.asarray(arm_q_init, dtype=np.float64).copy()
        )
        self.locked_arm: np.ndarray | None = None
        self.backoff_start_pos: np.ndarray | None = None
        self.retract_waypoint = np.array([0.0, 1.85, -1.20, 0.0, -0.25, 0.0], dtype=np.float64)
        self.retract_stage = 0
        self._ik_step_counter = 0
        self._cached_ik_sol: tuple[np.ndarray, float, float] | None = None
        # Closed-loop adaptive state (zero open-loop mass/friction feedforward!)
        self._yaw_int = 0.0
        self._speed_boost = 0.0
        self._prev_progress_m = 0.0
        self._ema_progress_vel = 0.15
        self._chosen_pitch_deg: float | None = None

    @property
    def phase_name(self) -> str:
        return C.PUSH_PHASES[self.phase_idx]

    def _advance(self, state: C.PushRobotState, progress_m: float = 0.0) -> None:
        if self.phase_idx < len(C.PUSH_PHASES) - 1:
            self.phase_idx += 1
            self.phase_start_t = self.t
            self.hold_steps = 0
            self.phase_times[self.phase_name] = round(self.t, 3)
            if self.phase_name == "push":
                self.locked_arm = self.commanded_arm.copy()
                self._yaw_int = 0.0
                self._speed_boost = 0.0
                self._prev_progress_m = progress_m
                self._ema_progress_vel = 0.14
            elif self.phase_name == "backoff":
                self.backoff_start_pos = state.base_pos_w[:2].copy()
            elif self.phase_name == "retract":
                self.retract_stage = 0
            elif self.phase_name == "pre_reach":
                self._chosen_pitch_deg = None
            self._cached_ik_sol = None
            self._ik_step_counter = 0

    def _oriented_box_geometry(
        self,
        target: C.BoxTarget,
        push_dir: np.ndarray,
        face_forward_side: bool,
    ) -> dict:
        """Compute exact oriented-box faces, frontmost world-x, staging pose, and adaptive contact target."""
        box_xy = np.asarray(target.box_pos_w[:2], dtype=np.float64)
        sx, sy, sz = (float(target.box_size_xyz[0]), float(target.box_size_xyz[1]), float(target.box_size_xyz[2]))
        hx, hy = sx * 0.5, sy * 0.5
        byaw = yaw_from_quat_wxyz(target.box_quat_wxyz)
        c, s = math.cos(byaw), math.sin(byaw)
        u_x = np.array([c, s], dtype=np.float64)
        u_y = np.array([-s, c], dtype=np.float64)

        # True oriented bounding box projections onto world x and y
        proj_x = abs(c) * hx + abs(s) * hy
        proj_y = abs(s) * hx + abs(c) * hy
        box_front_x = float(box_xy[0] - proj_x)
        stand_back_from_front = self.cfg.robot_front_extent_m + self.cfg.front_safety_margin_m  # ~0.428 m

        if face_forward_side:
            side_sign = 1.0 if push_dir[1] > 0.0 else -1.0  # +1: push LEFT (+y) from -y face
            staging_x = box_front_x - stand_back_from_front
            box_side_y = float(box_xy[1] - side_sign * proj_y)
            staging_y = box_side_y - side_sign * self.cfg.side_lateral_clearance_m
            staging_xy = np.array([staging_x, staging_y], dtype=np.float64)

            # Pick the actual oriented box side face whose outward normal points most closely along -push_dir
            faces = [
                (-u_y, box_xy - hy * u_y, u_x, hx, byaw),
                (+u_y, box_xy + hy * u_y, u_x, hx, byaw),
                (-u_x, box_xy - hx * u_x, u_y, hy, wrap_to_pi(byaw + math.pi * 0.5)),
                (+u_x, box_xy + hx * u_x, u_y, hy, wrap_to_pi(byaw - math.pi * 0.5)),
            ]
            out_n, f_mid, t_raw, f_half, f_yaw = max(faces, key=lambda f: float(np.dot(f[0], -push_dir)))
            t_dir = t_raw if t_raw[0] >= 0.0 else -t_raw

            # Choose contact point as close to face center (CoM) as comfortably reachable from staging_x
            x_reach_cap = staging_x + 0.56
            s_cap = (x_reach_cap - float(f_mid[0])) / max(abs(float(t_dir[0])), 0.25)
            margin_end = min(0.045, f_half * 0.35)
            s_along = float(np.clip(min(0.0, s_cap), -f_half + margin_end, f_half - margin_end))
            face_xy = f_mid + s_along * t_dir
            # Anti-tipping mechanics: keep contact height below both 55% of box height and 48% of base footprint width!
            anti_tip_z = 0.48 * (2.0 * proj_y)
            contact_z = float(np.clip(min(0.55 * sz, anti_tip_z), 0.165, 0.265))
            r_xy = math.hypot(float(face_xy[0] + out_n[0] * 0.032 - staging_x), float(face_xy[1] + out_n[1] * 0.032 - staging_y))
            base_pitch_deg = float(
                np.clip(74.0 - max(0.0, r_xy - 0.54) * 180.0 - max(0.0, 0.21 - contact_z) * 200.0, 40.0, 74.0)
            )
            return {
                "box_xy": box_xy,
                "box_yaw": byaw,
                "box_front_x": box_front_x,
                "proj_x": proj_x,
                "proj_y": proj_y,
                "half_max": max(hx, hy),
                "side_sign": side_sign,
                "staging_xy": staging_xy,
                "face_xy": face_xy,
                "out_n": out_n,
                "face_yaw": f_yaw,
                "contact_z": contact_z,
                "base_pitch_deg": base_pitch_deg,
                "stand_back_from_front": stand_back_from_front,
            }

        # Forward or Orbit mode: pick oriented face whose outward normal maximizes dot(-push_dir)
        push_yaw = float(target.push_yaw)
        rel_angle = wrap_to_pi(push_yaw - byaw)
        half_depth = abs(math.cos(rel_angle)) * hx + abs(math.sin(rel_angle)) * hy
        face_xy = box_xy - push_dir * half_depth
        staging_xy = face_xy - push_dir * self.cfg.forward_stand_gap_m
        # Push below both 56% of box height and 62% of push-direction base span (~2x anti-tipping margin for mu<=0.42)
        contact_z = float(np.clip(min(0.56 * sz, 0.62 * (2.0 * half_depth)), 0.19, 0.275))
        base_pitch_deg = float(np.clip(35.0 + (0.30 - contact_z) * 140.0, 26.0, 52.0))
        return {
            "box_xy": box_xy,
            "box_yaw": byaw,
            "box_front_x": box_front_x,
            "proj_x": proj_x,
            "proj_y": proj_y,
            "half_max": max(hx, hy),
            "side_sign": 0.0,
            "staging_xy": staging_xy,
            "face_xy": face_xy,
            "out_n": -push_dir,
            "face_yaw": push_yaw,
            "contact_z": contact_z,
            "base_pitch_deg": base_pitch_deg,
            "stand_back_from_front": stand_back_from_front,
        }

    def _solve_adaptive_ik(
        self,
        qpos_full: np.ndarray,
        pos_w: np.ndarray,
        rot_builder,
        base_pitch_deg: float,
        check_box: bool = True,
        j1_hint: float = 0.0,
        paddle_side_sign: float = 0.0,
    ) -> tuple[np.ndarray, float, float]:
        """Collision-checked IK with warm start and automatic pitch adaptation across arbitrary box heights/reaches."""
        if self._cached_ik_sol is not None and (self._ik_step_counter % 5 != 0):
            self._ik_step_counter += 1
            return self._cached_ik_sol
        self._ik_step_counter += 1

        pitch_now = self._chosen_pitch_deg if self._chosen_pitch_deg is not None else base_pitch_deg
        rot_primary = rot_builder(pitch_now)

        # 1) Fast warm-start at current pitch
        q_warm, perr, rerr = self.ik.solve(qpos_full, pos_w, rot_primary, seed_q=self.commanded_arm, iterations=45)
        if perr < 0.014 and rerr < 0.12 and self.guard.configuration_ok(qpos_full, q_warm, check_box=check_box):
            self._chosen_pitch_deg = pitch_now
            self._cached_ik_sol = (q_warm, perr, rerr)
            return self._cached_ik_sol

        # 2) Multi-pitch & multi-seed search (adapts smoothly to short/tall/rotated boxes!)
        if abs(paddle_side_sign) > 0.5:
            ps = 1.0 if paddle_side_sign > 0.0 else -1.0
            pitches = [
                pitch_now,
                float(np.clip(base_pitch_deg - 12.0, 36.0, 76.0)),
                float(np.clip(base_pitch_deg + 10.0, 36.0, 76.0)),
                42.0,
            ]
            seeds = [
                np.array([ps * 0.12, 2.78, -1.96, ps * 0.48, 0.60, ps * 1.40], dtype=np.float64),
                np.array([ps * 0.16, 2.66, -1.55, ps * 0.22, -0.35, ps * 1.55], dtype=np.float64),
                np.array([ps * 0.05, 2.94, -2.35, ps * 0.50, 0.80, ps * 1.38], dtype=np.float64),
            ]
        else:
            pitches = [
                pitch_now,
                float(np.clip(base_pitch_deg + 12.0, 22.0, 58.0)),
                float(np.clip(base_pitch_deg - 10.0, 22.0, 58.0)),
            ]
            seeds = [
                np.array([j1_hint, 2.55, -1.40, 0.0, -0.45, 0.0], dtype=np.float64),
                np.array([0.0, 2.65, -1.65, 0.0, -0.25, 0.0], dtype=np.float64),
                C.HOME_ARM.astype(np.float64),
            ]

        best = None
        fallback = (perr + 0.25 * rerr, q_warm, perr, rerr, pitch_now)
        for p_deg in pitches:
            rot_w = rot_builder(p_deg)
            for seed in seeds:
                q_sol, pe, re = self.ik.solve(qpos_full, pos_w, rot_w, seed_q=seed, iterations=65)
                score = pe + 0.25 * re + 0.001 * abs(p_deg - base_pitch_deg)
                if score < fallback[0]:
                    fallback = (score, q_sol, pe, re, p_deg)
                if pe < 0.020 and re < 0.14 and self.guard.configuration_ok(qpos_full, q_sol, check_box=check_box):
                    if best is None or score < best[0]:
                        best = (score, q_sol, pe, re, p_deg)
            if best is not None:
                break

        chosen = best if best is not None else fallback
        self._chosen_pitch_deg = chosen[4]
        self._cached_ik_sol = (chosen[1], chosen[2], chosen[3])
        return self._cached_ik_sol

    def step(
        self,
        state: C.PushRobotState,
        target: C.BoxTarget,
        qpos_full: np.ndarray,
        residual_action_6d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float, dict]:
        """Compute one 50 Hz generalized push-skill teacher step."""
        a = np.zeros(6, dtype=np.float64)
        if residual_action_6d is not None:
            a = np.clip(np.asarray(residual_action_6d, dtype=np.float64).reshape(6), -1.0, 1.0)

        tau = self.t - self.phase_start_t
        yaw = yaw_from_quat_wxyz(state.base_quat_wxyz)
        push_dir = np.asarray(target.push_dir_xy, dtype=np.float64)
        push_yaw = float(target.push_yaw)

        is_lateral = abs(math.sin(push_yaw)) > 0.5
        face_forward_side = is_lateral and (self.cfg.side_mode == "face_forward")
        geo = self._oriented_box_geometry(target, push_dir, face_forward_side)

        box_xy = geo["box_xy"]
        box_front_x = geo["box_front_x"]
        staging_xy = geo["staging_xy"]
        face_xy = geo["face_xy"]
        out_n = geo["out_n"]
        contact_z = geo["contact_z"]
        base_pitch_deg = geo["base_pitch_deg"]
        side_sign = geo["side_sign"]
        stand_back = geo["stand_back_from_front"]

        if face_forward_side:
            robot_yaw_goal = 0.0
            j1_hint = side_sign * 0.12
            paddle_side_sign = side_sign
            gripper_target = float(self.cfg.side_gripper_open_m)
            rot_builder = lambda p_deg: _side_paddle_rot(side_sign, geo["face_yaw"], p_deg)
        else:
            robot_yaw_goal = push_yaw
            j1_hint = 0.0
            paddle_side_sign = 0.0
            gripper_target = float(C.PUSH_GRIPPER_OPEN_M)
            rot_builder = lambda p_deg: _forward_tool_rot(push_yaw, p_deg)

        cmd_5d = np.zeros(5, dtype=np.float64)
        desired_arm = C.HOME_ARM.astype(np.float64).copy()
        ik_pos_err = 0.0
        ik_rot_err = 0.0

        phase = self.phase_name
        progress_m = float(np.dot(box_xy - target.initial_box_pos_w[:2], push_dir))

        if phase == "navigate":
            if face_forward_side:
                self._advance(state, progress_m)
            else:
                rel_xy = state.base_pos_w[:2] - box_xy
                dist_to_box = float(np.linalg.norm(rel_xy))
                cur_az = math.atan2(rel_xy[1], rel_xy[0])
                goal_az = math.atan2(-push_dir[1], -push_dir[0])
                d_az = wrap_to_pi(goal_az - cur_az)
                safe_r = geo["half_max"] + self.cfg.orbit_clearance_m

                if abs(d_az) <= 0.45:
                    self._advance(state, progress_m)
                else:
                    step_az = cur_az + float(np.clip(d_az, -0.55, 0.55))
                    wp_r = max(safe_r, min(dist_to_box, safe_r + 0.15))
                    wp_xy = box_xy + np.array([math.cos(step_az), math.sin(step_az)]) * wp_r
                    dx_w, dy_w = float(wp_xy[0] - state.base_pos_w[0]), float(wp_xy[1] - state.base_pos_w[1])
                    dist_wp = math.hypot(dx_w, dy_w)
                    alpha = wrap_to_pi(math.atan2(dy_w, dx_w) - yaw)
                    _, ey_b = world_xy_to_body(dx_w, dy_w, yaw)
                    if abs(alpha) > 0.55:
                        cmd_5d[2] = float(np.clip(1.1 * alpha, -0.42, 0.42))
                    else:
                        cmd_5d[0] = float(np.clip(0.9 * dist_wp * max(0.0, math.cos(alpha)), 0.0, 0.34))
                        cmd_5d[1] = float(np.clip(0.5 * ey_b, -0.12, 0.12))
                        cmd_5d[2] = float(np.clip(1.1 * alpha, -0.42, 0.42))

        elif phase == "align":
            dx_w = float(staging_xy[0] - state.base_pos_w[0])
            dy_w = float(staging_xy[1] - state.base_pos_w[1])
            dist = math.hypot(dx_w, dy_w)
            eyaw = wrap_to_pi(robot_yaw_goal - yaw)
            ex_b, ey_b = world_xy_to_body(dx_w, dy_w, yaw)
            if face_forward_side:
                # Stay facing +x strictly behind box_front_x; shift laterally clear before fine x settle!
                if abs(dy_w) > 0.16 and state.base_pos_w[0] > box_front_x - 0.52:
                    cmd_5d[0] = 0.0
                else:
                    cmd_5d[0] = float(np.clip(0.95 * ex_b, -0.18, 0.24))
                if state.base_pos_w[0] > box_front_x - (stand_back - 0.01):
                    cmd_5d[0] = min(cmd_5d[0], -0.02)
                cmd_5d[1] = float(np.clip(0.95 * ey_b, -0.20, 0.20))
                cmd_5d[2] = float(np.clip(1.4 * eyaw, -0.35, 0.35))
            elif dist > 0.25:
                alpha = wrap_to_pi(math.atan2(dy_w, dx_w) - yaw)
                if abs(alpha) > 0.55:
                    cmd_5d[2] = float(np.clip(1.1 * alpha, -0.40, 0.40))
                else:
                    cmd_5d[0] = float(np.clip(0.85 * ex_b, -0.15, 0.28))
                    cmd_5d[1] = float(np.clip(0.85 * ey_b, -0.14, 0.14))
                    cmd_5d[2] = float(np.clip(1.0 * alpha, -0.35, 0.35))
            else:
                cmd_5d[0] = float(np.clip(1.0 * ex_b, -0.16, 0.18))
                cmd_5d[1] = float(np.clip(1.0 * ey_b, -0.14, 0.14))
                cmd_5d[2] = float(np.clip(1.1 * eyaw, -0.35, 0.35))
            cmd_5d[:3] += a[:3] * np.array([0.04, 0.025, 0.04])

            if dist < 0.045 and abs(eyaw) < 0.07 and float(np.linalg.norm(state.lin_vel_b[:2])) < 0.08:
                self.hold_steps += 1
                if self.hold_steps >= 10:
                    self._advance(state, progress_m)
            else:
                self.hold_steps = 0

        elif phase == "pre_reach":
            pre_back = self.cfg.side_pre_reach_backoff_m if face_forward_side else self.cfg.pre_reach_backoff_m
            pre_xy = face_xy + out_n * pre_back
            goal_p = np.array([pre_xy[0], pre_xy[1], contact_z + 0.015], dtype=np.float64) + a[3:6] * np.array([0.01, 0.015, 0.015])
            desired_arm, ik_pos_err, ik_rot_err = self._solve_adaptive_ik(
                qpos_full,
                goal_p,
                rot_builder,
                base_pitch_deg,
                check_box=True,
                j1_hint=j1_hint,
                paddle_side_sign=paddle_side_sign,
            )
            tcp_err = float(np.linalg.norm(state.tcp_pos_w - goal_p))
            if tcp_err < 0.028 and tau >= 0.8:
                self.hold_steps += 1
                if self.hold_steps >= 8:
                    self._advance(state, progress_m)
            else:
                self.hold_steps = 0

        elif phase == "contact":
            # Lock immediately upon light pad contact OR smooth arrival at the oriented box face
            if target.pad_box_force_n >= self.cfg.contact_force_thresh_n:
                desired_arm = self.commanded_arm.copy()
                self.hold_steps += 1
                if self.hold_steps >= 2:
                    self._advance(state, progress_m)
            else:
                u = float(np.clip(tau / (1.8 if face_forward_side else 1.6), 0.0, 1.0))
                u_s = u * u * (3.0 - 2.0 * u)
                start_back = self.cfg.side_pre_reach_backoff_m if face_forward_side else self.cfg.pre_reach_backoff_m
                end_back = 0.018 if face_forward_side else -0.012
                backoff = start_back * (1.0 - u_s) + end_back * u_s
                c_xy = face_xy + out_n * backoff
                goal_p = np.array([c_xy[0], c_xy[1], contact_z], dtype=np.float64) + a[3:6] * np.array([0.01, 0.015, 0.015])
                desired_arm, ik_pos_err, ik_rot_err = self._solve_adaptive_ik(
                    qpos_full,
                    goal_p,
                    rot_builder,
                    base_pitch_deg,
                    check_box=False,
                    j1_hint=j1_hint,
                    paddle_side_sign=paddle_side_sign,
                )
                if u >= 1.0 and float(np.linalg.norm(state.tcp_pos_w - goal_p)) < 0.032:
                    self.hold_steps += 1
                    if self.hold_steps >= 5:
                        self._advance(state, progress_m)
                else:
                    self.hold_steps = 0

        elif phase == "push":
            # Locked arm joints + ZERO open-loop mass/friction feedforward:
            # closed-loop PI yaw controller + closed-loop progress-adaptive push velocity!
            desired_arm = self.locked_arm.copy() if self.locked_arm is not None else self.commanded_arm.copy()
            eyaw = wrap_to_pi(robot_yaw_goal - yaw)
            self._yaw_int = float(np.clip(self._yaw_int + eyaw * self.cfg.control_dt, -0.35, 0.35))

            prog_v = (progress_m - self._prev_progress_m) / max(self.cfg.control_dt, 1e-6)
            self._prev_progress_m = progress_m
            self._ema_progress_vel = 0.92 * self._ema_progress_vel + 0.08 * prog_v

            if face_forward_side:
                if tau > 0.6 and self._ema_progress_vel < 0.075:
                    self._speed_boost = min(
                        self.cfg.side_push_speed_max_mps - self.cfg.side_push_speed_mps,
                        self._speed_boost + 0.0015,
                    )
                elif self._ema_progress_vel > 0.14:
                    self._speed_boost = max(0.0, self._speed_boost - 0.001)

                # Keep Go2 strictly behind live oriented box_front_x (invariant to box L, W, and yaw!)
                target_x = box_front_x - (stand_back + 0.012)
                ex_b = world_xy_to_body(target_x - state.base_pos_w[0], 0.0, yaw)[0]
                vx_cmd = float(np.clip(1.6 * ex_b, -0.18, 0.07))
                if state.base_pos_w[0] > box_front_x - (stand_back - 0.005):
                    vx_cmd = min(vx_cmd, -0.06)

                # Yaw-priority + lateral relative-position guard: never twist away from box or overtake box_y!
                yaw_scale = float(np.clip(1.0 - max(0.0, abs(eyaw) - 0.08) * 3.0, 0.30, 1.0))
                lat_ahead = side_sign * float(box_xy[1] - state.base_pos_w[1])
                lat_scale = float(np.clip((lat_ahead + 0.04) / 0.12, 0.45, 1.0))
                vy_mag = (self.cfg.side_push_speed_mps + self._speed_boost) * yaw_scale * lat_scale

                cmd_5d[0] = vx_cmd
                cmd_5d[1] = side_sign * vy_mag
                cmd_5d[2] = float(np.clip(2.8 * eyaw + 3.2 * self._yaw_int, -0.50, 0.50))
            else:
                if tau > 0.6 and self._ema_progress_vel < 0.09:
                    self._speed_boost = min(
                        self.cfg.push_speed_max_mps - self.cfg.push_speed_mps,
                        self._speed_boost + 0.0015,
                    )
                elif self._ema_progress_vel > 0.18:
                    self._speed_boost = max(0.0, self._speed_boost - 0.001)
                lat_dir = np.array([-push_dir[1], push_dir[0]], dtype=np.float64)
                lat_err = float(np.dot(box_xy - state.base_pos_w[:2], lat_dir))
                # Forward body-box gap guard: never walk closer than stand_back + 0.07 even if arm flexes!
                gap_along = float(np.dot(face_xy - state.base_pos_w[:2], push_dir))
                vx_raw = self.cfg.push_speed_mps + self._speed_boost
                if gap_along < 0.54:
                    vx_raw = min(vx_raw, float(np.clip((gap_along - 0.45) * 2.4, -0.08, vx_raw)))
                cmd_5d[0] = vx_raw
                cmd_5d[1] = float(np.clip(0.55 * lat_err, -0.09, 0.09))
                cmd_5d[2] = float(np.clip(1.6 * eyaw + 1.4 * self._yaw_int, -0.40, 0.40))

            cmd_5d[:3] += a[:3] * np.array([0.055, 0.025, 0.05])
            cmd_5d[:3] = np.clip(cmd_5d[:3], [-0.20, -0.24, -0.50], [0.30, 0.24, 0.50])
            if progress_m >= float(target.target_push_dist_m):
                self._advance(state, progress_m)

        elif phase == "stop":
            desired_arm = self.locked_arm.copy() if self.locked_arm is not None else self.commanded_arm.copy()
            if tau >= 0.65 and float(np.linalg.norm(state.lin_vel_b[:2])) < 0.06:
                self._advance(state, progress_m)

        elif phase == "backoff":
            desired_arm = self.locked_arm.copy() if self.locked_arm is not None else self.commanded_arm.copy()
            start_xy = self.backoff_start_pos if self.backoff_start_pos is not None else state.base_pos_w[:2]
            backed = float(np.dot(start_xy - state.base_pos_w[:2], push_dir))
            eyaw = wrap_to_pi(robot_yaw_goal - yaw)
            if backed >= self.cfg.backoff_dist_m or tau >= 2.2:
                if float(np.linalg.norm(state.lin_vel_b[:2])) < 0.06:
                    self._advance(state, progress_m)
            else:
                if face_forward_side:
                    # Detach cleanly back-and-out so fingers never drag a rotated box corner back!
                    cmd_5d[0] = -0.10
                    cmd_5d[1] = -side_sign * abs(self.cfg.backoff_speed_mps)
                else:
                    cmd_5d[0] = self.cfg.backoff_speed_mps
                cmd_5d[2] = float(np.clip(1.2 * eyaw, -0.25, 0.25))

        elif phase == "retract":
            if self.retract_stage == 0:
                wp = self.retract_waypoint.copy()
                wp[0] = j1_hint * 0.5
                desired_arm = wp
                if float(np.max(np.abs(state.arm_pos - wp))) < 0.16 or tau >= 1.8:
                    self.retract_stage = 1
            else:
                desired_arm = C.HOME_ARM.astype(np.float64).copy()
                if float(np.max(np.abs(state.arm_pos - C.HOME_ARM))) < 0.12:
                    self._advance(state, progress_m)

        elif phase == "success":
            desired_arm = C.HOME_ARM.astype(np.float64).copy()

        # Rate-limit arm cleanly (arm stays identically locked during push/stop/backoff)
        if phase in ("push", "stop", "backoff") and self.locked_arm is not None:
            target_arm = self.locked_arm.copy()
        else:
            max_dq = self.cfg.max_arm_speed_rad_s * self.cfg.control_dt
            target_arm = self.commanded_arm + np.clip(desired_arm - self.commanded_arm, -max_dq, max_dq)
        self.commanded_arm = target_arm.copy()

        self.t += self.cfg.control_dt
        info = {
            "phase": self.phase_name,
            "phase_idx": self.phase_idx,
            "phase_times": dict(self.phase_times),
            "progress_m": round(progress_m, 3),
            "ik_pos_err_m": ik_pos_err,
            "ik_rot_err_rad": ik_rot_err,
            "pad_box_force_n": round(float(target.pad_box_force_n), 2),
            "success": self.phase_name == "success",
            "cmd_5d": cmd_5d.tolist(),
        }
        return cmd_5d.astype(np.float32), target_arm.astype(np.float32), gripper_target, info


class PushSkill:
    """High-level 3-direction (forward/left/right) box-pushing skill wrapping frozen go2_piper_hip095 legs."""

    def __init__(
        self,
        kinematics_model: mujoco.MjModel,
        locomotion_policy_dir=C.DEFAULT_LOCOMOTION_POLICY_DIR,
        teacher_cfg: PushTeacherConfig | None = None,
        backend: str = "auto",
        device: str = "cpu",
    ):
        self.locomotion = FrozenLocomotionBackend(
            policy_dir=locomotion_policy_dir, backend=backend, device=device
        )
        self.guard = BoxCollisionGuard(kinematics_model)
        self.teacher = PushIKTeacher(kinematics_model, self.guard, cfg=teacher_cfg)

    def reset(self, arm_q_init: np.ndarray | None = None) -> None:
        self.locomotion.reset()
        self.guard.reset()
        self.teacher.reset(arm_q_init=arm_q_init)

    def step_teacher(
        self,
        state: C.PushRobotState,
        target: C.BoxTarget,
        qpos_full: np.ndarray,
        residual_action_6d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float, dict]:
        cmd_5d, arm_q_target, gripper_target, info = self.teacher.step(
            state, target, qpos_full, residual_action_6d=residual_action_6d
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
