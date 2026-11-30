"""Low-level policy inference backend supporting both ONNX Runtime and TorchScript JIT."""
from __future__ import annotations

import json
from pathlib import Path
import numpy as np

from . import contract as C


class LocomotionBackend:
    """Wraps the exported hip095 policy with 5-frame history, gait clock, action filter, and command ramping."""

    def __init__(self, policy_dir: Path | str = C.DEFAULT_POLICY_DIR, backend: str = "auto", device: str = "cpu"):
        self.policy_dir = Path(policy_dir)
        manifest_path = self.policy_dir / "policy_contract.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            if manifest.get("input_size") != C.HISTORY * C.FRAME_SIZE or manifest.get("output_size") != 12:
                raise ValueError(f"Incompatible policy contract in {manifest_path}")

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
                raise FileNotFoundError(f"Missing ONNX policy: {onnx_path}")
            self._session = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
            self._input_name = self._session.get_inputs()[0].name
            self._jit_model = None
        elif backend == "jit":
            import torch

            if not jit_path.is_file():
                raise FileNotFoundError(f"Missing TorchScript policy: {jit_path}")
            self._torch = torch
            self._jit_model = torch.jit.load(str(jit_path), map_location=device)
            self._jit_model.eval()
            self._session = None
        else:
            raise ValueError(f"Unsupported backend: {backend!r} (expected 'auto', 'onnx', or 'jit')")

        self.reset()

    def reset(self) -> None:
        self.history = np.zeros((C.HISTORY, C.FRAME_SIZE), dtype=np.float32)
        self.previous_raw_action = np.zeros(12, dtype=np.float32)
        self.ramped_cmd = np.zeros(5, dtype=np.float32)
        self.phase = (np.array([0.0, 0.5, 0.5, 0.0], dtype=np.float32) + C.GAIT_FREQ_HZ * C.CONTROL_DT) % 1.0

    def _run_model(self, obs_300: np.ndarray) -> np.ndarray:
        if self.backend_name == "onnx":
            action = self._session.run(None, {self._input_name: obs_300.reshape(1, -1)})[0][0]
            return np.asarray(action, dtype=np.float32)
        with self._torch.inference_mode():
            t = self._torch.from_numpy(obs_300.reshape(1, -1)).to(self.device)
            out = self._jit_model(t)[0].detach().cpu().numpy()
            return np.asarray(out, dtype=np.float32)

    def infer(self, state: C.NavState, target_cmd_5d: np.ndarray, dt: float = C.CONTROL_DT) -> tuple[np.ndarray, np.ndarray]:
        """Compute filtered 12-DoF leg joint targets given NavState and desired 5D command."""
        target = np.clip(np.asarray(target_cmd_5d, dtype=np.float32), C.COMMAND_LOW, C.COMMAND_HIGH)
        max_delta = C.COMMAND_RATE * float(dt)
        self.ramped_cmd = self.ramped_cmd + np.clip(target - self.ramped_cmd, -max_delta, max_delta)

        clocks = self.phase if float(np.linalg.norm(self.ramped_cmd[:3])) > 0.01 else np.full(4, -1.0, dtype=np.float32)

        frame = np.concatenate(
            (
                np.asarray(state.lin_vel_b, dtype=np.float32),
                np.asarray(state.ang_vel_b, dtype=np.float32),
                np.asarray(state.gravity_b, dtype=np.float32),
                self.ramped_cmd,
                np.asarray(state.leg_pos, dtype=np.float32) - C.HOME_LEGS,
                np.asarray(state.leg_vel, dtype=np.float32),
                self.previous_raw_action,
                clocks,
                np.asarray(state.arm_pos, dtype=np.float32) - C.ARM_OBSERVATION_REFERENCE,
            )
        ).astype(np.float32)

        if frame.shape != (C.FRAME_SIZE,) or not np.isfinite(frame).all():
            raise ValueError(f"Invalid observation frame shape={frame.shape}")

        self.history[:-1] = self.history[1:]
        self.history[-1] = frame

        raw_action = self._run_model(self.history)
        if not np.isfinite(raw_action).all():
            raise ValueError("Policy produced non-finite action")
        raw_action = np.clip(raw_action, -C.ACTION_CLIP, C.ACTION_CLIP)

        leg_target = C.HOME_LEGS + C.ACTION_SCALE * (
            C.ACTION_ALPHA * raw_action + (1.0 - C.ACTION_ALPHA) * self.previous_raw_action
        )
        self.previous_raw_action = raw_action.copy()
        self.phase = (self.phase + C.GAIT_FREQ_HZ * float(dt)) % 1.0
        return leg_target.astype(np.float32), self.ramped_cmd.copy()
