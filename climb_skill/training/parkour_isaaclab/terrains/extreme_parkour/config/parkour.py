from parkour_isaaclab.terrains.parkour_terrain_generator_cfg import ParkourTerrainGeneratorCfg
from parkour_isaaclab.terrains.extreme_parkour import * 

EXTREME_PARKOUR_TERRAINS_CFG = ParkourTerrainGeneratorCfg(
    size=(16.0, 4.0),
    border_width=20.0,
    num_rows=10,
    num_cols=40,
    horizontal_scale=0.08, ## original scale is 0.05, But Computing issue in IsaacLab see this issue in https://github.com/isaac-sim/IsaacLab/issues/2187
    vertical_scale=0.005,
    slope_threshold=1.5,
    difficulty_range=(0.0, 1.0),
    use_cache=False,
    curriculum= True,
    sub_terrains={
        "parkour_gap": ExtremeParkourGapTerrainCfg(
                        proportion=0.2,
                        apply_roughness=True,
                        x_range = (0.8, 1.5),
                        half_valid_width = (0.6, 1.2),
                        gap_size = '0.1 + 0.7*difficulty'
                        ),
        "parkour_hurdle": ExtremeParkourHurdleTerrainCfg(
                        proportion=0.2,
                        apply_roughness=True,
                        x_range = (1.2, 2.2),
                        half_valid_width = (0.4,0.8),
                        hurdle_height_range= '0.1+0.1*difficulty, 0.15+0.25*difficulty'
                        ),
        "parkour_flat": ExtremeParkourHurdleTerrainCfg(
                        proportion=0.2,
                        apply_roughness=True,
                        apply_flat=True,
                        x_range = (1.2, 2.2),
                        half_valid_width = (0.4,0.8),
                        hurdle_height_range= '0.1+0.1*difficulty, 0.15+0.15*difficulty'
                        ),
        "parkour_step": ExtremeParkourStepTerrainCfg(
                        proportion=0.2,
                        apply_roughness=True,
                        x_range = (0.3,1.5),
                        half_valid_width = (0.5, 1),
                        step_height = '0.1 + 0.35*difficulty'
                        ),
        "parkour": ExtremeParkourTerrainCfg(
                        proportion=0.2,
                        apply_roughness=True,
                        x_range  = '-0.1, 0.1+0.3*difficulty',
                        y_range  = '0.2, 0.3+0.1*difficulty',
                        stone_len  = '0.9 - 0.3*difficulty, 1 - 0.2*difficulty',
                        incline_height = '0.25*difficulty',
                        last_incline_height = 'incline_height + 0.1 - 0.1*difficulty'
                        ),
        "parkour_demo": ExtremeParkourDemoTerrainCfg(
                        proportion=0.0,
                        apply_roughness=True,
                        ),

    },
)


STAIRS_PARKOUR_TERRAINS_CFG = ParkourTerrainGeneratorCfg(
    size=(14.0, 6.0),
    border_width=20.0,
    num_rows=10,
    num_cols=10,
    horizontal_scale=0.08,
    vertical_scale=0.005,
    slope_threshold=1.5,
    difficulty_range=(0.0, 1.0),
    use_cache=False,
    curriculum=True,
    num_goals=8,
    sub_terrains={
        "parkour_stairs": ExtremeParkourStairsTerrainCfg(
            proportion=1.0,
            apply_roughness=False,
            platform_len=5.0,
            step_height="0.06 + 0.14 * difficulty",
            step_depth_range=(0.24, 0.36),
            num_steps_range=(5, 8),
            half_valid_width=(1.2, 2.5),
            y_range=(-0.4, 0.4),
        ),
    },
)


GENERAL_CLIMB_TERRAINS_CFG = ParkourTerrainGeneratorCfg(
    size=(14.0, 6.0),
    border_width=20.0,
    num_rows=10,
    num_cols=20,
    horizontal_scale=0.08,
    vertical_scale=0.005,
    slope_threshold=1.5,
    difficulty_range=(0.0, 1.0),
    use_cache=False,
    curriculum=True,
    num_goals=8,
    sub_terrains={
        "climb_single_step": ExtremeParkourGeneralClimbTerrainCfg(
            proportion=0.40,
            apply_roughness=False,
            platform_len=3.8,
            step_height="0.10 + 0.25 * difficulty",
            step_depth_range=(1.0, 1.8),
            num_steps_range=(1, 1),
            narrow_width_range=(0.50, 1.40),
            wide_width_range=(1.40, 4.00),
            narrow_prob=0.55,
            top_len_range=(1.0, 4.0),
            allow_open_top_landing=True,
            allow_wider_top_landing=False,
            y_range=(-0.5, 0.5),
        ),
        "climb_multi_platform": ExtremeParkourGeneralClimbTerrainCfg(
            proportion=0.30,
            apply_roughness=False,
            platform_len=3.6,
            step_height="0.10 + 0.25 * difficulty",
            step_depth_range=(1.0, 1.8),
            num_steps_range=(2, 3),
            narrow_width_range=(0.50, 1.40),
            wide_width_range=(1.40, 4.00),
            narrow_prob=0.50,
            top_len_range=(1.0, 3.5),
            allow_open_top_landing=True,
            allow_wider_top_landing=False,
            y_range=(-0.5, 0.5),
        ),
        "climb_stairs": ExtremeParkourGeneralClimbTerrainCfg(
            proportion=0.30,
            apply_roughness=False,
            platform_len=3.8,
            step_height="0.06 + 0.14 * difficulty",
            step_depth_range=(0.24, 0.36),
            num_steps_range=(3, 8),
            narrow_width_range=(0.50, 1.40),
            wide_width_range=(1.40, 4.00),
            narrow_prob=0.45,
            top_len_range=(1.0, 4.0),
            allow_open_top_landing=True,
            allow_wider_top_landing=True,
            y_range=(-0.5, 0.5),
        ),
    },
)