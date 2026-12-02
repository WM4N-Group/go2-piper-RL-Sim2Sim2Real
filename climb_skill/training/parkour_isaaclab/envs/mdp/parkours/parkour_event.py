
from __future__ import annotations

import torch
from collections.abc import Sequence
from typing import TYPE_CHECKING
import numpy as np 
from isaaclab.assets import Articulation
from isaaclab.markers import VisualizationMarkers
from isaaclab.utils.math import wrap_to_pi
from parkour_isaaclab.managers import ParkourTerm
from parkour_isaaclab.terrains import ParkourTerrainGeneratorCfg, ParkourTerrainImporter, ParkourTerrainGenerator

if TYPE_CHECKING:
    from parkour_isaaclab.envs import ParkourManagerBasedRLEnv
    from .parkour_events_cfg import ParkourEventsCfg


class ParkourEvent(ParkourTerm):
    cfg: ParkourEventsCfg

    def __init__(
        self, 
        cfg: ParkourEventsCfg, 
        env: ParkourManagerBasedRLEnv
        ):
        super().__init__(cfg, env)

        self.episode_length_s = env.cfg.episode_length_s
        self.reach_goal_delay = cfg.reach_goal_delay
        self.num_future_goal_obs = cfg.num_future_goal_obs
        self.next_goal_threshold = cfg.next_goal_threshold
        self.simulation_time = env.step_dt
        self.arrow_num = cfg.arrow_num
        self.env = env 
        self.debug_vis = cfg.debug_vis
               
        self.robot: Articulation = env.scene[cfg.asset_name]
        # -- metrics
        self.metrics["far_from_current_goal"] = torch.zeros(self.num_envs, device='cpu')
        self.metrics["how_far_from_start_point"] = torch.zeros(self.num_envs, device='cpu')
        self.metrics["terrain_levels"] = torch.zeros(self.num_envs, device='cpu')
        self.metrics["current_goal_idx"] = torch.zeros(self.num_envs, device='cpu')
        self.metrics["reached_top_rate"] = torch.zeros(self.num_envs, device='cpu')
        self.metrics["top_dwell_time"] = torch.zeros(self.num_envs, device='cpu')
        self.dis_to_start_pos = torch.zeros(self.num_envs, device=self.device)
        self.terrain: ParkourTerrainImporter = self.env.scene.terrain
        terrain_generator: ParkourTerrainGenerator = self.terrain.terrain_generator_class
        parkour_terrain_cfg :ParkourTerrainGeneratorCfg = self.terrain.cfg.terrain_generator
        self.num_goals = parkour_terrain_cfg.num_goals
        self.env_class = torch.zeros(self.num_envs, device=self.device)
        self.env_origins = self.terrain.env_origins
        self.terrain_type = terrain_generator.terrain_type
        self.terrain_class = torch.from_numpy(self.terrain_type).to(self.device).to(torch.float)
        self.env_class[:] = self.terrain_class[self.terrain.terrain_levels, self.terrain.terrain_types]
        
        terrain_goals = terrain_generator.goals
        self.terrain_goals = torch.from_numpy(terrain_goals).to(self.device).to(torch.float)
        self.env_goals = torch.zeros(self.num_envs,  self.terrain_goals.shape[2] + self.num_future_goal_obs, 3, device=self.device, requires_grad=False)
        self.cur_goal_idx = torch.zeros(self.num_envs, device=self.device, requires_grad=False, dtype=torch.long)
        temp = self.terrain_goals[self.terrain.terrain_levels, self.terrain.terrain_types]
        last_col = temp[:, -1].unsqueeze(1)
        self.env_goals[:] = torch.cat((temp, last_col.repeat(1, self.num_future_goal_obs, 1)), dim=1)[:]
        self.cur_goals = self._gather_cur_goals()
        self.next_goals = self._gather_cur_goals(future=1)
        self.reach_goal_timer = torch.zeros(self.num_envs, dtype=torch.float).to(device = self.device)
        
        self.total_heights = torch.from_numpy(terrain_generator.goal_heights).to(device=self.device, dtype=torch.float)
        self.env_per_heights = self.total_heights[self.terrain.terrain_levels, self.terrain.terrain_types]
        climb_meta_np = getattr(
            terrain_generator,
            "climb_meta",
            np.zeros((parkour_terrain_cfg.num_rows, parkour_terrain_cfg.num_cols, 7), dtype=np.float32),
        )
        self.total_climb_meta = torch.from_numpy(climb_meta_np).to(device=self.device, dtype=torch.float)
        self.env_climb_meta = self.total_climb_meta[self.terrain.terrain_levels, self.terrain.terrain_types].clone()
        if self.debug_vis:
            self.future_goal_idx = torch.ones(self.num_goals, device=self.device, dtype=torch.bool).repeat(self.num_envs, 1)
            self.future_goal_idx[:, 0] = False

        self.reached_top = torch.zeros(self.num_envs, dtype=torch.bool, device=self.device)
        self.on_top_now = torch.zeros(self.num_envs, dtype=torch.bool, device=self.device)
        self.on_flat_approach = torch.ones(self.num_envs, dtype=torch.bool, device=self.device)
        self.top_dwell_time = torch.zeros(self.num_envs, dtype=torch.float, device=self.device)
        self._update_stair_geometry()
       
        self.total_terrain_names = terrain_generator.terrain_names
        numpy_terrain_levels = self.terrain.terrain_levels.detach().cpu().numpy() ## string type can't convert to torch
        numpy_terrain_types = self.terrain.terrain_types.detach().cpu().numpy()
        self.env_per_terrain_name = self.total_terrain_names[numpy_terrain_levels, numpy_terrain_types]
        try:
            self._reset_offset = self.env.event_manager.get_term_cfg('reset_root_state').params.get('offset', 3.0)
        except Exception:
            self._reset_offset = 3.0

        self._compute_stair_targets()


    def __call__(self):
        self.cur_goals = self._gather_cur_goals()
        self.next_goals = self._gather_cur_goals(future=1)

    def _gather_cur_goals(self, future=0):
        return self.env_goals.gather(1, (self.cur_goal_idx[:, None, None]+future).expand(-1, -1, self.env_goals.shape[-1])).squeeze(1)

    def __str__(self) -> str:
        msg = "ParkourCommand:\n"
        msg += f"\tCommand dimension: {tuple(self.command.shape[1:])}\n"
        return msg
    
    def _update_stair_geometry(self):
        legacy_start_x = self.env_goals[:, 0, 0] + 0.35
        legacy_center_y = self.env_goals[:, 0, 1]
        legacy_end_x = self.env_goals[:, max(0, self.num_goals - 2), 0] - 0.55
        legacy_top_end_x = torch.full_like(legacy_end_x, 1e6)
        legacy_half_w = torch.full_like(legacy_end_x, 1.50)
        legacy_stop_x = legacy_end_x + 0.50

        has_meta = self.env_climb_meta[:, 0] > 0.5
        self.has_climb_meta = has_meta
        self.stair_start_x = torch.where(has_meta, self.env_climb_meta[:, 1], legacy_start_x)
        self.last_riser_x = torch.where(has_meta, self.env_climb_meta[:, 2], legacy_end_x)
        self.stair_end_x = torch.where(has_meta, self.env_climb_meta[:, 2], legacy_end_x)
        self.top_end_x = torch.where(has_meta, self.env_climb_meta[:, 3], legacy_top_end_x)
        self.stair_center_y = torch.where(has_meta, self.env_climb_meta[:, 4], legacy_center_y)
        self.platform_half_width = torch.where(has_meta, self.env_climb_meta[:, 5], legacy_half_w)
        self.stop_x = torch.where(has_meta, self.env_climb_meta[:, 6], legacy_stop_x)
        self.top_height = self.env_per_heights[:, self.num_goals - 1] * self.terrain.cfg.terrain_generator.vertical_scale

    def _compute_stair_targets(self):
        """Compute width-adaptive forward climb heading (center-align for narrow ledges, corridor straight for wide)."""
        robot_root_pos_w = self.robot.data.root_pos_w[:, :2] - self.env_origins[:, :2]
        corridor_half_w = torch.where(
            self.has_climb_meta,
            torch.clamp(self.platform_half_width - 0.35, min=0.0, max=0.85),
            torch.full_like(self.platform_half_width, 0.85),
        )
        clamped_y = torch.clamp(
            robot_root_pos_w[:, 1],
            self.stair_center_y - corridor_half_w,
            self.stair_center_y + corridor_half_w,
        )
        dy = clamped_y - robot_root_pos_w[:, 1]
        min_dx = torch.where(
            self.has_climb_meta & (self.platform_half_width < 0.65),
            torch.full_like(dy, 0.75),
            torch.full_like(dy, 1.0),
        )
        dx = torch.maximum(self.cur_goals[:, 0] - robot_root_pos_w[:, 0], min_dx)
        dx_next = torch.clamp(self.next_goals[:, 0] - robot_root_pos_w[:, 0], min=1.5)

        self.target_pos_rel = torch.stack((dx, dy), dim=-1)
        self.next_target_pos_rel = torch.stack((dx_next, dy), dim=-1)
        self.target_yaw = torch.atan2(dy, dx)
        self.next_target_yaw = torch.atan2(dy, dx_next)

        # Lock heading straight along +x (yaw=0) on final exit/top once laterally aligned with the platform.
        legacy_near_or_top = (robot_root_pos_w[:, 0] >= self.stair_end_x - 0.30) | self.reached_top
        align_tol = torch.clamp(self.platform_half_width - 0.12, min=0.14)
        laterally_aligned = torch.abs(robot_root_pos_w[:, 1] - self.stair_center_y) <= align_tol
        general_near_or_top = ((robot_root_pos_w[:, 0] >= self.last_riser_x - 0.20) & laterally_aligned) | self.reached_top
        near_or_on_top = torch.where(self.has_climb_meta, general_near_or_top, legacy_near_or_top)

        zeros_yaw = torch.zeros_like(self.target_yaw)
        straight_dir = torch.zeros_like(self.target_pos_rel)
        straight_dir[:, 0] = 1.0
        self.target_yaw = torch.where(near_or_on_top, zeros_yaw, self.target_yaw)
        self.next_target_yaw = torch.where(near_or_on_top, zeros_yaw, self.next_target_yaw)
        self.target_pos_rel = torch.where(near_or_on_top.unsqueeze(-1), straight_dir, self.target_pos_rel)

    def refresh_targets_after_reset(self, env_ids: Sequence[int] | None = None):
        """Refresh goal targets immediately after reset_root_state_stairs teleports the robot."""
        self.cur_goals = self._gather_cur_goals()
        self.next_goals = self._gather_cur_goals(future=1)
        self._compute_stair_targets()

    def _update_command(self):
        """Re-target the current goal position to the current root state."""
        robot_root_pos_w = self.robot.data.root_pos_w[:, :2] - self.env_origins[:, :2]
        v_scale = self.terrain.cfg.terrain_generator.vertical_scale
        cur_goal_heights_m = (
            self.env_per_heights.gather(
                1, torch.clamp(self.cur_goal_idx, max=self.num_goals - 1).unsqueeze(1)
            ).squeeze(1)
            * v_scale
        )
        # For elevated goals on general climb terrains, require actually climbing to goal height and staying
        # laterally on the platform before advancing cur_goal_idx (prevents wall-stall, low-step floor trigger & side-bypass).
        height_ok = (cur_goal_heights_m <= 0.02) | (self.robot.data.root_pos_w[:, 2] >= cur_goal_heights_m + 0.22)
        lateral_goal_tol = torch.clamp(self.platform_half_width - 0.08, min=0.14)
        lateral_ok = (cur_goal_heights_m <= 0.02) | (
            torch.abs(robot_root_pos_w[:, 1] - self.stair_center_y) <= lateral_goal_tol
        )
        passed_goal_legacy = robot_root_pos_w[:, 0] >= (self.cur_goals[:, 0] - 0.20)
        passed_goal_general = (robot_root_pos_w[:, 0] >= (self.cur_goals[:, 0] - 0.10)) & height_ok & lateral_ok
        passed_goal_x = torch.where(self.has_climb_meta, passed_goal_general, passed_goal_legacy)
        next_flag = (
            (self.reach_goal_timer > self.reach_goal_delay / self.simulation_time) | passed_goal_x
        ) & (self.cur_goal_idx < self.num_goals - 1)
        if self.debug_vis:
            tmp_mask = torch.nonzero((self.cur_goal_idx > 0) & (self.cur_goal_idx < self.num_goals)).squeeze(-1)
            if tmp_mask.numel() > 0:
                self.future_goal_idx[tmp_mask, self.cur_goal_idx[tmp_mask]] = False
        self.cur_goal_idx[next_flag] += 1
        self.cur_goal_idx = torch.clamp(self.cur_goal_idx, max=self.num_goals - 1)
        self.reach_goal_timer[next_flag] = 0
        self.cur_goals = self._gather_cur_goals()
        self.next_goals = self._gather_cur_goals(future=1)

        cur_goal_heights_m = (
            self.env_per_heights.gather(
                1, torch.clamp(self.cur_goal_idx, max=self.num_goals - 1).unsqueeze(1)
            ).squeeze(1)
            * v_scale
        )
        height_ok = (cur_goal_heights_m <= 0.02) | (self.robot.data.root_pos_w[:, 2] >= cur_goal_heights_m + 0.22)
        lateral_ok = (cur_goal_heights_m <= 0.02) | (
            torch.abs(robot_root_pos_w[:, 1] - self.stair_center_y) <= lateral_goal_tol
        )
        near_goal_2d = torch.norm(robot_root_pos_w - self.cur_goals[:, :2], dim=1) < self.next_goal_threshold
        reached_legacy = near_goal_2d | (robot_root_pos_w[:, 0] >= (self.cur_goals[:, 0] - 0.20))
        reached_general = (
            (near_goal_2d | (robot_root_pos_w[:, 0] >= (self.cur_goals[:, 0] - 0.10))) & height_ok & lateral_ok
        )
        self.reached_goal_ids = torch.where(self.has_climb_meta, reached_general, reached_legacy)
        reached_goal_idx = self.reached_goal_ids.nonzero(as_tuple=False).squeeze(-1)
        if reached_goal_idx.numel() > 0:
            self.reach_goal_timer[reached_goal_idx] += 1

        on_top_legacy = (
            (robot_root_pos_w[:, 0] >= self.stair_end_x + 0.50)
            & (self.robot.data.root_pos_w[:, 2] >= self.top_height + 0.12)
            & (self.cur_goal_idx >= max(1, self.num_goals - 2))
        )
        lateral_tol = torch.clamp(self.platform_half_width - 0.14, min=0.10)
        on_top_general = (
            (robot_root_pos_w[:, 0] >= self.last_riser_x + 0.35)
            & (robot_root_pos_w[:, 0] <= self.top_end_x - 0.22)
            & (torch.abs(robot_root_pos_w[:, 1] - self.stair_center_y) <= lateral_tol)
            & (self.robot.data.root_pos_w[:, 2] >= self.top_height + 0.20)
            & (self.cur_goal_idx >= max(1, self.num_goals - 2))
        )
        on_top = torch.where(self.has_climb_meta, on_top_general, on_top_legacy)
        self.on_top_now = on_top
        self.reached_top |= on_top
        self.on_flat_approach = (robot_root_pos_w[:, 0] < self.stair_start_x - 0.35) & (~self.reached_top)
        planar_speed = torch.norm(self.robot.data.root_lin_vel_w[:, :2], dim=-1)
        current_yaw = wrap_to_pi(self.robot.data.heading_w)
        standing_on_top = (
            self.reached_top & self.on_top_now & (planar_speed < 0.20) & (torch.abs(current_yaw) < 0.25)
        )
        self.top_dwell_time = torch.where(
            standing_on_top, self.top_dwell_time + self.simulation_time, self.top_dwell_time
        )

        self._compute_stair_targets()
        start_pos = self.env_origins[:,:2] - \
                    torch.tensor((self.terrain.cfg.terrain_generator.size[1] + \
                                  self._reset_offset, 0)).to(self.device)

        self.dis_to_start_pos = torch.norm(start_pos - self.robot.data.root_pos_w[:, :2], dim=1)

    def _resample_command(self, env_ids: Sequence[int]):
        start_pos = self.env_origins[env_ids,:2] - \
                    torch.tensor((self.terrain.cfg.terrain_generator.size[1] + \
                                  self._reset_offset, 0)).to(self.device)

        self.dis_to_start_pos = torch.norm(start_pos - self.robot.data.root_pos_w[env_ids, :2], dim=1)
        move_up = self.reached_top[env_ids] & (self.top_dwell_time[env_ids] >= 2.0)
        move_down = (~self.reached_top[env_ids]) & (self.cur_goal_idx[env_ids] < max(1, (self.num_goals - 2) // 2))

        self.terrain.terrain_levels[env_ids] += 1 * move_up.long() - 1 * move_down.long()
        # Robots that solve the last level are sent to a random one
        self.terrain.terrain_levels[env_ids] = torch.where(
            self.terrain.terrain_levels[env_ids] >= self.terrain.max_terrain_level,
            torch.randint_like(self.terrain.terrain_levels[env_ids], self.terrain.max_terrain_level),
            torch.clip(self.terrain.terrain_levels[env_ids], 0),
        )
        self.env_origins[env_ids] = self.terrain.terrain_origins[
            self.terrain.terrain_levels[env_ids], self.terrain.terrain_types[env_ids]
        ]
        self.env_class[env_ids] = self.terrain_class[
            self.terrain.terrain_levels[env_ids], self.terrain.terrain_types[env_ids]
        ]
        
        temp = self.terrain_goals[self.terrain.terrain_levels[env_ids], self.terrain.terrain_types[env_ids]]
        last_col = temp[:, -1].unsqueeze(1)
        self.env_goals[env_ids] = torch.cat((temp, last_col.repeat(1, self.num_future_goal_obs, 1)), dim=1)
        self.env_per_heights[env_ids] = self.total_heights[
            self.terrain.terrain_levels[env_ids], self.terrain.terrain_types[env_ids]
        ]
        self.env_climb_meta[env_ids] = self.total_climb_meta[
            self.terrain.terrain_levels[env_ids], self.terrain.terrain_types[env_ids]
        ]
        self._update_stair_geometry()

        self.reach_goal_timer[env_ids] = 0
        self.cur_goal_idx[env_ids] = 0
        self.reached_top[env_ids] = False
        self.on_top_now[env_ids] = False
        self.on_flat_approach[env_ids] = True
        self.top_dwell_time[env_ids] = 0.0

        self.cur_goals = self._gather_cur_goals()
        self.next_goals = self._gather_cur_goals(future=1)
        self._compute_stair_targets()

        numpy_terrain_levels = self.terrain.terrain_levels.detach().cpu().numpy()
        numpy_terrain_types = self.terrain.terrain_types.detach().cpu().numpy()
        self.env_per_terrain_name = self.total_terrain_names[numpy_terrain_levels, numpy_terrain_types]

        if self.debug_vis:
            self.future_goal_idx[env_ids, 0] = False
            self.future_goal_idx[env_ids, 1:] = True

    def _update_metrics(self):
        # logs data
        self.metrics["terrain_levels"] = (self.terrain.terrain_levels.float()).to(device = 'cpu')
        robot_root_pos_w = self.robot.data.root_pos_w[:, :2] - self.env_origins[:, :2]
        self.metrics["far_from_current_goal"] = (torch.norm(self.cur_goals[:, :2] - robot_root_pos_w,dim =-1) - self.next_goal_threshold).to(device = 'cpu')
        self.metrics["current_goal_idx"] = self.cur_goal_idx.to(device='cpu', dtype=float)
        self.metrics["how_far_from_start_point"] = self.dis_to_start_pos.to(device = 'cpu')
        self.metrics["reached_top_rate"] = self.reached_top.float().to(device='cpu')
        self.metrics["top_dwell_time"] = self.top_dwell_time.to(device='cpu')
        
    def _set_debug_vis_impl(self, debug_vis: bool):
        # create markers if necessary for the first tome
        if debug_vis:
            if not hasattr(self, "current_goal_pose_visualizer"):
                self.current_goal_pose_visualizer = VisualizationMarkers(self.cfg.current_goal_pose_visualizer_cfg)
            # set their visibility to true
            self.current_goal_pose_visualizer.set_visibility(True)
            if not hasattr(self, "future_goal_poses_visualizer"):
                self.future_goal_poses_visualizer = VisualizationMarkers(self.cfg.future_goal_poses_visualizer_cfg)
            self.future_goal_poses_visualizer.set_visibility(True)


            if not hasattr(self, "current_arrow_visualizer"):
                self.current_arrow_visualizer = VisualizationMarkers(self.cfg.current_arrow_visualizer_cfg)
            # set their visibility to true
            self.current_arrow_visualizer.set_visibility(True)
            if not hasattr(self, "future_arrow_visualizer"):
                self.future_arrow_visualizer = VisualizationMarkers(self.cfg.future_arrow_visualizer_cfg)
            self.future_arrow_visualizer.set_visibility(True)

        else:
            if hasattr(self, "current_goal_pose_visualizer"):
                self.current_goal_pose_visualizer.set_visibility(False)
            if hasattr(self, "future_goal_poses_visualizer"):
                self.future_goal_poses_visualizer.set_visibility(False)

            if hasattr(self, "current_arrow_visualizer"):
                self.current_arrow_visualizer.set_visibility(False)
            if hasattr(self, "future_arrow_visualizer"):
                self.future_arrow_visualizer.set_visibility(False)

    def _debug_vis_callback(self, event):
        if not self.robot.is_initialized:
            return
        env_per_goals = self.terrain_goals[self.terrain.terrain_levels, self.terrain.terrain_types] 
        env_per_xy_goals = env_per_goals[:,:,:2].reshape(self.num_envs, -1,2) ## (env_num, 8, 2 )
        env_per_xy_goals = env_per_xy_goals + self.env_origins[:, :2].unsqueeze(1)
        goal_height = self.env_per_heights.unsqueeze(-1)*self.terrain.cfg.terrain_generator.vertical_scale
        env_per_goal_pos = torch.concat([env_per_xy_goals, goal_height],dim=-1)
        env_per_current_goal_pos = env_per_goal_pos[~self.future_goal_idx, :]
        env_per_future_goal_pos = env_per_goal_pos[self.future_goal_idx, :] .reshape(-1,3)
        self.current_goal_pose_visualizer.visualize(
            translations=env_per_current_goal_pos,
        )
        if len(env_per_future_goal_pos) > 0:
            self.future_goal_poses_visualizer.visualize(
                translations=env_per_future_goal_pos ,
            )
        current_arrow_list = []
        future_arrow_list = []
        for i in range(self.arrow_num):
            norm = torch.norm(self.target_pos_rel, dim=-1, keepdim=True)
            target_vec_norm = self.target_pos_rel / (norm + 1e-5)
            current_pose_arrow = self.robot.data.root_pos_w[:, :2] + 0.1*(i+3) * target_vec_norm[:, :2]
            current_arrow_list.append(torch.concat([
                current_pose_arrow[:,0][:,None], 
                current_pose_arrow[:,1][:,None], 
                self.robot.data.root_pos_w[:, 2][:,None]
                ], dim = 1))
            if len(env_per_future_goal_pos) > 0:
                    
                norm = torch.norm(self.next_target_pos_rel, dim=-1, keepdim=True)
                target_vec_norm = self.next_target_pos_rel / (norm + 1e-5)
                future_pose_arrow = self.robot.data.root_pos_w[:, :2] + 0.2*(i+3) * target_vec_norm[:, :2]
                future_arrow_list.append(torch.concat([
                    future_pose_arrow[:,0][:,None], 
                    future_pose_arrow[:,1][:,None], 
                    self.robot.data.root_pos_w[:, 2][:,None]
                    ], dim = 1))
            else:
                future_arrow_list.append(torch.concat([
                    current_pose_arrow[:,0][:,None], 
                    current_pose_arrow[:,1][:,None], 
                    self.robot.data.root_pos_w[:, 2][:,None]
                    ], dim = 1))

        current_arrow_positions = torch.cat(current_arrow_list, dim=0)
        future_arrow_positions = torch.cat(future_arrow_list, dim=0)
        self.current_arrow_visualizer.visualize(
            translations=current_arrow_positions,
        )

        self.future_arrow_visualizer.visualize(
            translations=future_arrow_positions,
        )

    @property
    def command(self):
        """Null command.

        Raises:
            RuntimeError: No command is generated. Always raises this error.
        """
        raise RuntimeError("NullCommandTerm does not generate any commands.")
