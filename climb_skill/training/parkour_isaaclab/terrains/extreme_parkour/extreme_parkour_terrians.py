
from __future__ import annotations

import math
import numpy as np
import random
import scipy.interpolate as interpolate
from typing import TYPE_CHECKING
from ..utils import parkour_field_to_mesh
if TYPE_CHECKING:
    from . import extreme_parkour_terrains_cfg

"""
Reference from https://arxiv.org/pdf/2309.14341
"""

def padding_height_field_raw(
    height_field_raw:np.ndarray, 
    cfg:extreme_parkour_terrains_cfg.ExtremeParkourRoughTerrainCfg
    )->np.ndarray:
    pad_width = int(cfg.pad_width // cfg.horizontal_scale)
    pad_height = int(cfg.pad_height // cfg.vertical_scale)
    height_field_raw[:, :pad_width] = pad_height
    height_field_raw[:, -pad_width:] = pad_height
    height_field_raw[:pad_width, :] = pad_height
    height_field_raw[-pad_width:, :] = pad_height
    height_field_raw = np.rint(height_field_raw).astype(np.int16)
    return height_field_raw

def random_uniform_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourRoughTerrainCfg,
    height_field_raw: np.ndarray,
    ):
    if cfg.downsampled_scale is None:
        cfg.downsampled_scale = cfg.horizontal_scale

    width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
    length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
    # # -- downsampled scale
    width_downsampled = int(cfg.size[0] / cfg.downsampled_scale)
    length_downsampled = int(cfg.size[1] / cfg.downsampled_scale)
    # -- height
    max_height = (cfg.noise_range[1] - cfg.noise_range[0]) * difficulty + cfg.noise_range[0]
    height_min = int(-cfg.noise_range[0] / cfg.vertical_scale)
    height_max = int(max_height / cfg.vertical_scale)
    height_step = int(cfg.noise_step / cfg.vertical_scale)

    # create range of heights possible
    height_range = np.arange(height_min, height_max + height_step, height_step)
    # sample heights randomly from the range along a grid
    height_field_downsampled = np.random.choice(height_range, size=(width_downsampled, length_downsampled))
    # create interpolation function for the sampled heights
    x = np.linspace(0, cfg.size[0] * cfg.horizontal_scale, width_downsampled)
    y = np.linspace(0, cfg.size[1] * cfg.horizontal_scale, length_downsampled)
    func = interpolate.RectBivariateSpline(x, y, height_field_downsampled)
    # interpolate the sampled heights to obtain the height field
    x_upsampled = np.linspace(0, cfg.size[0] * cfg.horizontal_scale, width_pixels)
    y_upsampled = np.linspace(0, cfg.size[1] * cfg.horizontal_scale, length_pixels)
    z_upsampled = func(x_upsampled, y_upsampled)
    # round off the interpolated heights to the nearest vertical step
    z_upsampled = np.rint(z_upsampled).astype(np.int16)
    height_field_raw += z_upsampled 
    return height_field_raw 

@parkour_field_to_mesh
def parkour_gap_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourGapTerrainCfg,
    num_goals: int, 
    )->tuple[np.ndarray, np.ndarray, np.ndarray]:
        width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
        length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
        height_field_raw = np.zeros((width_pixels, length_pixels))
        mid_y = length_pixels // 2  # length is actually y width
        gap_size = eval(cfg.gap_size,{"difficulty":difficulty})
        gap_size = round(gap_size / cfg.horizontal_scale)

        dis_x_min = round(cfg.x_range[0] / cfg.horizontal_scale) + gap_size
        dis_x_max = round(cfg.x_range[1] / cfg.horizontal_scale) + gap_size

        dis_y_min = round(cfg.y_range[0] / cfg.horizontal_scale)
        dis_y_max = round(cfg.y_range[1] / cfg.horizontal_scale)

        platform_len = round(cfg.platform_len / cfg.horizontal_scale)
        platform_height = round(cfg.platform_height / cfg.vertical_scale)
        height_field_raw[0:platform_len, :] = platform_height

        gap_depth = -round(np.random.uniform(cfg.gap_depth[0], cfg.gap_depth[1]) / cfg.vertical_scale)
        half_valid_width = round(np.random.uniform(cfg.half_valid_width[0], cfg.half_valid_width[1]) / cfg.horizontal_scale)
        goals = np.zeros((num_goals, 2))
        goal_heights = np.ones((num_goals)) * platform_height
        goals[0] = [platform_len - 1, mid_y]
        dis_x = platform_len
        last_dis_x = dis_x
        for i in range(num_goals - 2):
            rand_x = np.random.randint(dis_x_min, dis_x_max)
            dis_x += rand_x
            rand_y = np.random.randint(dis_y_min, dis_y_max)
            if not cfg.apply_flat:
                height_field_raw[dis_x-gap_size//2 : dis_x+gap_size//2, :] = gap_depth

            height_field_raw[last_dis_x:dis_x, :mid_y+rand_y-half_valid_width] = gap_depth
            height_field_raw[last_dis_x:dis_x, mid_y+rand_y+half_valid_width:] = gap_depth
            
            last_dis_x = dis_x
            goals[i+1] = [dis_x-rand_x//2, mid_y + rand_y]
        final_dis_x = dis_x + np.random.randint(dis_x_min, dis_x_max)

        if final_dis_x > width_pixels:
            final_dis_x = width_pixels - 0.5 // cfg.horizontal_scale
        goals[-1] = [final_dis_x, mid_y]
        height_field_raw = padding_height_field_raw(height_field_raw,cfg)
        if cfg.apply_roughness:
            height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)
        return height_field_raw, goals * cfg.horizontal_scale, goal_heights * cfg.vertical_scale

@parkour_field_to_mesh
def parkour_hurdle_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourHurdleTerrainCfg,
    num_goals: int, 
    )->tuple[np.ndarray, np.ndarray, np.ndarray]:
        
        stone_len = eval(cfg.stone_len, {"difficulty": difficulty})
        stone_len = round(stone_len / cfg.horizontal_scale)

        width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
        length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
        height_field_raw = np.zeros((width_pixels, length_pixels))

        mid_y = length_pixels // 2  # length is actually y width
        dis_x_min = round(cfg.x_range[0] / cfg.horizontal_scale)
        dis_x_max = round(cfg.x_range[1] / cfg.horizontal_scale) 
        dis_y_min = round(cfg.y_range[0] / cfg.horizontal_scale)
        dis_y_max = round(cfg.y_range[1] / cfg.horizontal_scale)

        half_valid_width = round(np.random.uniform(cfg.half_valid_width[0], cfg.half_valid_width[1]) / cfg.horizontal_scale)
        hurdle_height_range = eval(cfg.hurdle_height_range, {"difficulty": difficulty})
        hurdle_height_max = round(hurdle_height_range[1] / cfg.vertical_scale)
        hurdle_height_min = round(hurdle_height_range[0] / cfg.vertical_scale)

        platform_len = round(cfg.platform_len / cfg.horizontal_scale)
        platform_height = round(cfg.platform_height / cfg.vertical_scale)
        height_field_raw[0:platform_len, :] = platform_height
        dis_x = platform_len
        goals = np.zeros((num_goals, 2))
        goal_heights = np.ones((num_goals)) * platform_height

        goals[0] = [platform_len - 1, mid_y]

        for i in range(num_goals-2):
            rand_x = np.random.randint(dis_x_min, dis_x_max)
            rand_y = np.random.randint(dis_y_min, dis_y_max)
            dis_x += rand_x
            if not cfg.apply_flat:
                height_field_raw[dis_x-stone_len//2:dis_x+stone_len//2, ] = np.random.randint(hurdle_height_min, hurdle_height_max)
                height_field_raw[dis_x-stone_len//2:dis_x+stone_len//2, :mid_y+rand_y-half_valid_width] = 0
                height_field_raw[dis_x-stone_len//2:dis_x+stone_len//2, mid_y+rand_y+half_valid_width:] = 0
            goals[i+1] = [dis_x-rand_x//2, mid_y + rand_y]
        final_dis_x = dis_x + np.random.randint(dis_x_min, dis_x_max)

        if final_dis_x > width_pixels:
            final_dis_x = width_pixels - 0.5 // cfg.horizontal_scale
        goals[-1] = [final_dis_x, mid_y]
        height_field_raw = padding_height_field_raw(height_field_raw,cfg)
        if cfg.apply_roughness:
            height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)
        return height_field_raw, goals * cfg.horizontal_scale, goal_heights * cfg.vertical_scale


@parkour_field_to_mesh
def parkour_step_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourStepTerrainCfg,
    num_goals: int, 
    )->tuple[np.ndarray, np.ndarray, np.ndarray]:
        step_height = eval(cfg.step_height,{'difficulty':difficulty} )
        width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
        length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
        height_field_raw = np.zeros((width_pixels, length_pixels))

        mid_y = length_pixels // 2  # length is actually y width
        dis_x_min = round(cfg.x_range[0] / cfg.horizontal_scale)
        dis_x_max = round(cfg.x_range[1] / cfg.horizontal_scale) 
        dis_y_min = round(cfg.y_range[0] / cfg.horizontal_scale)
        dis_y_max = round(cfg.y_range[1] / cfg.horizontal_scale)

        step_height = round(step_height / cfg.vertical_scale)

        half_valid_width = round(np.random.uniform(cfg.half_valid_width[0], cfg.half_valid_width[1]) / cfg.horizontal_scale)

        platform_len = round(cfg.platform_len / cfg.horizontal_scale)
        platform_height = round(cfg.platform_height / cfg.vertical_scale)
        height_field_raw[0:platform_len, :] = platform_height

        dis_x = platform_len
        last_dis_x = dis_x
        stair_height = 0
        goals = np.zeros((num_goals, 2))
        goals[0] = [platform_len - round(1 / cfg.horizontal_scale), mid_y]
        goal_heights = np.ones((num_goals)) * platform_height

        num_stones = num_goals - 2
        for i in range(num_stones):
            rand_x = np.random.randint(dis_x_min, dis_x_max)
            rand_y = np.random.randint(dis_y_min, dis_y_max)
            if i < num_stones // 2:
                stair_height += step_height
            elif i > num_stones // 2:
                stair_height -= step_height
            height_field_raw[dis_x:dis_x+rand_x, ] = stair_height
            dis_x += rand_x
            height_field_raw[last_dis_x:dis_x, :mid_y+rand_y-half_valid_width] = 0
            height_field_raw[last_dis_x:dis_x, mid_y+rand_y+half_valid_width:] = 0
            
            last_dis_x = dis_x
            goals[i+1] = [dis_x-rand_x//2, mid_y+rand_y]
            goal_heights[i+1] = stair_height
        final_dis_x = dis_x + np.random.randint(dis_x_min, dis_x_max)
        # import ipdb; ipdb.set_trace()
        if final_dis_x > width_pixels:
            final_dis_x = width_pixels - 0.5 // cfg.horizontal_scale
        goals[-1] = [final_dis_x, mid_y]
        height_field_raw = padding_height_field_raw(height_field_raw,cfg)
        if cfg.apply_roughness:
            height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)
        return height_field_raw, goals * cfg.horizontal_scale, goal_heights 

@parkour_field_to_mesh
def parkour_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourTerrainCfg,
    num_goals: int, 
    )->tuple[np.ndarray, np.ndarray, np.ndarray]:
        width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
        length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
        height_field_raw = np.zeros((width_pixels, length_pixels))
        height_field_raw[:] = -round(np.random.uniform(cfg.pit_depth[0], cfg.pit_depth[1]) / cfg.vertical_scale)
        mid_y = length_pixels // 2  # length is actually y width
        stone_len = eval(cfg.stone_len, {"difficulty": difficulty})
        stone_len = np.random.uniform(*stone_len)
        stone_len = 2 * round(stone_len / 2.0, 1)
        stone_len = round(stone_len / cfg.horizontal_scale)
        x_range = eval(cfg.x_range, {"difficulty": difficulty})
        y_range = eval(cfg.y_range, {"difficulty": difficulty})
        dis_x_min = stone_len + round(x_range[0] / cfg.horizontal_scale)
        dis_x_max = stone_len + round(x_range[1] / cfg.horizontal_scale)
        dis_y_min = round(y_range[0] / cfg.horizontal_scale)
        dis_y_max = round(y_range[1] / cfg.horizontal_scale)

        platform_len = round(cfg.platform_len / cfg.horizontal_scale)
        platform_height = round(cfg.platform_height / cfg.vertical_scale)
        height_field_raw[0:platform_len, :] = platform_height
        
        stone_width = round(cfg.stone_width / cfg.horizontal_scale)
        last_stone_len = round(cfg.last_stone_len / cfg.horizontal_scale)

        incline_height = eval(cfg.incline_height, {"difficulty": difficulty})
        last_incline_height = eval(cfg.last_incline_height, {"difficulty": difficulty, "incline_height":incline_height})
        last_incline_height = round(last_incline_height / cfg.vertical_scale)
        incline_height = round(incline_height / cfg.vertical_scale)

        dis_x = platform_len - np.random.randint(dis_x_min, dis_x_max) + stone_len // 2
        goals = np.zeros((num_goals, 2))
        goal_heights = np.ones((num_goals)) * platform_height
        goals[0] = [platform_len -  stone_len // 2, mid_y]
        left_right_flag = np.random.randint(0, 2)
        dis_z = 0
        num_stones = num_goals - 2
        for i in range(num_stones):
            dis_x += np.random.randint(dis_x_min, dis_x_max)
            pos_neg = round(2*(left_right_flag - 0.5))
            dis_y = mid_y + pos_neg * np.random.randint(dis_y_min, dis_y_max)
            if i == num_stones - 1:
                dis_x += last_stone_len // 4
                heights = np.tile(np.linspace(-last_incline_height, last_incline_height, stone_width), (last_stone_len, 1)) * pos_neg
                height_field_raw[dis_x-last_stone_len//2:dis_x+last_stone_len//2, dis_y-stone_width//2: dis_y+stone_width//2] = heights.astype(int) + dis_z
            else:
                heights = np.tile(np.linspace(-incline_height, incline_height, stone_width), (stone_len, 1)) * pos_neg
                height_field_raw[dis_x-stone_len//2:dis_x+stone_len//2, dis_y-stone_width//2: dis_y+stone_width//2] = heights.astype(int) + dis_z
            
            goals[i+1] = [dis_x, dis_y]
            goal_heights[i+1] = np.mean(heights.astype(int))

            left_right_flag = 1 - left_right_flag
        final_dis_x = dis_x + 2*np.random.randint(dis_x_min, dis_x_max)
        final_platform_start = dis_x + last_stone_len // 2 + round(0.05 // cfg.horizontal_scale)
        height_field_raw[final_platform_start:, :] = platform_height
        goals[-1] = [final_dis_x, mid_y]
        height_field_raw = padding_height_field_raw(height_field_raw,cfg)
        if cfg.apply_roughness:
            height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)
        
        return height_field_raw, goals * cfg.horizontal_scale, goal_heights * cfg.vertical_scale




@parkour_field_to_mesh
def parkour_demo_terrain(
    difficulty: float, 
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourDemoTerrainCfg,
    num_goals: int, 
    )->tuple[np.ndarray, np.ndarray, np.ndarray]:
    goals = np.zeros((num_goals, 2))
    width_pixels = int(cfg.size[0] / cfg.horizontal_scale)
    length_pixels = int(cfg.size[1] / cfg.horizontal_scale)
    mid_y = length_pixels // 2  # length is actually y width

    height_field_raw = np.zeros((width_pixels, length_pixels))
    goal_heights = np.ones((num_goals)) * round(cfg.platform_height / cfg.vertical_scale)
    platform_length = round(2 / cfg.horizontal_scale)
    hurdle_depth = round(np.random.uniform(0.35, 0.4) / cfg.horizontal_scale)
    hurdle_height = round(np.random.uniform(0.3, 0.36) / cfg.vertical_scale)
    hurdle_width = round(np.random.uniform(1, 1.2) / cfg.horizontal_scale)
    goals[0] = [platform_length + hurdle_depth/2, mid_y]
    height_field_raw[platform_length:platform_length+hurdle_depth, round(mid_y-hurdle_width/2):round(mid_y+hurdle_width/2)] = hurdle_height

    platform_length += round(np.random.uniform(1.5, 2.5) / cfg.horizontal_scale)
    first_step_depth = round(np.random.uniform(0.45, 0.8) / cfg.horizontal_scale)
    first_step_height = round(np.random.uniform(0.35, 0.45) / cfg.vertical_scale)
    first_step_width = round(np.random.uniform(1, 1.2) / cfg.horizontal_scale)
    goals[1] = [platform_length+first_step_depth/2, mid_y]
    height_field_raw[platform_length:platform_length+first_step_depth, round(mid_y-first_step_width/2):round(mid_y+first_step_width/2)] = first_step_height
    goal_heights[1] = first_step_height

    platform_length += first_step_depth
    second_step_depth = round(np.random.uniform(0.45, 0.8) / cfg.horizontal_scale)
    second_step_height = first_step_height
    second_step_width = first_step_width
    goals[2] = [platform_length+second_step_depth/2, mid_y]
    height_field_raw[platform_length:platform_length+second_step_depth, round(mid_y-second_step_width/2):round(mid_y+second_step_width/2)] = second_step_height
    goal_heights[2] = second_step_height

    # gap
    platform_length += second_step_depth
    gap_size = round(np.random.uniform(0.5, 0.8) / cfg.horizontal_scale)
    
    # step down
    platform_length += gap_size
    third_step_depth = round(np.random.uniform(0.25, 0.6) / cfg.horizontal_scale)
    third_step_height = first_step_height
    third_step_width = round(np.random.uniform(1, 1.2) / cfg.horizontal_scale)
    goals[3] = [platform_length+third_step_depth/2, mid_y]
    height_field_raw[platform_length:platform_length+third_step_depth, round(mid_y-third_step_width/2):round(mid_y+third_step_width/2)] = third_step_height
    goal_heights[3] = third_step_height
    
    platform_length += third_step_depth
    forth_step_depth = round(np.random.uniform(0.25, 0.6) / cfg.horizontal_scale)
    forth_step_height = first_step_height
    forth_step_width = third_step_width
    goals[4] = [platform_length+forth_step_depth/2, mid_y]
    height_field_raw[platform_length:platform_length+forth_step_depth, round(mid_y-forth_step_width/2):round(mid_y+forth_step_width/2)] = forth_step_height
    goal_heights[4] = forth_step_height
    
    # parkour
    platform_length += forth_step_depth
    gap_size = round(np.random.uniform(0.1, 0.4) / cfg.horizontal_scale)
    platform_length += gap_size
    
    left_y = mid_y + round(np.random.uniform(0.15, 0.3) / cfg.horizontal_scale)
    right_y = mid_y - round(np.random.uniform(0.15, 0.3) / cfg.horizontal_scale)
    
    slope_height = round(np.random.uniform(0.15, 0.22) / cfg.vertical_scale)
    slope_depth = round(np.random.uniform(0.75, 0.85) / cfg.horizontal_scale)
    slope_width = round(1.0 / cfg.horizontal_scale)
    
    platform_height = slope_height + np.random.randint(0, 0.2 / cfg.vertical_scale)

    goals[5] = [platform_length+slope_depth/2, left_y]
    heights = np.tile(np.linspace(-slope_height, slope_height, slope_width), (slope_depth, 1)) * 1
    height_field_raw[platform_length:platform_length+slope_depth, left_y-slope_width//2: left_y+slope_width//2] = heights.astype(int) + platform_height
    goal_heights[5] = np.mean(heights.astype(int) + platform_height)
    
    platform_length += slope_depth + gap_size
    goals[6] = [platform_length+slope_depth/2, right_y]
    heights = np.tile(np.linspace(-slope_height, slope_height, slope_width), (slope_depth, 1)) * -1
    height_field_raw[platform_length:platform_length+slope_depth, right_y-slope_width//2: right_y+slope_width//2] = heights.astype(int) + platform_height
    goal_heights[6] = np.mean(heights.astype(int) + platform_height)
    
    platform_length += slope_depth + gap_size + round(0.4 / cfg.horizontal_scale)
    goals[-1] = [platform_length, left_y]

    height_field_raw = padding_height_field_raw(height_field_raw,cfg)
    if cfg.apply_roughness:
        height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)
    
    return height_field_raw, goals * cfg.horizontal_scale, goal_heights * cfg.vertical_scale


@parkour_field_to_mesh
def parkour_stairs_terrain(
    difficulty: float,
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourStairsTerrainCfg,
    num_goals: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Generate a pure ascending staircase with a flat approach zone and a flat top landing platform."""
    width_pixels = round(cfg.size[0] / cfg.horizontal_scale)
    length_pixels = round(cfg.size[1] / cfg.horizontal_scale)
    height_field_raw = np.zeros((width_pixels, length_pixels), dtype=np.int16)
    mid_y = length_pixels // 2

    step_height_m = float(eval(cfg.step_height, {"difficulty": difficulty}))
    step_height_px = max(1, round(step_height_m / cfg.vertical_scale))
    step_depth_m = float(np.random.uniform(cfg.step_depth_range[0], cfg.step_depth_range[1]))
    step_depth_px = max(2, round(step_depth_m / cfg.horizontal_scale))
    num_steps = int(np.random.randint(cfg.num_steps_range[0], cfg.num_steps_range[1] + 1))

    approach_len_px = max(10, round(cfg.platform_len / cfg.horizontal_scale))
    platform_height_px = round(cfg.platform_height / cfg.vertical_scale)
    height_field_raw[:approach_len_px, :] = platform_height_px

    half_valid_width_px = round(np.random.uniform(cfg.half_valid_width[0], cfg.half_valid_width[1]) / cfg.horizontal_scale)
    half_valid_width_px = min(half_valid_width_px, max(4, length_pixels // 2 - 2))
    y_offset_px = round(np.random.uniform(cfg.y_range[0], cfg.y_range[1]) / cfg.horizontal_scale)
    min_center_y = half_valid_width_px + 2
    max_center_y = max(min_center_y, length_pixels - half_valid_width_px - 2)
    stair_center_y = int(np.clip(mid_y + y_offset_px, min_center_y, max_center_y))
    y_lo = max(0, stair_center_y - half_valid_width_px)
    y_hi = min(length_pixels, stair_center_y + half_valid_width_px)

    cur_x = approach_len_px
    max_stair_x = width_pixels - max(10, round(2.5 / cfg.horizontal_scale))
    actual_steps = 0
    for k in range(num_steps):
        if cur_x + step_depth_px > max_stair_x:
            break
        x0 = cur_x
        x1 = cur_x + step_depth_px
        height_field_raw[x0:x1, y_lo:y_hi] = platform_height_px + (k + 1) * step_height_px
        cur_x = x1
        actual_steps += 1

    stair_end_x = cur_x
    top_height_px = platform_height_px + actual_steps * step_height_px
    height_field_raw[stair_end_x:, :] = top_height_px

    if cfg.apply_roughness:
        height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)

    goals = np.zeros((num_goals, 2), dtype=np.float32)
    goal_heights = np.ones((num_goals,), dtype=np.int16) * platform_height_px

    entry_offset_px = round(0.35 / cfg.horizontal_scale)
    goals[0] = [max(2, approach_len_px - entry_offset_px), stair_center_y]
    goal_heights[0] = platform_height_px

    num_mid_goals = max(1, num_goals - 3)
    mid_xs = np.linspace(
        approach_len_px + 0.5 * step_depth_px,
        max(approach_len_px + 0.5 * step_depth_px, stair_end_x - 0.5 * step_depth_px),
        num_mid_goals,
    )
    for idx, gx in enumerate(mid_xs):
        gx_i = int(np.clip(round(gx), 0, width_pixels - 1))
        goals[idx + 1] = [gx, stair_center_y]
        goal_heights[idx + 1] = height_field_raw[gx_i, stair_center_y]

    top_goal_1_x = min(width_pixels - 4, stair_end_x + round(0.55 / cfg.horizontal_scale))
    top_goal_2_x = min(width_pixels - 2, stair_end_x + round(1.35 / cfg.horizontal_scale))
    goals[num_goals - 2] = [top_goal_1_x, stair_center_y]
    goal_heights[num_goals - 2] = top_height_px
    goals[num_goals - 1] = [top_goal_2_x, stair_center_y]
    goal_heights[num_goals - 1] = top_height_px

    return height_field_raw, goals * cfg.horizontal_scale, goal_heights


@parkour_field_to_mesh
def parkour_general_climb_terrain(
    difficulty: float,
    cfg: extreme_parkour_terrains_cfg.ExtremeParkourGeneralClimbTerrainCfg,
    num_goals: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Generate unified ascending climb terrains: single tall ledges, multi-level long platforms, or stairs.

    Supports narrow-to-wide widths (e.g. 0.50 m - 4.0 m) and finite-length boxes or open top landings
    (1.0 m - 4.0 m), returning exact geometric metadata for width-adaptive steering and top-platform stopping.
    """
    h = float(cfg.horizontal_scale)
    v = float(cfg.vertical_scale)
    width_pixels = round(cfg.size[0] / h)
    length_pixels = round(cfg.size[1] / h)
    height_field_raw = np.zeros((width_pixels, length_pixels), dtype=np.int16)
    mid_y = length_pixels // 2

    step_height_m = float(eval(cfg.step_height, {"difficulty": difficulty}))
    step_height_px = max(1, round(step_height_m / v))
    num_steps = int(np.random.randint(cfg.num_steps_range[0], cfg.num_steps_range[1] + 1))

    approach_len_px = max(12, round(cfg.platform_len / h))
    platform_height_px = round(cfg.platform_height / v)
    height_field_raw[:approach_len_px, :] = platform_height_px

    # Sample narrow vs wide platforms with configurable balance so narrow boxes are well represented.
    if np.random.rand() < float(cfg.narrow_prob):
        target_width_m = float(np.random.uniform(cfg.narrow_width_range[0], cfg.narrow_width_range[1]))
    else:
        target_width_m = float(np.random.uniform(cfg.wide_width_range[0], cfg.wide_width_range[1]))

    # After vertical-wall vertex shift, width_px elevated cells yield (width_px - 1) * h physical flat top width.
    width_px = max(4, math.ceil(target_width_m / h) + 1)
    y_margin_px = max(3, round(0.40 / h))
    max_width_px = max(6, length_pixels - 2 * y_margin_px)
    width_px = min(width_px, max_width_px)

    half_px = width_px // 2
    y_offset_px = round(np.random.uniform(cfg.y_range[0], cfg.y_range[1]) / h)
    min_y_lo = y_margin_px
    max_y_lo = max(min_y_lo, length_pixels - y_margin_px - width_px)
    y_lo = int(np.clip(mid_y - half_px + y_offset_px, min_y_lo, max_y_lo))
    y_hi = y_lo + width_px
    center_y_m = 0.5 * (y_lo + (y_hi - 1)) * h
    actual_half_width_m = 0.5 * (width_px - 1) * h

    min_top_px = max(4, math.ceil(cfg.top_len_range[0] / h) + 1)
    back_margin_px = max(4, round(0.50 / h))
    max_inter_x = width_pixels - min_top_px - back_margin_px

    # Build intermediate steps (for num_steps >= 2; skipped for single-step boxes/ledges).
    cur_x = approach_len_px
    inter_steps = 0
    for k in range(max(0, num_steps - 1)):
        step_depth_m = float(np.random.uniform(cfg.step_depth_range[0], cfg.step_depth_range[1]))
        step_depth_px = max(2, round(step_depth_m / h))
        if cur_x + step_depth_px > max_inter_x:
            break
        x0 = cur_x
        x1 = cur_x + step_depth_px
        height_field_raw[x0:x1, y_lo:y_hi] = platform_height_px + (k + 1) * step_height_px
        cur_x = x1
        inter_steps += 1

    # Build final top platform (height reaches top_height_px at last_riser_px).
    last_riser_px = cur_x
    top_height_px = platform_height_px + (inter_steps + 1) * step_height_px

    top_min_m = float(cfg.top_len_range[0])
    top_max_m = float(cfg.top_len_range[1])
    split_m = min(max(top_min_m + 0.1, 2.2), top_max_m)
    if np.random.rand() < 0.55:
        top_len_m = float(np.random.uniform(top_min_m, split_m))
    else:
        top_len_m = float(np.random.uniform(split_m, top_max_m))
    top_len_px = max(min_top_px, math.ceil(top_len_m / h) + 1)

    open_top = bool(cfg.allow_open_top_landing) and (np.random.rand() < 0.35)
    if open_top:
        top_x1 = width_pixels
        if bool(cfg.allow_wider_top_landing) and (np.random.rand() < 0.5):
            extra_px = round(np.random.uniform(0.6, 1.5) / h)
            y_top_lo = max(0, y_lo - extra_px)
            y_top_hi = min(length_pixels, y_hi + extra_px)
        else:
            y_top_lo, y_top_hi = y_lo, y_hi
    else:
        top_x1 = min(width_pixels - back_margin_px, last_riser_px + top_len_px)
        top_x1 = max(top_x1, min(width_pixels - 2, last_riser_px + min_top_px))
        y_top_lo, y_top_hi = y_lo, y_hi

    height_field_raw[last_riser_px:top_x1, y_top_lo:y_top_hi] = top_height_px

    if cfg.apply_roughness:
        height_field_raw = random_uniform_terrain(difficulty, cfg, height_field_raw)

    first_riser_x_m = approach_len_px * h
    last_riser_x_m = last_riser_px * h
    top_end_x_m = (top_x1 - 1) * h
    top_len_actual_m = max(0.8, top_end_x_m - last_riser_x_m)
    stop_x_m = last_riser_x_m + min(0.75, max(0.48, 0.50 * top_len_actual_m))

    goals = np.zeros((num_goals, 2), dtype=np.float32)
    goal_heights = np.ones((num_goals,), dtype=np.int16) * platform_height_px

    goals[0] = [max(0.25, first_riser_x_m - 0.35), center_y_m]
    goal_heights[0] = platform_height_px

    num_mid_goals = max(1, num_goals - 3)
    if inter_steps == 0:
        mid_start = first_riser_x_m + 0.08
        mid_end = last_riser_x_m + min(0.34, 0.34 * top_len_actual_m)
    else:
        mid_start = first_riser_x_m + 0.15
        mid_end = last_riser_x_m + 0.10
    mid_xs = np.linspace(mid_start, max(mid_start + 0.05, mid_end), num_mid_goals)
    gy_i = int(np.clip(round(center_y_m / h), 0, length_pixels - 1))
    for idx, gx_m in enumerate(mid_xs):
        gx_i = int(np.clip(round(gx_m / h), 0, width_pixels - 1))
        goals[idx + 1] = [gx_m, center_y_m]
        goal_heights[idx + 1] = height_field_raw[gx_i, gy_i]

    top_entry_x_m = last_riser_x_m + min(0.42, 0.40 * top_len_actual_m)
    goals[num_goals - 2] = [top_entry_x_m, center_y_m]
    goal_heights[num_goals - 2] = top_height_px
    goals[num_goals - 1] = [stop_x_m, center_y_m]
    goal_heights[num_goals - 1] = top_height_px

    # Metadata channels: [has_meta, first_riser_x, last_riser_x, top_end_x, center_y, half_width, stop_x]
    terrain_meta = np.array(
        [1.0, first_riser_x_m, last_riser_x_m, top_end_x_m, center_y_m, actual_half_width_m, stop_x_m],
        dtype=np.float32,
    )
    return height_field_raw, goals, goal_heights, terrain_meta


