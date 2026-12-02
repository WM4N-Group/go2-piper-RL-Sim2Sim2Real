from isaaclab.managers import EventTermCfg as EventTerm
from isaaclab.managers import SceneEntityCfg
from isaaclab.sensors import ContactSensorCfg, RayCasterCfg, patterns
from isaaclab.utils import configclass

from parkour_isaaclab.envs import ParkourManagerBasedRLEnvCfg
from parkour_isaaclab.envs.mdp import events
from parkour_isaaclab.terrains.extreme_parkour.config.parkour import GENERAL_CLIMB_TERRAINS_CFG
from parkour_tasks.default_cfg import ParkourDefaultSceneCfg, VIEWER

from .parkour_mdp_cfg import (
    ActionsCfg,
    CommandsCfg,
    EventCfg,
    ParkourEventsCfg,
    TeacherObservationsCfg,
    TeacherRewardsCfg,
    TerminationsCfg,
)


@configclass
class GeneralClimbEventCfg(EventCfg):
    """Width-aware spawn placement keeping narrow ledges inside front camera FOV."""

    reset_root_state = EventTerm(
        func=events.reset_root_state_general_climb,
        params={
            "parkour_name": "base_parkour",
            "dist_range": (0.8, 1.8),
            "extra_y_margin": 0.50,
            "max_y_offset": 1.20,
            "yaw_noise_range": (-0.35, 0.35),
        },
        mode="reset",
    )


@configclass
class GeneralClimbTeacherSceneCfg(ParkourDefaultSceneCfg):
    height_scanner = RayCasterCfg(
        prim_path="{ENV_REGEX_NS}/Robot/base/base",
        offset=RayCasterCfg.OffsetCfg(pos=(0.90, 0.0, 20.0)),
        ray_alignment="yaw",
        pattern_cfg=patterns.GridPatternCfg(resolution=0.15, size=[2.55, 1.5]),
        debug_vis=False,
        mesh_prim_paths=["/World/ground"],
    )
    contact_forces = ContactSensorCfg(
        prim_path="{ENV_REGEX_NS}/Robot/base/.*",
        history_length=2,
        track_air_time=True,
        debug_vis=False,
        force_threshold=1.0,
    )

    def __post_init__(self):
        super().__post_init__()
        self.terrain.terrain_generator = GENERAL_CLIMB_TERRAINS_CFG.copy()


@configclass
class UnitreeGo2TeacherGeneralClimbEnvCfg(ParkourManagerBasedRLEnvCfg):
    scene: GeneralClimbTeacherSceneCfg = GeneralClimbTeacherSceneCfg(num_envs=2048, env_spacing=1.0)
    observations: TeacherObservationsCfg = TeacherObservationsCfg()
    actions: ActionsCfg = ActionsCfg()
    commands: CommandsCfg = CommandsCfg()
    # Keep full hardware-friendly collision, stumble, smoothness, and top-stance rewards intact.
    rewards: TeacherRewardsCfg = TeacherRewardsCfg()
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
        self.scene.height_scanner.update_period = self.sim.dt * self.decimation
        self.scene.contact_forces.update_period = self.sim.dt * self.decimation
        self.scene.terrain.terrain_generator.curriculum = True
        self.actions.joint_pos.use_delay = False
        self.actions.joint_pos.history_length = 1
        self.events.random_camera_position = None


@configclass
class UnitreeGo2TeacherGeneralClimbEnvCfg_EVAL(UnitreeGo2TeacherGeneralClimbEnvCfg):
    viewer = VIEWER

    def __post_init__(self):
        super().__post_init__()
        self.scene.num_envs = 256
        self.episode_length_s = 22.0
        self.parkours.base_parkour.debug_vis = True
        self.commands.base_velocity.debug_vis = True
        self.scene.terrain.max_init_terrain_level = None
        if self.scene.terrain.terrain_generator is not None:
            self.scene.terrain.terrain_generator.num_rows = 5
            self.scene.terrain.terrain_generator.num_cols = 10
            self.scene.terrain.terrain_generator.random_difficulty = True
            self.scene.terrain.terrain_generator.difficulty_range = (0.0, 1.0)
        self.events.randomize_rigid_body_com = None
        self.events.randomize_rigid_body_mass = None
        self.events.push_by_setting_velocity.interval_range_s = (6.0, 6.0)
        self.commands.base_velocity.resampling_time_range = (60.0, 60.0)


@configclass
class UnitreeGo2TeacherGeneralClimbEnvCfg_PLAY(UnitreeGo2TeacherGeneralClimbEnvCfg_EVAL):
    viewer = VIEWER

    def __post_init__(self):
        super().__post_init__()
        self.episode_length_s = 60.0
        self.scene.num_envs = 16
        self.parkours.base_parkour.debug_vis = True
        self.commands.base_velocity.debug_vis = True
        if self.scene.terrain.terrain_generator is not None:
            self.scene.terrain.terrain_generator.difficulty_range = (0.5, 1.0)
        self.events.push_by_setting_velocity = None
