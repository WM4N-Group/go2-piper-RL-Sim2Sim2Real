"""Unit and MuJoCo Sim2Sim end-to-end tests for self-contained ClimbSkill."""
from __future__ import annotations

import os
from pathlib import Path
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
    HOME_ARM,
    HOME_LEGS,
    LEG_KD,
    LEG_KP,
    NUM_OBS,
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

    def test_depth_processor_and_skill_step_reset(self):
        proc = DepthProcessor()
        raw = np.full((CAMERA_RAW_H, CAMERA_RAW_W), 1.75, dtype=np.float32)
        d = proc.preprocess(raw, is_zplane=False)
        self.assertEqual(d.shape, (CAMERA_OUT_H, CAMERA_OUT_W))
        self.assertAlmostEqual(float(np.mean(d)), 0.0, places=3)

        skill = ClimbSkill()
        state = ClimbState(
            roll=0.0,
            pitch=0.0,
            ang_vel_b=np.zeros(3, dtype=np.float32),
            leg_pos=HOME_LEGS.copy(),
            leg_vel=np.zeros(12, dtype=np.float32),
            foot_contact=np.ones(4, dtype=bool),
        )
        leg1, arm1, info1 = skill.step(state, raw, depth_is_zplane=False)
        self.assertEqual(leg1.shape, (12,))
        np.testing.assert_allclose(arm1, HOME_ARM, atol=1e-7)
        self.assertTrue(info1["depth_updated"])

        # Reset must reproduce identical deterministic first step
        skill.reset()
        leg2, arm2, _ = skill.step(state, raw, depth_is_zplane=False)
        np.testing.assert_allclose(leg1, leg2, atol=1e-6)
        np.testing.assert_allclose(arm2, HOME_ARM, atol=1e-7)

    def test_mujoco_sim2sim_angled_14cm_and_steep_18cm(self):
        os.environ.setdefault("MUJOCO_GL", "egl")
        res14 = run_episode(num_steps=6, step_height=0.14, start_yaw_deg=15.0, seconds=13.0)
        self.assertFalse(res14["fell"], f"14cm angled fell: {res14}")
        self.assertTrue(res14["topped_and_stopped"], f"14cm angled failed: {res14}")
        self.assertLess(abs(res14["final_yaw_deg"]), 15.0)
        self.assertLess(res14["max_arm_err_rad"], 0.15)

        res18 = run_episode(num_steps=6, step_height=0.18, start_yaw_deg=0.0, seconds=13.0)
        self.assertFalse(res18["fell"], f"18cm steep fell: {res18}")
        self.assertTrue(res18["topped_and_stopped"], f"18cm steep failed: {res18}")
        self.assertLess(abs(res18["final_yaw_deg"]), 15.0)


if __name__ == "__main__":
    unittest.main()
