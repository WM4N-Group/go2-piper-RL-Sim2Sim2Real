from __future__ import annotations

import torch
from typing import TYPE_CHECKING
from isaaclab.managers import ManagerTermBase, SceneEntityCfg
from isaaclab.sensors import ContactSensor
from isaaclab.assets import Articulation
from isaaclab.utils.math  import euler_xyz_from_quat, wrap_to_pi, quat_apply, matrix_from_quat, yaw_quat
from parkour_isaaclab.envs.mdp.parkours import ParkourEvent 
from collections.abc import Sequence

if TYPE_CHECKING:
    from parkour_isaaclab.envs import ParkourManagerBasedRLEnv
    from isaaclab.managers import RewardTermCfg

import cv2
import numpy as np 

class reward_feet_edge(ManagerTermBase):
    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        self.contact_sensor: ContactSensor = env.scene.sensors[cfg.params["sensor_cfg"].name]
        self.asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        self.sensor_cfg = cfg.params["sensor_cfg"]
        self.asset_cfg = cfg.params["asset_cfg"]
        self.parkour_event: ParkourEvent =  env.parkour_manager.get_term(cfg.params["parkour_name"])
        self.body_id = self.contact_sensor.find_bodies('base')[0]
        self.horizontal_scale = env.scene.terrain.cfg.terrain_generator.horizontal_scale
        size_x, size_y = env.scene.terrain.cfg.terrain_generator.size
        self.rows_offset = (size_x * env.scene.terrain.cfg.terrain_generator.num_rows/2)
        self.cols_offset = (size_y * env.scene.terrain.cfg.terrain_generator.num_cols/2)
        total_x_edge_maskes = torch.from_numpy(self.parkour_event.terrain.terrain_generator_class.x_edge_maskes).to(device = self.device)
        self.x_edge_masks_tensor = total_x_edge_maskes.permute(0, 2, 1, 3).reshape(
            env.scene.terrain.terrain_generator_class.total_width_pixels, env.scene.terrain.terrain_generator_class.total_length_pixels
        )

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,        
        asset_cfg: SceneEntityCfg,
        sensor_cfg: SceneEntityCfg,
        parkour_name: str,
        ) -> torch.Tensor:
        feet_pos_x = ((self.asset.data.body_state_w[:, self.asset_cfg.body_ids ,0] + self.rows_offset)
                      /self.horizontal_scale).round().long() 
        feet_pos_y = ((self.asset.data.body_state_w[:, self.asset_cfg.body_ids ,1] + self.cols_offset)
                      /self.horizontal_scale).round().long() 
        feet_pos_x = torch.clip(feet_pos_x, 0, self.x_edge_masks_tensor.shape[0]-1)
        feet_pos_y = torch.clip(feet_pos_y, 0, self.x_edge_masks_tensor.shape[1]-1)
        feet_at_edge = self.x_edge_masks_tensor[feet_pos_x, feet_pos_y]
        contact_forces = self.contact_sensor.data.net_forces_w_history[:, 0, self.sensor_cfg.body_ids] #(N, 4, 3)
        previous_contact_forces = self.contact_sensor.data.net_forces_w_history[:, -1, self.sensor_cfg.body_ids] # N, 4, 3
        contact = torch.norm(contact_forces, dim=-1) > 2.
        last_contacts = torch.norm(previous_contact_forces, dim=-1) > 2.
        contact_filt = torch.logical_or(contact, last_contacts) 
        self.feet_at_edge = contact_filt & feet_at_edge
        rew = (self.parkour_event.terrain.terrain_levels > 1) * torch.sum(self.feet_at_edge, dim=-1)
        ## This is for debugging to matching index and x_edge_mask
        # origin = self.x_edge_masks_tensor.detach().cpu().numpy().astype(np.uint8) * 255
        # cv2.imshow('origin',origin)
        # origin[feet_pos_x.detach().cpu().numpy(), feet_pos_y.detach().cpu().numpy()] -= 100
        # cv2.imshow('feet_edge',origin)
        # cv2.waitKey(1)
        return rew

def reward_torques(
    env: ParkourManagerBasedRLEnv,        
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    asset: Articulation = env.scene[asset_cfg.name]
    return torch.sum(torch.square(asset.data.applied_torque[:, asset_cfg.joint_ids]), dim=1)

def reward_dof_error(    
    env: ParkourManagerBasedRLEnv,        
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    asset: Articulation = env.scene[asset_cfg.name]
    return torch.sum(
        torch.square(asset.data.joint_pos[:, asset_cfg.joint_ids] - asset.data.default_joint_pos[:, asset_cfg.joint_ids]),
        dim=1,
    )

def reward_hip_pos(
    env: ParkourManagerBasedRLEnv,        
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    asset: Articulation = env.scene[asset_cfg.name]
    return torch.sum(torch.square(asset.data.joint_pos[:, asset_cfg.joint_ids] \
                                    - asset.data.default_joint_pos[:, asset_cfg.joint_ids]), dim=1)

def reward_ang_vel_xy(
    env: ParkourManagerBasedRLEnv,        
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    asset: Articulation = env.scene[asset_cfg.name]
    return torch.sum(torch.square(asset.data.root_ang_vel_b[:,:2]), dim=1)

class reward_action_rate(ManagerTermBase):
    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        action_dim = env.action_manager.get_term('joint_pos').action_dim
        self.previous_actions = torch.zeros(env.num_envs, 2, action_dim, dtype=torch.float, device=self.device)
        
    def reset(self, env_ids: Sequence[int] | None = None) -> None:
        self.previous_actions[env_ids, 0,:] = 0.
        self.previous_actions[env_ids, 1,:] = 0.

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,        
        asset_cfg: SceneEntityCfg,
        ) -> torch.Tensor:
        self.previous_actions[:, 0, :] = self.previous_actions[:, 1, :]
        self.previous_actions[:, 1, :] = env.action_manager.get_term('joint_pos').raw_actions
        return torch.norm(self.previous_actions[:, 1, :] - self.previous_actions[:,0,:], dim=1)
    
class reward_dof_acc(ManagerTermBase):
    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        joint_ids = cfg.params["asset_cfg"].joint_ids
        num_joints = asset.num_joints if isinstance(joint_ids, slice) else len(joint_ids)
        self.previous_joint_vel = torch.zeros(env.num_envs, 2, num_joints, dtype=torch.float, device=self.device)
        self.dt = env.cfg.decimation * env.cfg.sim.dt

    def reset(self, env_ids: Sequence[int] | None = None) -> None:
        self.previous_joint_vel[env_ids, 0,:] = 0.
        self.previous_joint_vel[env_ids, 1,:] = 0.

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,        
        asset_cfg: SceneEntityCfg,
        ) -> torch.Tensor:
        asset: Articulation = env.scene[asset_cfg.name]
        self.previous_joint_vel[:, 0, :] = self.previous_joint_vel[:, 1, :]
        self.previous_joint_vel[:, 1, :] = asset.data.joint_vel[:, asset_cfg.joint_ids]
        return torch.sum(torch.square((self.previous_joint_vel[:, 1, :] - self.previous_joint_vel[:,0,:]) / self.dt), dim=1)
        
def reward_lin_vel_z(
    env: ParkourManagerBasedRLEnv,        
    parkour_name:str, 
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    parkour_event: ParkourEvent =  env.parkour_manager.get_term(parkour_name)
    terrain_names = parkour_event.env_per_terrain_name
    asset: Articulation = env.scene[asset_cfg.name]
    rew = torch.square(asset.data.root_lin_vel_b[:, 2])
    if hasattr(parkour_event, "has_climb_meta"):
        on_top_active = parkour_event.reached_top & parkour_event.on_top_now
        actively_climbing = (~parkour_event.on_flat_approach) & (~on_top_active)
        gen_scale = torch.where(on_top_active, 1.0, torch.where(actively_climbing, 0.25, 0.5))
        legacy_scale = torch.where(
            torch.as_tensor((terrain_names != "parkour_flat")[:, -1], device=rew.device),
            0.5,
            1.0,
        )
        scale = torch.where(parkour_event.has_climb_meta, gen_scale, legacy_scale)
        return rew * scale
    rew[(terrain_names !='parkour_flat')[:,-1]] *= 0.5
    return rew

def reward_orientation(
    env: ParkourManagerBasedRLEnv,   
    parkour_name:str, 
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor: 
    parkour_event: ParkourEvent =  env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    roll_sq = torch.square(asset.data.projected_gravity_b[:, 1])
    pitch_sq = torch.square(asset.data.projected_gravity_b[:, 0])
    # Penalize lateral roll; allow pitch during climb; enforce level posture on top matching locomotion_policy.
    on_top_active = parkour_event.reached_top & parkour_event.on_top_now
    pitch_scale = torch.where(on_top_active, 4.0, 0.2)
    roll_scale = torch.where(on_top_active, 4.0, 1.0)
    return roll_scale * roll_sq + pitch_scale * pitch_sq

def reward_feet_stumble(
    env: ParkourManagerBasedRLEnv,        
    sensor_cfg: SceneEntityCfg ,
    ) -> torch.Tensor: 
    contact_sensor: ContactSensor = env.scene.sensors[sensor_cfg.name]
    net_contact_forces = contact_sensor.data.net_forces_w_history[:,0,sensor_cfg.body_ids]
    rew = torch.any(torch.norm(net_contact_forces[:, :, :2], dim=2) >\
            4 *torch.abs(net_contact_forces[:, :, 2]), dim=1)
    return rew.float()

def reward_tracking_goal_vel(
    env: ParkourManagerBasedRLEnv, 
    parkour_name : str, 
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor:
    asset: Articulation = env.scene[asset_cfg.name]
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    target_pos_rel = parkour_event.target_pos_rel
    target_vel = target_pos_rel / (torch.norm(target_pos_rel, dim=-1, keepdim=True) + 1e-5)
    cur_vel = asset.data.root_vel_w[:, :2]
    proj_vel = torch.sum(target_vel * cur_vel, dim=-1)
    command_vel = env.command_manager.get_command('base_velocity')[:, 0]
    rew_climb = torch.minimum(proj_vel, command_vel) / (command_vel + 1e-5)

    # Smooth deceleration ramp before the top stop target so the robot slows down gently without braking before the last riser
    # or farming deceleration reward by bypassing a narrow box along the flat floor.
    robot_x = asset.data.root_pos_w[:, 0] - parkour_event.env_origins[:, 0]
    robot_y = asset.data.root_pos_w[:, 1] - parkour_event.env_origins[:, 1]
    has_meta = getattr(parkour_event, "has_climb_meta", None)
    if has_meta is not None:
        stop_x = parkour_event.stop_x
        dist_to_stop = stop_x - robot_x
        decel_legacy = (dist_to_stop < 0.70) & (~parkour_event.reached_top)
        on_top_height_ok = asset.data.root_pos_w[:, 2] >= (parkour_event.top_height + 0.20)
        lateral_decel_tol = torch.clamp(parkour_event.platform_half_width - 0.14, min=0.10)
        laterally_on_platform = torch.abs(robot_y - parkour_event.stair_center_y) <= lateral_decel_tol
        decel_general = (
            (robot_x >= parkour_event.last_riser_x - 0.05)
            & (dist_to_stop < 0.65)
            & on_top_height_ok
            & laterally_on_platform
            & (~parkour_event.reached_top)
        )
        in_decel_zone = torch.where(has_meta, decel_general, decel_legacy)
        ramp_den = torch.where(has_meta, torch.full_like(dist_to_stop, 0.65), torch.full_like(dist_to_stop, 0.70))
        ramp = torch.clamp(dist_to_stop / ramp_den, 0.0, 1.0)
    else:
        dist_to_stop = (parkour_event.stair_end_x + 0.50) - robot_x
        in_decel_zone = (dist_to_stop < 0.70) & (~parkour_event.reached_top)
        ramp = torch.clamp(dist_to_stop / 0.70, 0.0, 1.0)
    decel_target_vel = command_vel * (0.35 + 0.65 * ramp)
    rew_decel = torch.exp(-4.0 * torch.square(proj_vel - decel_target_vel))
    rew_climb = torch.where(in_decel_zone, rew_decel, rew_climb)

    rew_stop = torch.where(
        parkour_event.on_top_now,
        torch.exp(-4.0 * torch.sum(torch.square(cur_vel), dim=-1)),
        -0.5 * torch.ones_like(proj_vel),
    )
    return torch.where(parkour_event.reached_top, rew_stop, rew_climb)

def reward_tracking_yaw(     
    env: ParkourManagerBasedRLEnv, 
    parkour_name : str, 
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
    ) -> torch.Tensor:
    parkour_event: ParkourEvent =  env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    q = asset.data.root_quat_w
    yaw = torch.atan2(2*(q[:,0]*q[:,3] + q[:,1]*q[:,2]),
                    1 - 2*(q[:,2]**2 + q[:,3]**2))
    yaw_err = torch.abs(wrap_to_pi(parkour_event.target_yaw - yaw))
    rew_climb = torch.exp(-2.5 * yaw_err)
    rew_stop = torch.exp(-3.0 * yaw_err - 1.5 * torch.abs(asset.data.root_ang_vel_b[:, 2]))
    return torch.where(parkour_event.reached_top, rew_stop, rew_climb)

def reward_stop_on_top(
    env: ParkourManagerBasedRLEnv,
    parkour_name: str,
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
) -> torch.Tensor:
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    q = asset.data.root_quat_w
    yaw = torch.atan2(2 * (q[:, 0] * q[:, 3] + q[:, 1] * q[:, 2]), 1 - 2 * (q[:, 2] ** 2 + q[:, 3] ** 2))
    yaw_err_sq = torch.square(wrap_to_pi(parkour_event.target_yaw - yaw))
    v_xy_sq = torch.sum(torch.square(asset.data.root_lin_vel_w[:, :2]), dim=-1)
    wz_sq = torch.square(asset.data.root_ang_vel_b[:, 2])
    grav_xy_sq = torch.sum(torch.square(asset.data.projected_gravity_b[:, :2]), dim=-1)
    active = (parkour_event.reached_top & parkour_event.on_top_now).float()
    return active * torch.exp(-5.0 * v_xy_sq - 2.0 * wz_sq - 5.0 * grav_xy_sq - 4.0 * yaw_err_sq)

def reward_yaw_error_l2(
    env: ParkourManagerBasedRLEnv,
    parkour_name: str,
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
) -> torch.Tensor:
    """Quadratic heading error penalty: gentle while climbing, strong on top to prevent spinning hacks."""
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    q = asset.data.root_quat_w
    yaw = torch.atan2(2 * (q[:, 0] * q[:, 3] + q[:, 1] * q[:, 2]), 1 - 2 * (q[:, 2] ** 2 + q[:, 3] ** 2))
    yaw_err_sq = torch.square(wrap_to_pi(parkour_event.target_yaw - yaw))
    on_top_active = parkour_event.reached_top & parkour_event.on_top_now
    scale = torch.where(on_top_active, torch.full_like(yaw_err_sq, 3.0), torch.full_like(yaw_err_sq, 0.5))
    return scale * yaw_err_sq

def reward_stand_still_dof(
    env: ParkourManagerBasedRLEnv,
    parkour_name: str,
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
) -> torch.Tensor:
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    q_err = torch.sum(
        torch.square(asset.data.joint_pos[:, asset_cfg.joint_ids] - asset.data.default_joint_pos[:, asset_cfg.joint_ids]),
        dim=1,
    )
    qd_sq = torch.sum(torch.square(asset.data.joint_vel[:, asset_cfg.joint_ids]), dim=1)
    active = (parkour_event.reached_top & parkour_event.on_top_now).float()
    return active * (q_err + 0.05 * qd_sq)

def reward_base_height(
    env: ParkourManagerBasedRLEnv,
    parkour_name: str,
    desired_height: float = 0.30,
    asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
) -> torch.Tensor:
    """Maintain upright standing height on the flat approach and top landing (matching locomotion_policy)."""
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    asset: Articulation = env.scene[asset_cfg.name]
    v_scale = parkour_event.terrain.cfg.terrain_generator.vertical_scale
    approach_z = parkour_event.env_per_heights[:, 0] * v_scale
    on_top_active = parkour_event.reached_top & parkour_event.on_top_now
    ground_z = torch.where(on_top_active, parkour_event.top_height, approach_z)
    flat_mask = (parkour_event.on_flat_approach | on_top_active).float()
    height_err_sq = torch.square(ground_z + desired_height - asset.data.root_pos_w[:, 2])
    return flat_mask * torch.exp(-height_err_sq / 0.01)

class reward_feet_to_hip_distance(ManagerTermBase):
    """Keep feet neatly aligned under hips (stronger when standing on top, relaxed on stairs)."""

    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        self.asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        self.parkour_event: ParkourEvent = env.parkour_manager.get_term(cfg.params["parkour_name"])
        self.foot_ids, _ = self.asset.find_bodies(["FL_foot", "FR_foot", "RL_foot", "RR_foot"], preserve_order=True)
        self.hip_ids, _ = self.asset.find_bodies(["FL_hip", "FR_hip", "RL_hip", "RR_hip"], preserve_order=True)
        hip_offset = float(cfg.params.get("desired_hip_offset", 0.095))
        self.hip_y_offset = torch.tensor(
            [hip_offset, -hip_offset, hip_offset, -hip_offset], device=self.device, dtype=torch.float
        )

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,
        parkour_name: str,
        asset_cfg: SceneEntityCfg = SceneEntityCfg("robot"),
        desired_hip_offset: float = 0.095,
    ) -> torch.Tensor:
        rot_w2h = matrix_from_quat(yaw_quat(self.asset.data.root_quat_w))
        root_pos = self.asset.data.root_pos_w.unsqueeze(1)
        feet_rel_w = self.asset.data.body_pos_w[:, self.foot_ids, :3] - root_pos
        hips_rel_w = self.asset.data.body_pos_w[:, self.hip_ids, :3] - root_pos
        feet_h = torch.matmul(rot_w2h.transpose(1, 2), feet_rel_w.transpose(1, 2))
        hips_h = torch.matmul(rot_w2h.transpose(1, 2), hips_rel_w.transpose(1, 2))

        dx_sq = torch.square(feet_h[:, 0, :] - hips_h[:, 0, :])
        dy_sq = torch.square(feet_h[:, 1, :] - (hips_h[:, 1, :] + self.hip_y_offset.unsqueeze(0)))
        mean_dist = torch.mean(torch.sqrt(dx_sq + dy_sq + 1e-8), dim=1)

        on_top_active = self.parkour_event.reached_top & self.parkour_event.on_top_now
        scale = torch.where(
            on_top_active,
            torch.full_like(mean_dist, 3.0),
            torch.where(self.parkour_event.on_flat_approach, torch.ones_like(mean_dist), torch.full_like(mean_dist, 0.2)),
        )
        return scale * mean_dist

class reward_trot_gait_flat(ManagerTermBase):
    """Encourage crisp diagonal trot symmetry and clean swing foot clearance on the flat approach."""

    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        self.asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        self.contact_sensor: ContactSensor = env.scene.sensors[cfg.params["sensor_cfg"].name]
        self.parkour_event: ParkourEvent = env.parkour_manager.get_term(cfg.params["parkour_name"])
        self.foot_body_ids, _ = self.asset.find_bodies(["FL_foot", "FR_foot", "RL_foot", "RR_foot"], preserve_order=True)
        self.foot_sensor_ids, _ = self.contact_sensor.find_bodies(
            ["FL_foot", "FR_foot", "RL_foot", "RR_foot"], preserve_order=True
        )

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,
        parkour_name: str,
        asset_cfg: SceneEntityCfg,
        sensor_cfg: SceneEntityCfg,
        desired_swing_height: float = 0.08,
    ) -> torch.Tensor:
        active = self.parkour_event.on_flat_approach.float()
        forces = self.contact_sensor.data.net_forces_w_history[:, 0, self.foot_sensor_ids]
        contacts = torch.norm(forces, dim=-1) > 1.0  # (N, 4): FL, FR, RL, RR

        # Diagonal trot symmetry: (FL == RR) & (FR == RL) & (FL != FR)
        diag_sync = ((contacts[:, 0] == contacts[:, 3]) & (contacts[:, 1] == contacts[:, 2])).float()
        alt_pairs = (contacts[:, 0] != contacts[:, 1]).float()
        trot_score = 0.5 * diag_sync + 0.5 * (diag_sync * alt_pairs)

        # Swing foot height clearance above flat ground
        v_scale = self.parkour_event.terrain.cfg.terrain_generator.vertical_scale
        ground_z = (self.parkour_event.env_per_heights[:, 0] * v_scale).unsqueeze(1)
        foot_z = self.asset.data.body_pos_w[:, self.foot_body_ids, 2] - ground_z
        swing_mask = (~contacts).float()
        clearance = torch.exp(-torch.square(foot_z - desired_swing_height) / 0.0025)
        clearance_score = torch.sum(clearance * swing_mask, dim=1) / 2.0

        # Air-time reward on landing for crisp steps
        first_contact = self.contact_sensor.compute_first_contact(env.step_dt)[:, self.foot_sensor_ids]
        last_air_time = self.contact_sensor.data.last_air_time[:, self.foot_sensor_ids]
        air_score = torch.sum(torch.clamp(last_air_time - 0.15, min=0.0, max=0.25) * first_contact.float(), dim=1) * 4.0

        return active * (0.5 * trot_score + 0.35 * clearance_score + 0.15 * air_score)

def reward_stance_on_top(
    env: ParkourManagerBasedRLEnv,
    parkour_name: str,
    sensor_cfg: SceneEntityCfg,
) -> torch.Tensor:
    """Reward all 4 feet firmly planted when stopped on the top landing platform."""
    parkour_event: ParkourEvent = env.parkour_manager.get_term(parkour_name)
    contact_sensor: ContactSensor = env.scene.sensors[sensor_cfg.name]
    forces = contact_sensor.data.net_forces_w_history[:, 0, sensor_cfg.body_ids]
    contacts = (torch.norm(forces, dim=-1) > 1.0).float()
    active = (parkour_event.reached_top & parkour_event.on_top_now).float()
    return active * (torch.sum(contacts, dim=1) / 4.0)

class reward_feet_slide(ManagerTermBase):
    """Penalize horizontal foot slippage while feet are in contact with the ground (2x stronger on top)."""

    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        self.asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        self.contact_sensor: ContactSensor = env.scene.sensors[cfg.params["sensor_cfg"].name]
        self.parkour_event: ParkourEvent = env.parkour_manager.get_term(cfg.params["parkour_name"])
        self.foot_body_ids, _ = self.asset.find_bodies(["FL_foot", "FR_foot", "RL_foot", "RR_foot"], preserve_order=True)
        self.foot_sensor_ids, _ = self.contact_sensor.find_bodies(
            ["FL_foot", "FR_foot", "RL_foot", "RR_foot"], preserve_order=True
        )

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,
        parkour_name: str,
        asset_cfg: SceneEntityCfg,
        sensor_cfg: SceneEntityCfg,
    ) -> torch.Tensor:
        forces = self.contact_sensor.data.net_forces_w_history[:, 0, self.foot_sensor_ids]
        contacts = (torch.norm(forces, dim=-1) > 1.0).float()
        foot_vel_xy = torch.norm(self.asset.data.body_lin_vel_w[:, self.foot_body_ids, :2], dim=-1)
        slip = torch.sum(foot_vel_xy * contacts, dim=1)
        on_top_active = self.parkour_event.reached_top & self.parkour_event.on_top_now
        scale = torch.where(on_top_active, torch.full_like(slip, 2.0), torch.ones_like(slip))
        return scale * slip

class reward_action_smoothness(ManagerTermBase):
    """Second-order action smoothness penalty ||a_t - 2*a_{t-1} + a_{t-2}||^2."""

    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        action_dim = env.action_manager.get_term("joint_pos").action_dim
        self.prev_actions = torch.zeros(env.num_envs, 3, action_dim, dtype=torch.float, device=self.device)

    def reset(self, env_ids: Sequence[int] | None = None) -> None:
        self.prev_actions[env_ids] = 0.0

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,
        asset_cfg: SceneEntityCfg,
    ) -> torch.Tensor:
        self.prev_actions[:, 0, :] = self.prev_actions[:, 1, :]
        self.prev_actions[:, 1, :] = self.prev_actions[:, 2, :]
        self.prev_actions[:, 2, :] = env.action_manager.get_term("joint_pos").raw_actions
        diff2 = self.prev_actions[:, 2, :] - 2.0 * self.prev_actions[:, 1, :] + self.prev_actions[:, 0, :]
        return torch.sum(torch.square(diff2), dim=1)

class reward_delta_torques(ManagerTermBase):
    def __init__(self, cfg: RewardTermCfg, env: ParkourManagerBasedRLEnv):
        super().__init__(cfg, env)
        self.asset: Articulation = env.scene[cfg.params["asset_cfg"].name]
        joint_ids = cfg.params["asset_cfg"].joint_ids
        num_joints = self.asset.num_joints if isinstance(joint_ids, slice) else len(joint_ids)
        self.previous_torque = torch.zeros(env.num_envs, 2, num_joints, dtype=torch.float, device=self.device)

    def reset(self, env_ids: Sequence[int] | None = None) -> None:
        self.previous_torque[env_ids, 0,:] = 0.
        self.previous_torque[env_ids, 1,:] = 0.

    def __call__(
        self,
        env: ParkourManagerBasedRLEnv,        
        asset_cfg: SceneEntityCfg,
        ) -> torch.Tensor:
        self.previous_torque[:, 0, :] = self.previous_torque[:, 1, :]
        self.previous_torque[:, 1, :] = self.asset.data.applied_torque[:, asset_cfg.joint_ids]
        return torch.sum(torch.square((self.previous_torque[:, 1, :] - self.previous_torque[:,0,:])), dim=1)

def reward_collision(
    env: ParkourManagerBasedRLEnv, 
    sensor_cfg: SceneEntityCfg ,
) -> torch.Tensor:
    contact_sensor: ContactSensor = env.scene.sensors[sensor_cfg.name]
    net_contact_forces = contact_sensor.data.net_forces_w_history[:,0,sensor_cfg.body_ids]
    return torch.sum(1.*(torch.norm(net_contact_forces, dim=-1) > 0.1), dim=1)
