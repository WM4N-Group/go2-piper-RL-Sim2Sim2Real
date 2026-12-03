"""Unit and MuJoCo Sim2Sim end-to-end tests for self-contained ClimbSkill (pure ONNX + JIT)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest

import numpy as np
import onnxruntime as ort
import torch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sim")]

from climb_skill import (
    CAMERA_OUT_H,
    CAMERA_OUT_W,
    CAMERA_RAW_H,
    CAMERA_RAW_W,
    DEFAULT_POLICY_DIR,
    DEPTH_GRU_HIDDEN_SIZE,
    HOME_ARM,
    HOME_LEGS,
    LEG_KD,
    LEG_KP,
    NUM_OBS,
    NUM_PROP,
    ClimbConfig,
    ClimbSkill,
    ClimbState,
    DepthProcessor,
)
from mujoco_climb import run_episode


class ClimbSkillTests(unittest.TestCase):
    def test_contract_aligned_with_nav_skill(self):
        np.testing.assert_allclose(HOME_ARM, [0.0, 1.0, -1.2, 0.0, 0.2, 0.0], atol=1e-7)
        np.testing.assert_allclose(HOME_LEGS, [0.0] * 4 + [0.9] * 4 + [-1.8] * 4, atol=1e-7)
        self.assertEqual(LEG_KP, 20.0)
        self.assertEqual(LEG_KD, 1.5)
        self.assertEqual(NUM_OBS, 819)

    def test_policy_jit_and_onnx_parity(self):
        jit_pol = torch.jit.load(str(DEFAULT_POLICY_DIR / "policy.pt"), map_location="cpu").eval()
        ort_pol = ort.InferenceSession(
            str(DEFAULT_POLICY_DIR / "policy.onnx"), providers=["CPUExecutionProvider"]
        )
        torch.manual_seed(0)
        obs = torch.randn(1, NUM_OBS)
        latent = torch.randn(1, 32)
        with torch.inference_mode():
            y_jit = jit_pol(obs.clone(), latent).numpy()
            y_ort = ort_pol.run(None, {"obs": obs.numpy(), "scandots_latent": latent.numpy()})[0]
        self.assertLess(float(np.max(np.abs(y_jit - y_ort))), 1e-4)

    def test_depth_encoder_jit_and_onnx_recurrent_parity(self):
        jit_depth = torch.jit.load(str(DEFAULT_POLICY_DIR / "depth_latest.pt"), map_location="cpu").eval()
        jit_depth.depth_encoder.hidden_states = torch.zeros(1, 0, DEPTH_GRU_HIDDEN_SIZE)
        ort_depth = ort.InferenceSession(
            str(DEFAULT_POLICY_DIR / "depth_latest.onnx"), providers=["CPUExecutionProvider"]
        )
        self.assertEqual([i.name for i in ort_depth.get_inputs()], ["depth_image", "proprioception", "h_in"])
        self.assertEqual([o.name for o in ort_depth.get_outputs()], ["depth_latent_and_yaw", "h_out"])

        rng = np.random.default_rng(42)
        h = np.zeros((1, 1, DEPTH_GRU_HIDDEN_SIZE), dtype=np.float32)
        for _ in range(15):
            d_np = rng.uniform(-0.5, 0.5, size=(1, CAMERA_OUT_H, CAMERA_OUT_W)).astype(np.float32)
            p_np = rng.normal(0.0, 1.0, size=(1, NUM_PROP)).astype(np.float32)
            with torch.inference_mode():
                y_jit = jit_depth(torch.from_numpy(d_np), torch.from_numpy(p_np)).numpy()
                h_jit = jit_depth.depth_encoder.hidden_states.detach().numpy()
            y_ort, h = ort_depth.run(
                ["depth_latent_and_yaw", "h_out"],
                {"depth_image": d_np, "proprioception": p_np, "h_in": h},
            )
            self.assertLess(float(np.max(np.abs(y_jit - y_ort))), 1e-4)
            self.assertLess(float(np.max(np.abs(h_jit - h))), 1e-4)

    def test_depth_processor_and_skill_step_reset_and_backend_parity(self):
        proc = DepthProcessor()
        raw = np.full((CAMERA_RAW_H, CAMERA_RAW_W), 1.75, dtype=np.float32)
        d = proc.preprocess(raw, is_zplane=False)
        self.assertEqual(d.shape, (CAMERA_OUT_H, CAMERA_OUT_W))
        self.assertAlmostEqual(float(np.mean(d)), 0.0, places=3)

        skill_onnx = ClimbSkill(backend="onnx")
        skill_jit = ClimbSkill(backend="jit")
        self.assertEqual(skill_onnx.backend_name, "onnx")
        self.assertEqual(skill_jit.backend_name, "jit")

        state = ClimbState(
            roll=0.0,
            pitch=0.0,
            ang_vel_b=np.zeros(3, dtype=np.float32),
            leg_pos=HOME_LEGS.copy(),
            leg_vel=np.zeros(12, dtype=np.float32),
            foot_contact=np.ones(4, dtype=bool),
        )
        leg1, arm1, info1 = skill_onnx.step(state, raw, depth_is_zplane=False)
        leg_j1, arm_j1, _ = skill_jit.step(state, raw, depth_is_zplane=False)
        self.assertEqual(leg1.shape, (12,))
        np.testing.assert_allclose(arm1, HOME_ARM, atol=1e-7)
        np.testing.assert_allclose(arm_j1, HOME_ARM, atol=1e-7)
        np.testing.assert_allclose(leg1, leg_j1, atol=1e-4)
        self.assertTrue(info1["depth_updated"])

        # Multi-step parity across multiple 10 Hz depth updates
        rng = np.random.default_rng(7)
        for step_idx in range(1, 20):
            st = ClimbState(
                roll=float(rng.normal(0.0, 0.05)),
                pitch=float(rng.normal(0.0, 0.05)),
                ang_vel_b=rng.normal(0.0, 0.2, size=3).astype(np.float32),
                leg_pos=(HOME_LEGS + rng.normal(0.0, 0.05, size=12)).astype(np.float32),
                leg_vel=rng.normal(0.0, 0.5, size=12).astype(np.float32),
                foot_contact=rng.uniform(0.0, 1.0, size=4) > 0.3,
            )
            frame = rng.uniform(0.3, 3.4, size=(CAMERA_RAW_H, CAMERA_RAW_W)).astype(np.float32) if step_idx % 5 == 0 else None
            lo, ao, _ = skill_onnx.step(st, frame, depth_is_zplane=True)
            lj, aj, _ = skill_jit.step(st, frame, depth_is_zplane=True)
            np.testing.assert_allclose(lo, lj, atol=1e-4)
            np.testing.assert_allclose(ao, aj, atol=1e-7)

        # Reset must reproduce identical deterministic first step
        skill_onnx.reset()
        leg2, arm2, _ = skill_onnx.step(state, raw, depth_is_zplane=False)
        np.testing.assert_allclose(leg1, leg2, atol=1e-6)
        np.testing.assert_allclose(arm2, HOME_ARM, atol=1e-7)

        # Invalid preprocessed depth shapes / NaNs and invalid ClimbConfig must raise clearly
        skill_onnx.reset()
        with self.assertRaises(ValueError):
            skill_onnx.step(state, raw, depth_is_preprocessed=True)
        bad_d = np.zeros((CAMERA_OUT_H, CAMERA_OUT_W), dtype=np.float32)
        bad_d[0, 0] = np.nan
        with self.assertRaises(ValueError):
            skill_onnx.step(state, bad_d, depth_is_preprocessed=True)
        with self.assertRaises(ValueError):
            ClimbSkill(cfg=ClimbConfig(depth_update_decimation=0), backend="onnx")
        with self.assertRaises(ValueError):
            ClimbSkill(cfg=ClimbConfig(depth_lag_frames=-1), backend="onnx")

    def test_zero_pytorch_pure_onnx_runtime(self):
        code = (
            "import sys; sys.modules['torch'] = None; sys.modules['torchvision'] = None; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "import numpy as np; "
            "from climb_skill import ClimbSkill, ClimbState, HOME_LEGS, HOME_ARM, CAMERA_RAW_H, CAMERA_RAW_W; "
            "s = ClimbSkill(backend='onnx'); "
            "assert s.backend_name == 'onnx'; "
            "st = ClimbState(0.0, 0.0, np.zeros(3, np.float32), HOME_LEGS.copy(), np.zeros(12, np.float32), np.ones(4, bool)); "
            "d = np.full((CAMERA_RAW_H, CAMERA_RAW_W), 1.5, dtype=np.float32); "
            "lq, aq, info = s.step(st, d, depth_is_zplane=True); "
            "assert lq.shape == (12,) and np.isfinite(lq).all(); "
            "assert np.allclose(aq, HOME_ARM); "
            "assert info['backend'] == 'onnx'"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"Zero-PyTorch check failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")

    def test_mujoco_sim2sim_general_climb_stairs_ledge_and_multiplatform(self):
        os.environ.setdefault("MUJOCO_GL", "egl")
        res14 = run_episode(num_steps=6, step_height=0.14, start_yaw_deg=15.0, seconds=13.0, backend="onnx")
        self.assertEqual(res14["backend"], "onnx")
        self.assertFalse(res14["fell"], f"14cm angled stairs fell: {res14}")
        self.assertTrue(res14["topped_and_stopped"], f"14cm angled stairs failed: {res14}")
        self.assertEqual(res14["feet_on_top_count"], 4)
        self.assertLess(abs(res14["final_yaw_deg"]), 15.0)
        self.assertLess(res14["max_arm_err_rad"], 0.15)

        res18 = run_episode(num_steps=6, step_height=0.18, start_yaw_deg=0.0, seconds=13.0, backend="onnx")
        self.assertEqual(res18["backend"], "onnx")
        self.assertFalse(res18["fell"], f"18cm steep stairs fell: {res18}")
        self.assertTrue(res18["topped_and_stopped"], f"18cm steep stairs failed: {res18}")
        self.assertEqual(res18["feet_on_top_count"], 4)
        self.assertLess(abs(res18["final_yaw_deg"]), 15.0)

        res_ledge = run_episode(
            num_steps=1,
            step_height=0.35,
            step_depth=0.30,
            stair_width=0.60,
            top_platform_len=2.6,
            wider_top_extra=0.0,
            seconds=10.0,
            backend="onnx",
        )
        self.assertEqual(res_ledge["backend"], "onnx")
        self.assertFalse(res_ledge["fell"], f"35cm x 60cm narrow ledge fell: {res_ledge}")
        self.assertTrue(res_ledge["topped_and_stopped"], f"35cm x 60cm narrow ledge failed: {res_ledge}")
        self.assertEqual(res_ledge["feet_on_top_count"], 4)
        self.assertLess(res_ledge["max_arm_err_rad"], 0.15)

        res_multi = run_episode(
            num_steps=2,
            step_height=0.35,
            step_depth=1.40,
            stair_width=1.6,
            top_platform_len=2.8,
            wider_top_extra=0.0,
            seconds=14.0,
            backend="onnx",
        )
        self.assertEqual(res_multi["backend"], "onnx")
        self.assertFalse(res_multi["fell"], f"35cm x 2 multi-platform fell: {res_multi}")
        self.assertTrue(res_multi["topped_and_stopped"], f"35cm x 2 multi-platform failed: {res_multi}")
        self.assertEqual(res_multi["feet_on_top_count"], 4)
        self.assertLess(res_multi["max_arm_err_rad"], 0.15)


if __name__ == "__main__":
    unittest.main()
