"""Standalone exporter for recurrent depth_latest.onnx with explicit GRU hidden state (h_in -> h_out).

Builds RecurrentDepthBackbone directly from a student training checkpoint (no Isaac Lab startup
required), exports opset-11 single-file ONNX compatible with Jetson onnxruntime==1.17.3, and
verifies multi-step numerical parity against depth_latest.pt.
"""
from __future__ import annotations

import argparse
import inspect
from pathlib import Path
import sys

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn

SCRIPT_DIR = Path(__file__).resolve().parent
CLIMB_SKILL_ROOT = SCRIPT_DIR.parents[2]
sys.path.insert(0, str(SCRIPT_DIR))

from modules.feature_extractors.depth_backbone import (  # noqa: E402
    DepthOnlyFCBackbone58x87,
    RecurrentDepthBackbone,
)


class RecurrentDepthOnnxWrapper(nn.Module):
    """Stateless wrapper exposing GRU hidden state (h_in -> h_out) for ONNX export."""

    def __init__(self, depth_encoder: RecurrentDepthBackbone):
        super().__init__()
        self.depth_encoder = depth_encoder

    def forward(
        self,
        depth_image: torch.Tensor,
        proprioception: torch.Tensor,
        h_in: torch.Tensor,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        depth_feat = self.depth_encoder.base_backbone(depth_image)
        comb = self.depth_encoder.combination_mlp(torch.cat((depth_feat, proprioception), dim=-1))
        rnn_out, h_out = self.depth_encoder.rnn(comb.unsqueeze(1), h_in)
        depth_latent_and_yaw = self.depth_encoder.output_mlp(rnn_out.squeeze(1))
        return depth_latent_and_yaw, h_out


def export_depth_encoder_onnx(
    checkpoint_path: Path,
    output_path: Path,
    num_prop: int = 53,
    depth_shape: tuple[int, int] = (58, 87),
    scandots_dim: int = 32,
    opset: int = 11,
) -> Path:
    ckpt = torch.load(str(checkpoint_path), map_location="cpu", weights_only=False)
    if "depth_encoder_state_dict" not in ckpt:
        raise KeyError(f"Checkpoint missing 'depth_encoder_state_dict': {checkpoint_path}")

    base_backbone = DepthOnlyFCBackbone58x87(
        scandots_output_dim=scandots_dim,
        output_activation=None,
        num_frames=1,
    )
    depth_encoder = RecurrentDepthBackbone(base_backbone, {"num_prop": num_prop})
    depth_encoder.load_state_dict(ckpt["depth_encoder_state_dict"], strict=True)
    depth_encoder.eval()

    wrapper = RecurrentDepthOnnxWrapper(depth_encoder).cpu().eval()
    depth_dummy = torch.zeros(1, depth_shape[0], depth_shape[1], dtype=torch.float32)
    prop_dummy = torch.zeros(1, num_prop, dtype=torch.float32)
    h_dummy = torch.zeros(1, 1, depth_encoder.recurrent_size, dtype=torch.float32)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    export_kwargs = dict(
        export_params=True,
        opset_version=opset,
        do_constant_folding=True,
        input_names=["depth_image", "proprioception", "h_in"],
        output_names=["depth_latent_and_yaw", "h_out"],
        dynamic_axes={},
    )
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    torch.onnx.export(
        wrapper,
        (depth_dummy, prop_dummy, h_dummy),
        str(output_path),
        **export_kwargs,
    )
    return output_path


def verify_parity(
    onnx_path: Path,
    jit_path: Path,
    steps: int = 20,
    num_prop: int = 53,
    depth_shape: tuple[int, int] = (58, 87),
    recurrent_size: int = 512,
) -> dict:
    jit_model = torch.jit.load(str(jit_path), map_location="cpu").eval()
    jit_model.depth_encoder.hidden_states = torch.zeros(1, 0, recurrent_size)

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    h = np.zeros((1, 1, recurrent_size), dtype=np.float32)

    rng = np.random.default_rng(12345)
    max_out_err = 0.0
    max_h_err = 0.0
    for _ in range(steps):
        d_np = rng.uniform(-0.5, 0.5, size=(1, depth_shape[0], depth_shape[1])).astype(np.float32)
        p_np = rng.normal(0.0, 1.0, size=(1, num_prop)).astype(np.float32)
        with torch.inference_mode():
            y_jit = jit_model(torch.from_numpy(d_np), torch.from_numpy(p_np)).numpy()
            h_jit = jit_model.depth_encoder.hidden_states.detach().numpy()
        y_ort, h = sess.run(
            ["depth_latent_and_yaw", "h_out"],
            {"depth_image": d_np, "proprioception": p_np, "h_in": h},
        )
        max_out_err = max(max_out_err, float(np.max(np.abs(y_jit - y_ort))))
        max_h_err = max(max_h_err, float(np.max(np.abs(h_jit - h))))

    return {
        "steps": steps,
        "max_output_abs_err": max_out_err,
        "max_hidden_abs_err": max_h_err,
        "inputs": [(i.name, i.shape, i.type) for i in sess.get_inputs()],
        "outputs": [(o.name, o.shape, o.type) for o in sess.get_outputs()],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=CLIMB_SKILL_ROOT / "training/checkpoints/general_climb_student_model_7498.pt",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=CLIMB_SKILL_ROOT / "policy/depth_latest.onnx",
    )
    parser.add_argument(
        "--verify-jit",
        type=Path,
        default=CLIMB_SKILL_ROOT / "policy/depth_latest.pt",
    )
    parser.add_argument("--steps", type=int, default=20)
    args = parser.parse_args()

    out = export_depth_encoder_onnx(args.checkpoint, args.output)
    print(f"Exported recurrent depth encoder ONNX to {out} ({out.stat().st_size} bytes)")
    if args.verify_jit is not None and args.verify_jit.is_file():
        report = verify_parity(out, args.verify_jit, steps=args.steps)
        print("Multi-step JIT vs ONNX parity:", report)
        if report["max_output_abs_err"] >= 1e-4 or report["max_hidden_abs_err"] >= 1e-4:
            raise RuntimeError(f"Parity check failed: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
