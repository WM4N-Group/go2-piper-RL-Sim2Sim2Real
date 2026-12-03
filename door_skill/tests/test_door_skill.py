"""Offline + MuJoCo unit tests for DoorSkill (standard PiPER + frozen go2_piper_hip095)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

os.environ.setdefault("MUJOCO_GL", "egl")

import mujoco
import numpy as np

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from door_skill import (  # noqa: E402
    DEFAULT_DOOR_SCENE_XML,
    DEFAULT_ROBOT_XML,
    GRIPPER_OPEN_M,
    HOME_ARM,
    HOME_LEGS,
    DoorSceneParams,
    Piper6DIK,
    build_door_scene_xml,
    build_standard_gripper_robot_xml,
)
from sim.mujoco_door import run_episode  # noqa: E402


class TestDoorSkill(unittest.TestCase):
    def test_gripper_symmetry_and_home_alignment(self):
        build_standard_gripper_robot_xml(DEFAULT_ROBOT_XML)
        xml = build_door_scene_xml(DEFAULT_DOOR_SCENE_XML, DEFAULT_ROBOT_XML)
        m = mujoco.MjModel.from_xml_path(str(xml))
        d = mujoco.MjData(m)
        j7 = m.joint("joint7").qposadr[0]
        j8 = m.joint("joint8").qposadr[0]
        d.qpos[j7] = GRIPPER_OPEN_M
        d.qpos[j8] = -GRIPPER_OPEN_M
        mujoco.mj_forward(m, d)
        gap = float(np.linalg.norm(d.xpos[m.body("link7").id] - d.xpos[m.body("link8").id]))
        self.assertAlmostEqual(gap, 2.0 * GRIPPER_OPEN_M, places=3)
        np.testing.assert_allclose(HOME_ARM, [0.0, 1.0, -1.2, 0.0, 0.2, 0.0])

    def test_mujoco_door_teacher_full_physical_open_and_traverse(self):
        res = run_episode(seed=42, max_seconds=38.0, scene_params=DoorSceneParams(), randomize_pose=True)
        self.assertTrue(res["success"], res)
        self.assertTrue(res["grasp_ever_valid"])
        self.assertTrue(res["latch_unlocked"])
        self.assertGreater(res["max_door_angle_deg"], 75.0)
        self.assertGreater(res["final_base_pos"][0], 1.35)

    def test_mujoco_generalized_angled_heavy_door(self):
        res = run_episode(seed=100, max_seconds=42.0, randomize_domain=True)
        self.assertTrue(res["success"], res)
        self.assertTrue(res["grasp_ever_valid"])
        self.assertTrue(res["latch_unlocked"])
        self.assertGreater(res["max_door_angle_deg"], 75.0)


if __name__ == "__main__":
    unittest.main()
