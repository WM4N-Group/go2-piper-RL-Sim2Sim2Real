# `door_skill` — Standard PiPER 物理夹持开门技能（泛化上帝视角 IK 教师）

基于标准版 **Go2 + Standard PiPER** 与冻结底层全向策略 **`go2_piper_hip095`**（`kp=20, kd=1.5`，`HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`），实现**零焊接、零吸附、真实双指接触下压执手解锁 → 把门推开至 `85°~95°` → 松爪收臂回 `HOME_ARM` → 沿门洞中线穿过**的完整物理开门技能。

## 核心特点

- **完全自包含标准版 PiPER 可开合双指模型**（[`door_skill/assets_builder.py`](door_skill/assets_builder.py)）：直接由仓库内 `locomotion_policy/sim2sim/assets/go2_piper_standard.xml` 派生 `joint7/joint8` 对称滑轨双指夹爪（`0 ~ 70 mm`）与机头/腕部双深度相机（`head_depth` + `wrist_depth`），零 Piper L 或外部私有包依赖。
- **门框坐标系无关的泛化 9 阶段 6D IK 教师**（[`door_skill/teacher.py`](door_skill/teacher.py)）：
  - 整套门/门框/执手/物理门锁挂在可任意平移旋转的 `door_frame` 下，支持任意门位置 `(door_x, door_y)` 与偏角 `door_yaw_rad`；
  - 把手高度自适应站距（覆盖 `0.74 ~ 0.94 m`）与闭环自适应推门前瞻角（自动应对重门与高阻尼铰链）；
  - 保留 10 维残差接口，便于后续叠加残差 PPO 与双深度 DAgger 纯视觉蒸馏。

## 快速运行与验收

```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/door_skill

# 1. 运行单元测试（夹爪对称性 + 标称开门 + 随机斜门重门）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh -B -m unittest discover -s tests -v

# 2. 单次标称开门并录制 720p 视频（右上角附机头 + 腕部双深度预览）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_door.py \
  --seed 0 --no-randomize --video reports/door_teacher_mujoco.mp4

# 3. 12 组大范围域随机化盲测（门偏角 ±20°、门宽 0.80~1.05 m、把手高 0.74~0.94 m、门重 6~15 kg）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_door.py \
  --episodes 12 --seed 100 --max-seconds 46 --randomize-domain \
  --report reports/mujoco_door_generalization_eval.json
```

## 已验收成果（[`reports/`](reports/)）

- **12/12（100%）大范围域随机化盲测通过**：[`reports/mujoco_door_generalization_eval.json`](reports/mujoco_door_generalization_eval.json)（耗时 `17.5 ~ 19.8 s`，全部物理下压 `36.5°~37.9°` 解锁、开门 `85.2°~94.7°` 并正中穿过斜门洞）。
- **多随机场景泛化合集视频**：[`reports/door_generalized_showcase.mp4`](reports/door_generalized_showcase.mp4)
- **标称单回合演示视频**：[`reports/door_teacher_mujoco.mp4`](reports/door_teacher_mujoco.mp4)
