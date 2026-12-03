"""Geometry-distance collision guard for push_skill (clearance_v2 anti-self-collision audit)."""
from __future__ import annotations

import mujoco
import numpy as np

from . import contract as C


class BoxCollisionGuard:
    """Monitors self-collision, body-box, protected-arm-box, and arm-floor clearances independently of bitmasks."""

    def __init__(self, model: mujoco.MjModel):
        self.model = model
        self.work = mujoco.MjData(model)
        base_id = model.body("base").id
        piper_base_id = model.body("piper_base").id
        self.box_geom = model.geom("box_geom").id
        self.ground_geom = model.geom("ground").id
        self.arm_jids = [model.joint(n).id for n in C.ARMS]
        self.arm_q_adr = np.array([model.jnt_qposadr[j] for j in self.arm_jids], dtype=int)

        def _is_descendant(bid: int, ancestor: int) -> bool:
            while bid > 0:
                if bid == ancestor:
                    return True
                bid = int(model.body_parentid[bid])
            return False

        self.robot_geoms = {
            g for g in range(model.ngeom) if model.geom_contype[g] and _is_descendant(int(model.geom_bodyid[g]), base_id)
        }
        self.arm_geoms = {
            g for g in self.robot_geoms if _is_descendant(int(model.geom_bodyid[g]), piper_base_id)
        }
        self.body_geoms = sorted(self.robot_geoms - self.arm_geoms)
        self.pads = {model.geom("finger_left_pad").id, model.geom("finger_right_pad").id}
        self.protected_arm = sorted(g for g in self.arm_geoms if g not in self.pads)

        arm_list = sorted(self.arm_geoms)
        self.self_pairs = []
        for i in arm_list:
            for j in arm_list + self.body_geoms:
                if i == j or (j in self.arm_geoms and j < i):
                    continue
                if self._tree_distance(int(model.geom_bodyid[i]), int(model.geom_bodyid[j])) > 2:
                    self.self_pairs.append((i, j))

        self.pair_set = {tuple(sorted(p)) for p in self.self_pairs}
        self.categories = {
            "self": self.self_pairs,
            "body_box": [(g, self.box_geom) for g in self.body_geoms],
            "protected_box": [(g, self.box_geom) for g in self.protected_arm],
            "pad_box": [(g, self.box_geom) for g in sorted(self.pads)],
            "arm_floor": [(g, self.ground_geom) for g in arm_list],
        }
        self._pair_arrays = {
            k: np.array(v, dtype=int).reshape(-1, 2) for k, v in self.categories.items()
        }
        self._rbound = np.asarray(model.geom_rbound, dtype=np.float64)
        self.reset()

    def _tree_distance(self, b1: int, b2: int) -> int:
        def ancestors(b: int) -> list[int]:
            out = [b]
            while b > 0:
                b = int(self.model.body_parentid[b])
                out.append(b)
            return out

        a1, a2 = ancestors(b1), ancestors(b2)
        common = set(a1) & set(a2)
        return min(a1.index(x) + a2.index(x) for x in common)

    def reset(self) -> None:
        self.min_clearances = {k: 1.0 for k in self.categories}
        self.self_force_peak_n = 0.0
        self.forbidden_box_force_peak_n = 0.0

    @staticmethod
    def _obb_distance(
        c1: np.ndarray,
        r1: np.ndarray,
        h1: np.ndarray,
        c2: np.ndarray,
        r2: np.ndarray,
        h2: np.ndarray,
    ) -> float:
        """Exact non-negative Euclidean distance between two oriented boxes via alternating projection.

        Works around MuJoCo 3.2.x mj_geomDistance sign bug for separated box-vs-box pairs.
        """
        p1 = c1.copy()
        for _ in range(12):
            p2 = c2 + r2 @ np.clip(r2.T @ (p1 - c2), -h2, h2)
            p1_new = c1 + r1 @ np.clip(r1.T @ (p2 - c1), -h1, h1)
            if float(np.dot(p1_new - p1, p1_new - p1)) < 1e-12:
                p1 = p1_new
                break
            p1 = p1_new
        return float(np.linalg.norm(p1 - p2))

    def front_body_x(self, data: mujoco.MjData) -> float:
        """World-x of the frontmost Go2 chassis/leg collider (strictly excluding arm geoms)."""
        return max(float(data.geom_xpos[g, 0] + self._rbound[g]) for g in self.body_geoms)

    def distances(self, data: mujoco.MjData, limit: float = 0.30) -> dict[str, float]:
        out: dict[str, float] = {}
        xpos = data.geom_xpos
        xmat = data.geom_xmat
        gtype = self.model.geom_type
        gsize = self.model.geom_size
        box_t = int(mujoco.mjtGeom.mjGEOM_BOX)
        rb = self._rbound
        for name, arr in self._pair_arrays.items():
            best = limit
            if len(arr) == 0:
                out[name] = best
                continue
            if name == "arm_floor":
                idxs = range(len(arr))
            else:
                a = arr[:, 0]
                b = arr[:, 1]
                lower = np.linalg.norm(xpos[a] - xpos[b], axis=1) - rb[a] - rb[b]
                idxs = np.flatnonzero(lower < limit)
            for k in idxs:
                g1, g2 = int(arr[k, 0]), int(arr[k, 1])
                if int(gtype[g1]) == box_t and int(gtype[g2]) == box_t:
                    d = self._obb_distance(
                        xpos[g1], xmat[g1].reshape(3, 3), gsize[g1],
                        xpos[g2], xmat[g2].reshape(3, 3), gsize[g2],
                    )
                else:
                    d = float(mujoco.mj_geomDistance(self.model, data, g1, g2, best, None))
                if d < best:
                    best = d
            out[name] = best
        return out

    def configuration_ok(self, qpos_base: np.ndarray, arm_q: np.ndarray, check_box: bool = True) -> bool:
        """Check whether candidate 6-DoF arm configuration satisfies self, floor, and protected-box margins."""
        self.work.qpos[:] = qpos_base
        self.work.qpos[self.arm_q_adr] = arm_q
        mujoco.mj_kinematics(self.model, self.work)
        dists = self.distances(self.work, limit=0.20)
        if dists["self"] < C.SELF_CLEARANCE_MIN_M:
            return False
        if dists["arm_floor"] < C.ARM_FLOOR_MIN_M:
            return False
        if check_box and dists["protected_box"] < 0.010:
            return False
        return True

    def audit_step(self, data: mujoco.MjData) -> dict[str, float]:
        """Update contact force peaks and clearances from live physics step."""
        for ci in range(data.ncon):
            c = data.contact[ci]
            g1, g2 = int(c.geom1), int(c.geom2)
            pair = (min(g1, g2), max(g1, g2))
            if pair in self.pair_set:
                f6 = np.zeros(6, dtype=np.float64)
                mujoco.mj_contactForce(self.model, data, ci, f6)
                self.self_force_peak_n = max(self.self_force_peak_n, max(0.0, float(f6[0])))
            if self.box_geom in (g1, g2):
                other = g2 if g1 == self.box_geom else g1
                if other in self.robot_geoms and other not in self.pads:
                    f6 = np.zeros(6, dtype=np.float64)
                    mujoco.mj_contactForce(self.model, data, ci, f6)
                    self.forbidden_box_force_peak_n = max(
                        self.forbidden_box_force_peak_n, max(0.0, float(f6[0]))
                    )
        self.work.qpos[:] = data.qpos
        mujoco.mj_kinematics(self.model, self.work)
        dists = self.distances(self.work, limit=0.35)
        for k, v in dists.items():
            self.min_clearances[k] = min(self.min_clearances[k], v)
        return dists
