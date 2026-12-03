"""Clean, simulator-agnostic ClimbSkill wrapper for Go2 + Standard PiPER visual stair climbing.

Supports pure ONNX Runtime inference (zero PyTorch required) as well as TorchScript JIT.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

import numpy as np

from .contract import (
    ACTION_CLIP,
    ACTION_SCALE,
    CAMERA_OUT_H,
    CAMERA_OUT_W,
    CMD_VX_MAX,
    CMD_VX_MIN,
    DEFAULT_CMD_VX,
    DEFAULT_POLICY_DIR,
    DEPTH_GRU_HIDDEN_SIZE,
    DEPTH_UPDATE_DECIMATION,
    EFFORT_LIMIT,
    HOME_ARM,
    HOME_LEGS,
    LEG_KD,
    LEG_KP,
    NUM_HIST,
    NUM_PRIV_EXPLICIT,
    NUM_PRIV_LATENT,
    NUM_PROP,
    NUM_SCAN,
    OBS_CLIP,
    SATURATION_EFFORT,
    VELOCITY_LIMIT,
)
from .depth import DepthProcessor


def wrap_to_pi(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


@dataclass
class ClimbState:
    """Minimal proprioceptive + foot-contact robot state at 50 Hz (zero privileged info)."""

    roll: float
    pitch: float
    ang_vel_b: np.ndarray        # (3,) body angular velocity [rad/s]
    leg_pos: np.ndarray          # (12,) joint positions in LEGS order [rad]
    leg_vel: np.ndarray          # (12,) joint velocities in LEGS order [rad/s]
    foot_contact: np.ndarray     # (4,) bool or float (>0.5 means contact > 2N) in FL, FR, RL, RR order
    arm_pos: np.ndarray | None = None


@dataclass
class ClimbConfig:
    """Configuration for ClimbSkill inference and motor delay behavior."""

    cmd_vx: float = DEFAULT_CMD_VX
    use_action_delay: bool = True
    depth_update_decimation: int = DEPTH_UPDATE_DECIMATION
    depth_lag_frames: int = 1


class ClimbSkill:
    """Self-contained visual stair-climbing skill for Go2 + Standard PiPER.

    Usage:
        skill = ClimbSkill()                  # auto-selects pure ONNX on CPU (zero PyTorch)
        skill = ClimbSkill(backend="onnx")    # explicit pure ONNX Runtime (policy.onnx + depth_latest.onnx)
        skill = ClimbSkill(backend="jit")     # TorchScript JIT (policy.pt + depth_latest.pt)
        skill.reset()
        skill.set_speed(0.45)
        leg_q_target, arm_q_target, info = skill.step(state, depth_raw_60x106)
    """

    def __init__(
        self,
        policy_dir: Path | str = DEFAULT_POLICY_DIR,
        cfg: ClimbConfig | None = None,
        backend: str = "auto",
        device: str = "cpu",
    ):
        self.policy_dir = Path(policy_dir)
        self.cfg = cfg if cfg is not None else ClimbConfig()
        if self.cfg.depth_update_decimation < 1:
            raise ValueError(f"depth_update_decimation must be >= 1, got {self.cfg.depth_update_decimation}")
        if self.cfg.depth_lag_frames < 0:
            raise ValueError(f"depth_lag_frames must be >= 0, got {self.cfg.depth_lag_frames}")
        self.device_str = str(device)

        policy_onnx = self.policy_dir / "policy.onnx"
        depth_onnx = self.policy_dir / "depth_latest.onnx"
        policy_jit = self.policy_dir / "policy.pt"
        depth_jit = self.policy_dir / "depth_latest.pt"

        if backend == "auto":
            if self.device_str.startswith("cuda"):
                backend = "jit"
            else:
                try:
                    import onnxruntime as ort  # noqa: F401

                    backend = "onnx" if (policy_onnx.is_file() and depth_onnx.is_file()) else "jit"
                except ImportError:
                    backend = "jit"

        self.backend_name = backend
        self._torch = None
        self.device = None
        self.policy = None
        self.depth_encoder = None
        self._policy_sess = None
        self._depth_sess = None

        if backend == "onnx":
            import onnxruntime as ort

            if not policy_onnx.is_file():
                raise FileNotFoundError(f"Missing ONNX policy: {policy_onnx}")
            if not depth_onnx.is_file():
                raise FileNotFoundError(f"Missing ONNX depth encoder: {depth_onnx}")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            self._policy_sess = ort.InferenceSession(
                str(policy_onnx), sess_options=options, providers=["CPUExecutionProvider"]
            )
            self._depth_sess = ort.InferenceSession(
                str(depth_onnx), sess_options=options, providers=["CPUExecutionProvider"]
            )
            self._depth_in_names = [i.name for i in self._depth_sess.get_inputs()]
            if self._depth_in_names != ["depth_image", "proprioception", "h_in"]:
                raise ValueError(
                    f"Unexpected depth_latest.onnx inputs {self._depth_in_names}; "
                    "expected ['depth_image', 'proprioception', 'h_in']"
                )
        elif backend == "jit":
            import torch

            if not policy_jit.is_file():
                raise FileNotFoundError(f"Missing TorchScript policy: {policy_jit}")
            if not depth_jit.is_file():
                raise FileNotFoundError(f"Missing TorchScript depth encoder: {depth_jit}")
            self._torch = torch
            self.device = torch.device(self.device_str)
            self.policy = torch.jit.load(str(policy_jit), map_location=self.device).eval()
            self.depth_encoder = torch.jit.load(str(depth_jit), map_location=self.device).eval()
        else:
            raise ValueError(f"Unsupported backend: {backend!r} (expected 'auto', 'onnx', or 'jit')")

        self.depth_processor = DepthProcessor(lag_frames=self.cfg.depth_lag_frames)
        self._dummy_scan = np.zeros(NUM_SCAN, dtype=np.float32)
        self._dummy_priv_explicit = np.zeros(NUM_PRIV_EXPLICIT, dtype=np.float32)
        self._dummy_priv_latent = np.zeros(NUM_PRIV_LATENT, dtype=np.float32)
        self.reset()

    def reset(self) -> None:
        self._step_count = 0
        self._cmd_vx = float(np.clip(self.cfg.cmd_vx, CMD_VX_MIN, CMD_VX_MAX))
        self._obs_history = np.zeros((NUM_HIST, NUM_PROP), dtype=np.float32)
        self._action_history = np.zeros((8, 12), dtype=np.float32)
        self._prev_contact = np.zeros(4, dtype=bool)
        self._has_prev_contact = False
        self._depth_latent: np.ndarray | None = None
        self._depth_latent_t = None
        self._depth_h = np.zeros((1, 1, DEPTH_GRU_HIDDEN_SIZE), dtype=np.float32)
        self._yaw_pred = np.zeros(2, dtype=np.float32)
        self.depth_processor.reset()
        if self.backend_name == "jit" and hasattr(self.depth_encoder, "depth_encoder"):
            self.depth_encoder.depth_encoder.hidden_states = self._torch.zeros(
                1, 0, DEPTH_GRU_HIDDEN_SIZE, device=self.device
            )

    def set_speed(self, vx: float) -> float:
        """Set forward stair-climbing speed command in [0.3, 0.6] m/s."""
        self._cmd_vx = float(np.clip(vx, CMD_VX_MIN, CMD_VX_MAX))
        return self._cmd_vx

    @staticmethod
    def compute_leg_torque(
        q_target: np.ndarray, leg_pos: np.ndarray, leg_vel: np.ndarray
    ) -> np.ndarray:
        """Exact ParkourDCMotor torque-velocity clamped PD torque (kp=20.0, kd=1.5)."""
        q_t = np.asarray(q_target, dtype=np.float32)
        q = np.asarray(leg_pos, dtype=np.float32)
        qd = np.asarray(leg_vel, dtype=np.float32)
        tau_cmd = LEG_KP * (q_t - q) - LEG_KD * qd
        max_eff = np.clip(SATURATION_EFFORT * (1.0 - qd / VELOCITY_LIMIT), 0.0, EFFORT_LIMIT)
        min_eff = np.clip(SATURATION_EFFORT * (-1.0 - qd / VELOCITY_LIMIT), -EFFORT_LIMIT, 0.0)
        return np.clip(tau_cmd, min_eff, max_eff).astype(np.float32)

    def _run_depth_encoder(self, d_lagged: np.ndarray, obs_prop: np.ndarray) -> None:
        if self.backend_name == "onnx":
            out, h_out = self._depth_sess.run(
                ["depth_latent_and_yaw", "h_out"],
                {
                    "depth_image": d_lagged[None, ...].astype(np.float32, copy=False),
                    "proprioception": obs_prop[None, ...].astype(np.float32, copy=False),
                    "h_in": self._depth_h,
                },
            )
            self._depth_h = np.asarray(h_out, dtype=np.float32)
            out_np = np.asarray(out, dtype=np.float32)
            self._depth_latent = out_np[:, :-2].copy()
            self._yaw_pred = out_np[0, -2:].copy()
        else:
            d_t = self._torch.from_numpy(d_lagged)[None, ...].to(self.device)
            p_t = self._torch.from_numpy(obs_prop)[None, ...].to(self.device)
            with self._torch.inference_mode():
                out = self.depth_encoder(d_t, p_t)
                self._depth_latent_t = out[:, :-2]
                self._depth_latent = self._depth_latent_t.detach().cpu().numpy().astype(np.float32)
                self._yaw_pred = out[0, -2:].detach().cpu().numpy().astype(np.float32)

    def _run_policy(self, obs_819: np.ndarray) -> np.ndarray:
        if self.backend_name == "onnx":
            out = self._policy_sess.run(
                None,
                {
                    "obs": obs_819[None, :].astype(np.float32, copy=False),
                    "scandots_latent": self._depth_latent,
                },
            )[0][0]
            return np.asarray(out, dtype=np.float32)
        with self._torch.inference_mode():
            out = (
                self.policy(
                    self._torch.from_numpy(obs_819)[None, ...].to(self.device),
                    self._depth_latent_t,
                )[0]
                .detach()
                .cpu()
                .numpy()
            )
            return np.asarray(out, dtype=np.float32)

    def step(
        self,
        state: ClimbState,
        depth_image: np.ndarray | None = None,
        *,
        depth_is_zplane: bool = True,
        depth_is_preprocessed: bool = False,
    ) -> tuple[np.ndarray, np.ndarray, dict]:
        """Advance one 50 Hz control step.

        Args:
            state: Current 50 Hz proprioceptive & foot-contact state.
            depth_image: Front depth camera frame. Required at least every `depth_update_decimation` (5)
                steps and on step 0. Pass raw meters `(60, 106)` (set `depth_is_zplane=True` for MuJoCo
                z-buffer or `False` for Euclidean distance_to_camera) or already normalized `(58, 87)`
                with `depth_is_preprocessed=True`.
        Returns:
            (leg_q_target_12, arm_q_target_6, info)
        """
        cur_contact = np.asarray(state.foot_contact).reshape(4) > 0.5
        if not self._has_prev_contact:
            self._prev_contact = cur_contact.copy()
            self._has_prev_contact = True
        contact_filt = np.logical_or(cur_contact, self._prev_contact).astype(np.float32) - 0.5
        self._prev_contact = cur_contact

        ang_vel_b = np.asarray(state.ang_vel_b, dtype=np.float32).reshape(3)
        leg_q = np.asarray(state.leg_pos, dtype=np.float32).reshape(12)
        leg_qd = np.asarray(state.leg_vel, dtype=np.float32).reshape(12)
        roll = wrap_to_pi(float(state.roll))
        pitch = wrap_to_pi(float(state.pitch))

        obs_prop = np.concatenate(
            [
                ang_vel_b * 0.25,
                np.array([roll, pitch], dtype=np.float32),
                np.array([0.0, 0.0, 0.0], dtype=np.float32),
                np.array([0.0, 0.0, self._cmd_vx], dtype=np.float32),
                np.array([1.0, 0.0], dtype=np.float32),
                leg_q - HOME_LEGS,
                leg_qd * 0.05,
                self._action_history[-1],
                contact_filt,
            ]
        ).astype(np.float32)

        depth_updated = False
        need_depth = (self._step_count % self.cfg.depth_update_decimation == 0) or (self._depth_latent is None)
        if need_depth:
            if depth_image is None:
                raise ValueError("depth_image must be provided on step 0 and every 5 control steps (10 Hz).")
            if depth_is_preprocessed:
                proc_d = np.asarray(depth_image, dtype=np.float32)
                if proc_d.shape != (CAMERA_OUT_H, CAMERA_OUT_W) or not np.isfinite(proc_d).all():
                    raise ValueError(
                        f"Preprocessed depth_image must be finite ({CAMERA_OUT_H}, {CAMERA_OUT_W}), got {proc_d.shape}"
                    )
            else:
                proc_d = self.depth_processor.preprocess(depth_image, is_zplane=depth_is_zplane)
            d_lagged = self.depth_processor.push_and_get(proc_d)
            self._run_depth_encoder(d_lagged, obs_prop)
            depth_updated = True

        obs_for_policy = obs_prop.copy()
        obs_for_policy[6:8] = 1.5 * self._yaw_pred
        obs_819 = np.concatenate(
            [
                obs_for_policy,
                self._dummy_scan,
                self._dummy_priv_explicit,
                self._dummy_priv_latent,
                self._obs_history.reshape(-1),
            ]
        )
        obs_819 = np.clip(obs_819, -OBS_CLIP, OBS_CLIP).astype(np.float32)

        raw_action = self._run_policy(obs_819)

        # Update 10-frame history buffer with yaw slots zeroed (exact IsaacLab contract)
        if self._step_count <= 1:
            self._obs_history[:] = obs_prop[None, :]
        else:
            self._obs_history[:-1] = self._obs_history[1:]
            self._obs_history[-1] = obs_prop

        self._action_history[:-1] = self._action_history[1:]
        self._action_history[-1] = raw_action
        applied_raw = (
            self._action_history[-2] if (self.cfg.use_action_delay and self._step_count >= 1) else self._action_history[-1]
        )
        applied_raw = np.clip(applied_raw, -ACTION_CLIP, ACTION_CLIP)
        leg_q_target = (applied_raw * ACTION_SCALE + HOME_LEGS).astype(np.float32)
        arm_q_target = HOME_ARM.copy()

        self._step_count += 1
        info = dict(
            step=self._step_count,
            backend=self.backend_name,
            cmd_vx=self._cmd_vx,
            depth_updated=depth_updated,
            yaw_pred=self._yaw_pred.tolist(),
            depth_58x87=self.depth_processor.latest,
        )
        return leg_q_target, arm_q_target, info
