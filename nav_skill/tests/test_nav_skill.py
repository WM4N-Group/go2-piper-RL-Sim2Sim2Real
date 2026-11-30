"""Unit and MuJoCo end-to-end tests for NavSkill (velocity, position world/robot goals, arm lock)."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "sim")]

from nav_skill import (
    DEFAULT_MUJOCO_DIR,
    DEFAULT_POLICY_DIR,
    HOME_ARM,
    HOME_LEGS,
    NavGoalConfig,
    NavSkill,
    NavState,
    PositionGoalController,
)
from mujoco_nav import run_sim


class NavSkillTests(unittest.TestCase):
    def test_onnx_and_jit_backends_match(self):
        s_onnx = NavSkill(backend="onnx")
        s_jit = NavSkill(backend="jit")
        s_onnx.set_velocity(0.3, -0.1, 0.2)
        s_jit.set_velocity(0.3, -0.1, 0.2)
        state = NavState(
            base_pos_w=np.array([0.0, 0.0, 0.30], dtype=np.float32),
            base_yaw=0.0,
            lin_vel_b=np.zeros(3, dtype=np.float32),
            ang_vel_b=np.zeros(3, dtype=np.float32),
            gravity_b=np.array([0.0, 0.0, -1.0], dtype=np.float32),
            leg_pos=HOME_LEGS.copy(),
            leg_vel=np.zeros(12, dtype=np.float32),
            arm_pos=HOME_ARM.copy(),
        )
        for _ in range(10):
            leg_o, arm_o, _ = s_onnx.step(state)
            leg_j, arm_j, _ = s_jit.step(state)
            np.testing.assert_allclose(leg_o, leg_j, atol=1e-4)
            np.testing.assert_allclose(arm_o, HOME_ARM, atol=1e-7)
            np.testing.assert_allclose(arm_j, HOME_ARM, atol=1e-7)

    def test_robot_frame_goal_conversion(self):
        ctrl = PositionGoalController(NavGoalConfig())
        goal_xy, goal_yaw = ctrl.set_goal(
            1.0, 0.5, yaw=0.2, frame="robot", cur_pos=np.array([2.0, -1.0, 0.3]), cur_yaw=math.pi / 2.0
        )
        np.testing.assert_allclose(goal_xy, [1.5, 0.0], atol=1e-6)
        self.assertAlmostEqual(goal_yaw, math.pi / 2.0 + 0.2, places=6)

    def test_mujoco_velocity_interface(self):
        args = argparse.Namespace(
            policy=DEFAULT_POLICY_DIR,
            assets=DEFAULT_MUJOCO_DIR,
            backend="onnx",
            terrain="flat",
            mode="vel",
            vel=[0.30, 0.0, 0.0],
            goal=[0.0, 0.0, 0.0],
            frame="world",
            pos_tol=0.08,
            yaw_tol=0.08,
            seconds=6.0,
            settle=1.0,
            motor_delay=1,
            stop_on_reach=False,
            keyboard=False,
            viewer=False,
            headless=True,
            realtime=False,
            video=None,
        )
        res = run_sim(args)
        self.assertFalse(res["fell"])
        self.assertGreater(res["final_pos_w"][0], 1.0)
        self.assertLess(res["max_arm_err_rad"], 0.05)

    def test_mujoco_position_goal_world_xy_yaw(self):
        args = argparse.Namespace(
            policy=DEFAULT_POLICY_DIR,
            assets=DEFAULT_MUJOCO_DIR,
            backend="onnx",
            terrain="flat",
            mode="pos",
            vel=[0.0, 0.0, 0.0],
            goal=[1.2, 0.4, 0.5],
            frame="world",
            pos_tol=0.08,
            yaw_tol=0.08,
            seconds=18.0,
            settle=1.0,
            motor_delay=1,
            stop_on_reach=True,
            keyboard=False,
            viewer=False,
            headless=True,
            realtime=False,
            video=None,
        )
        res = run_sim(args)
        self.assertFalse(res["fell"])
        self.assertTrue(res["reached"], f"Did not reach goal: {res}")
        self.assertLessEqual(res["pos_err_m"], 0.08)
        self.assertLessEqual(abs(res["yaw_err_rad"]), 0.08)
        self.assertLess(res["max_arm_err_rad"], 0.05)


if __name__ == "__main__":
    unittest.main()
