"""Offline + MuJoCo unit tests for 3-direction PushSkill (forward, orbit left/right, face-forward left/right)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("MUJOCO_GL", "egl")

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from sim.mujoco_push import run_episode  # noqa: E402


class TestPushSkill(unittest.TestCase):
    def test_orbit_three_directions_zero_collision(self):
        for direction in ("forward", "left", "right"):
            res = run_episode(direction=direction, side_mode="orbit", seed=42, max_seconds=38.0, randomize_pose=True)
            self.assertTrue(res["success"], f"orbit {direction} failed: {res}")
            self.assertGreaterEqual(res["push_dist_m"], 0.53)
            self.assertLess(abs(res["lateral_drift_m"]), 0.15)
            self.assertEqual(res["self_force_peak_n"], 0.0)
            self.assertEqual(res["forbidden_box_force_peak_n"], 0.0)
            self.assertEqual(res["non_arm_impulse_ns"], 0.0)
            self.assertGreater(res["min_clearances_mm"]["self"], 20.0)

    def test_face_forward_crab_walk_side_push_left_and_right(self):
        for direction in ("left", "right"):
            res = run_episode(
                direction=direction, side_mode="face_forward", seed=42, max_seconds=38.0, randomize_pose=True
            )
            self.assertTrue(res["success"], f"face_forward {direction} failed: {res}")
            self.assertGreaterEqual(res["push_dist_m"], 0.53)
            self.assertEqual(res["self_force_peak_n"], 0.0)
            self.assertEqual(res["non_arm_impulse_ns"], 0.0)
            self.assertGreater(res["min_clearances_mm"]["self"], 20.0)
            self.assertGreater(res["min_body_behind_box_front_m"], 0.03)
            self.assertGreaterEqual(res["min_head_cam_box_px"], 250)

    def test_generalized_randomized_box_sizes_yaws_and_masses(self):
        for direction, seed in (("forward", 100), ("left", 103), ("right", 104)):
            res = run_episode(
                direction=direction, side_mode="face_forward", seed=seed, max_seconds=38.0, randomize_domain=True
            )
            self.assertTrue(res["success"], f"generalized {direction} seed={seed} failed: {res}")
            self.assertGreaterEqual(res["push_dist_m"], 0.53)
            self.assertEqual(res["self_force_peak_n"], 0.0)
            self.assertEqual(res["non_arm_impulse_ns"], 0.0)
            self.assertGreater(res["min_body_behind_box_front_m"], 0.03)


if __name__ == "__main__":
    unittest.main()
