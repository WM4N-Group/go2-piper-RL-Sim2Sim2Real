"""Procedural straight staircase builders for MuJoCo XML and Isaac Lab trimesh."""
from __future__ import annotations

from pathlib import Path
import numpy as np


def build_mujoco_stairs_xml(
    out_xml: Path,
    robot_xml: str = "go2_piper_climb.xml",
    stair_start_x: float = 1.2,
    num_steps: int = 6,
    step_height: float = 0.15,
    step_depth: float = 0.30,
    stair_width: float = 3.2,
    top_platform_len: float = 4.5,
    wider_top_extra: float = 1.0,
    friction: float = 1.0,
) -> dict:
    """Write a MuJoCo scene XML with flat approach, ascending stairs/ledges/platforms, and flat top platform."""
    half_w = stair_width * 0.5
    geoms = []
    cur_x = stair_start_x
    # For finite-width ledges/multi-platforms (wider_top_extra == 0), start top_platform
    # directly at the last riser so there is no artificial coplanar box seam on top.
    n_step_boxes = max(0, num_steps - 1) if wider_top_extra == 0.0 else num_steps
    for k in range(n_step_boxes):
        h = (k + 1) * step_height
        cx = cur_x + 0.5 * step_depth
        shade = 0.78 if (k % 2 == 0) else 0.70
        rgba = f"{shade:.2f} {shade:.2f} {shade + 0.02:.2f} 1"
        geoms.append(
            f'    <geom name="stair_step_{k}" type="box" '
            f'pos="{cx:.4f} 0.0 {0.5 * h:.4f}" '
            f'size="{0.5 * step_depth:.4f} {half_w:.4f} {0.5 * h:.4f}" '
            f'rgba="{rgba}" friction="{friction:.2f} 0.005 0.0001" group="0" />'
        )
        cur_x += step_depth

    last_riser_x = stair_start_x + max(0, num_steps - 1) * step_depth
    stair_end_x = cur_x
    top_height = num_steps * step_height
    top_cx = stair_end_x + 0.5 * top_platform_len
    top_end_x = stair_end_x + top_platform_len
    geoms.append(
        f'    <geom name="top_platform" type="box" '
        f'pos="{top_cx:.4f} 0.0 {0.5 * top_height:.4f}" '
        f'size="{0.5 * top_platform_len:.4f} {half_w + wider_top_extra:.4f} {0.5 * top_height:.4f}" '
        f'rgba="0.82 0.83 0.85 1" friction="{friction:.2f} 0.005 0.0001" group="0" />'
    )

    xml = f"""<mujoco model="go2_piper_stairs_scene">
  <include file="{robot_xml}" />

  <statistic center="{stair_start_x + 1.5:.2f} 0.0 {0.5 * top_height + 0.3:.2f}" extent="6.0" />

  <visual>
    <headlight diffuse="0.65 0.65 0.65" ambient="0.35 0.35 0.35" specular="0.1 0.1 0.1" />
    <rgba haze="0.15 0.25 0.35 1" />
    <global azimuth="130" elevation="-22" offwidth="1280" offheight="720" />
    <map znear="0.01" zfar="10.0" />
  </visual>

  <asset>
    <texture type="skybox" builtin="gradient" rgb1="0.45 0.62 0.80" rgb2="0.85 0.88 0.92" width="512" height="3072" />
    <texture type="2d" name="groundplane" builtin="checker" mark="edge" rgb1="0.84 0.85 0.87" rgb2="0.76 0.78 0.80" markrgb="0.6 0.6 0.6" width="300" height="300" />
    <material name="groundplane" texture="groundplane" texuniform="true" texrepeat="2 2" reflectance="0.05" />
  </asset>

  <worldbody>
    <light pos="{stair_start_x:.2f} -2.0 5.0" dir="0.2 0.3 -1" directional="true" />
    <geom name="floor" size="0 0 0.05" type="plane" material="groundplane" friction="{friction:.2f} 0.005 0.0001" group="0" />
{chr(10).join(geoms)}
  </worldbody>
</mujoco>
"""
    out_xml.parent.mkdir(parents=True, exist_ok=True)
    out_xml.write_text(xml)
    return dict(
        scene_xml=str(out_xml),
        stair_start_x=stair_start_x,
        last_riser_x=last_riser_x,
        stair_end_x=stair_end_x,
        top_end_x=top_end_x,
        num_steps=num_steps,
        step_height=step_height,
        step_depth=step_depth,
        stair_width=stair_width,
        wider_top_extra=wider_top_extra,
        top_height=top_height,
    )


def build_isaac_stairs_trimesh(difficulty: float, cfg):
    """Build a crisp trimesh straight staircase for Isaac Lab TerrainImporter."""
    import trimesh

    sx, sy = float(cfg.size[0]), float(cfg.size[1])
    approach_len = float(cfg.approach_len)
    num_steps = int(cfg.num_steps)
    step_height = float(cfg.step_height)
    step_depth = float(cfg.step_depth)
    stair_width = float(cfg.stair_width)
    cy = 0.5 * sy

    meshes = []
    # Flat base ground slab (top surface at z = 0.0)
    floor_h = 0.2
    floor = trimesh.creation.box(extents=(sx, sy, floor_h))
    floor.apply_translation([0.5 * sx, cy, -0.5 * floor_h])
    meshes.append(floor)

    cur_x = approach_len
    for k in range(num_steps):
        h = (k + 1) * step_height
        step = trimesh.creation.box(extents=(step_depth, stair_width, h))
        step.apply_translation([cur_x + 0.5 * step_depth, cy, 0.5 * h])
        meshes.append(step)
        cur_x += step_depth

    stair_end_x = cur_x
    top_height = num_steps * step_height
    top_len = max(1.0, sx - stair_end_x)
    top_box = trimesh.creation.box(extents=(top_len, sy, top_height))
    top_box.apply_translation([stair_end_x + 0.5 * top_len, cy, 0.5 * top_height])
    meshes.append(top_box)

    origin = np.array([approach_len - float(cfg.start_dist), cy, 0.0], dtype=np.float32)
    return meshes, origin
