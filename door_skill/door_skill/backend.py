"""Frozen go2_piper_hip095 locomotion backend (pure ONNX or TorchScript, zero external dependencies)."""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np

from . import contract as C


class FrozenLocomotionBackend:
    """Wraps frozen go2_piper_hip095 12-DoF leg policy with 5-frame history, gait clock, and action filtering."""

    def __init__(
        self,
        policy_dir: Path | str = C.DEFAULT_LOCOMOTION_POLICY_DIR,
        backend: str = "auto",
        device: str = "cpu",
    ):
        self.policy_dir = Path(policy_dir)
        manifest_path = self.policy_dir / "policy_contract.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            if manifest.get("input_size") != C.HISTORY * C.FRAME_SIZE or manifest.get("output_size") != 12:
                raise ValueError(f"Incompatible locomotion policy contract in {manifest_path}")

        onnx_path = self.policy_dir / "policy.onnx"
        jit_path = self.policy_dir / "policy.pt"

        if backend == "auto":
            try:
                import onnxruntime as ort  # noqa: F401

                backend = "onnx" if onnx_path.is_file() else "jit"
            except ImportError:
                backend = "jit"

        self.backend_name = backend
        self.device = device
        if backend == "onnx":
            import onnxruntime as ort

            if not onnx_path.is_file():
                raise FileNotFoundError(f"Missing ONNX locomotion policy: {onnx_path}")
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"]
            )
            self._input_name = self._session.get_inputs()[0].name
            self._jit_model = None
        elif backend == "jit":
            import torch

            if not jit_path.is_file():
                raise FileNotFoundError(f"Missing TorchScript locomotion policy: {jit_path}")
            self._torch = torch
            self._jit_model = torch.jit.load(str(jit_path), map_location=device).eval()
            self._session = None
        else:
            raise ValueError(f"Unsupported backend: {backend!r}")

        self.reset()

    def reset(self) -> None:
        self.history = np.zeros((C.HISTORY, C.FRAME_SIZE), dtype=np.float32)
        self.previous_raw_action = np.zeros(12, dtype=np.float32)
        self.ramped_cmd = np.zeros(5, dtype=np.float32)
        self.phase = (np.array([0.0, 0.5, 0.5, 0.0], dtype=np.float32) + C.GAIT_FREQ_HZ * C.CONTROL_DT) % 1.0

    def _run_model(self, obs_300: np.ndarray) -> np.ndarray:
        if self.backend_name == "onnx":
            out = self._session.run(None, {self._input_name: obs_300.reshape(1, -1)})[0][0]
            return np.asarray(out, dtype=np.float32)
        with self._torch.inference_mode():
            out = self._jit_model(self._torch.from_numpy(obs_300.reshape(1, -1)).to(self.device))[0]
            return out.detach().cpu().numpy().astype(np.float32)

    def infer(
        self,
        lin_vel_b: np.ndarray,
        ang_vel_b: np.ndarray,
        gravity_b: np.ndarray,
        leg_pos: np.ndarray,
        leg_vel: np.ndarray,
        arm_pos: np.ndarray,
        target_cmd_5d: np.ndarray,
        dt: float = C.CONTROL_DT,
    ) -> tuple[np.ndarray, np.ndarray]:
        target = np.clip(np.asarray(target_cmd_5d, dtype=np.float32), C.COMMAND_LOW, C.COMMAND_HIGH)
        max_delta = C.COMMAND_RATE * float(dt)
        self.ramped_cmd = self.ramped_cmd + np.clip(target - self.ramped_cmd, -max_delta, max_delta)

        clocks = (
            self.phase if float(np.linalg.norm(self.ramped_cmd[:3])) > 0.01 else np.full(4, -1.0, dtype=np.float32)
        )
        frame = np.concatenate(
            (
                np.asarray(lin_vel_b, dtype=np.float32),
                np.asarray(ang_vel_b, dtype=np.float32),
                np.asarray(gravity_b, dtype=np.float32),
                self.ramped_cmd,
                np.asarray(leg_pos, dtype=np.float32) - C.HOME_LEGS,
                np.asarray(leg_vel, dtype=np.float32),
                self.previous_raw_action,
                clocks,
                np.asarray(arm_pos, dtype=np.float32) - C.ARM_OBSERVATION_REFERENCE,
            )
        ).astype(np.float32)

        self.history[:-1] = self.history[1:]
        self.history[-1] = frame

        raw_action = np.clip(self._run_model(self.history), -C.ACTION_CLIP, C.ACTION_CLIP)
        leg_target = C.HOME_LEGS + C.ACTION_SCALE * (
            C.ACTION_ALPHA * raw_action + (1.0 - C.ACTION_ALPHA) * self.previous_raw_action
        )
        self.previous_raw_action = raw_action.copy()
        self.phase = (self.phase + C.GAIT_FREQ_HZ * float(dt)) % 1.0
        return leg_target.astype(np.float32), self.ramped_cmd.copy()
