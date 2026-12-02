from isaaclab.utils import configclass

from parkour_isaaclab.envs import ParkourManagerBasedRLEnvCfg
from parkour_isaaclab.terrains.extreme_parkour.extreme_parkour_terrains_cfg import ExtremeParkourRoughTerrainCfg
from parkour_tasks.default_cfg import CAMERA_CFG, CAMERA_USD_CFG, VIEWER

from .general_climb_teacher_cfg import GeneralClimbEventCfg, GeneralClimbTeacherSceneCfg
from .parkour_mdp_cfg import (
    ActionsCfg,
    CommandsCfg,
    ParkourEventsCfg,
    StudentObservationsCfg,
    StudentRewardsCfg,
    TeacherRewardsCfg,
    TerminationsCfg,
)


@configclass
class GeneralClimbStudentSceneCfg(GeneralClimbTeacherSceneCfg):
    depth_camera = CAMERA_CFG
    depth_camera_usd = None

    def __post_init__(self):
        super().__post_init__()
        self.terrain.terrain_generator.num_rows = 10
        self.terrain.terrain_generator.num_cols = 20
        self.terrain.terrain_generator.horizontal_scale = 0.08
        # Preserve sub-terrain proportions (40% single-step, 30% multi-platform, 30% stairs).
        for sub_terrain in self.terrain.terrain_generator.sub_terrains.values():
            sub_terrain: ExtremeParkourRoughTerrainCfg
            sub_terrain.use_simplified = False
            sub_terrain.horizontal_scale = 0.08


@configclass
class UnitreeGo2StudentGeneralClimbEnvCfg(ParkourManagerBasedRLEnvCfg):
    scene: GeneralClimbStudentSceneCfg = GeneralClimbStudentSceneCfg(num_envs=128, env_spacing=1.0)
    observations: StudentObservationsCfg = StudentObservationsCfg()
    actions: ActionsCfg = ActionsCfg()
    commands: CommandsCfg = CommandsCfg()
    rewards: StudentRewardsCfg = StudentRewardsCfg()
    terminations: TerminationsCfg = TerminationsCfg()
    parkours: ParkourEventsCfg = ParkourEventsCfg()
    events: GeneralClimbEventCfg = GeneralClimbEventCfg()

    def __post_init__(self):
        self.decimation = 4
        self.episode_length_s = 22.0
        self.sim.dt = 0.005
        self.sim.render_interval = self.decimation
        self.sim.physics_material = self.scene.terrain.physics_material
        self.sim.physx.gpu_max_rigid_patch_count = 10 * 2**18
        self.scene.depth_camera.update_period = self.sim.dt * self.decimation
        self.scene.height_scanner.update_period = self.sim.dt * self.decimation
        self.scene.contact_forces.update_period = self.sim.dt * self.decimation
        self.scene.terrain.terrain_generator.curriculum = True
        self.actions.joint_pos.use_delay = True
        self.actions.joint_pos.history_length = 8


@configclass
class UnitreeGo2StudentGeneralClimbEnvCfg_EVAL(UnitreeGo2StudentGeneralClimbEnvCfg):
    viewer = VIEWER
    rewards: TeacherRewardsCfg = TeacherRewardsCfg()

    def __post_init__(self):
        super().__post_init__()
        self.scene.num_envs = 256
        self.episode_length_s = 22.0
        self.commands.base_velocity.debug_vis = True
        self.scene.depth_camera_usd = CAMERA_USD_CFG
        self.scene.terrain.max_init_terrain_level = None
        self.observations.depth_camera.depth_cam.params["debug_vis"] = False
        self.commands.base_velocity.resampling_time_range = (60.0, 60.0)
        if self.scene.terrain.terrain_generator is not None:
            self.scene.terrain.terrain_generator.num_rows = 5
            self.scene.terrain.terrain_generator.num_cols = 10
            self.scene.terrain.terrain_generator.random_difficulty = True
            self.scene.terrain.terrain_generator.difficulty_range = (0.0, 1.0)
        self.events.randomize_rigid_body_com = None
        self.events.randomize_rigid_body_mass = None
        self.events.push_by_setting_velocity.interval_range_s = (6.0, 6.0)
        self.events.random_camera_position.params["rot_noise_range"] = {"pitch": (0, 1)}


@configclass
class UnitreeGo2StudentGeneralClimbEnvCfg_PLAY(UnitreeGo2StudentGeneralClimbEnvCfg_EVAL):
    def __post_init__(self):
        super().__post_init__()
        self.scene.num_envs = 16
        self.episode_length_s = 60.0
        if self.scene.terrain.terrain_generator is not None:
            self.scene.terrain.terrain_generator.difficulty_range = (0.5, 1.0)
        self.events.push_by_setting_velocity = None
