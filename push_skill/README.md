# `push_skill` — Standard PiPER 三方向防自碰推箱技能（泛化上帝视角 IK 教师）

基于标准版 **Go2 + Standard PiPER** 与冻结底层全向策略 **`go2_piper_hip095`**（`kp=20, kd=1.5`，`HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`），支持 **前推（`forward`）/ 左推（`left`）/ 右推（`right`）** 三方向零自碰、零机身撞箱推箱清障。

## 核心特点

- **严格箱前侧推模式（默认 `--side-mode face_forward`，亦保留 `--side-mode orbit` 绕箱正推）**：
  - 机械狗全程面朝 `+x`、**机身最前沿严格留在箱子前脸之后**（仅向反方向微移），机头深度相机 `head_depth` 全程可见箱子；
  - 机械臂双指并拢成竖直推板贴在箱体侧壁中线，推箱阶段严格锁死 6 轴臂角，靠 Go2 横向蟹行平稳把箱子推过目标距离。
- **去硬编码的泛化几何与闭环控制**（[`push_skill/teacher.py`](push_skill/teacher.py)）：
  - 基于箱体实时旋转包围盒（OBB）与 Go2 硬件前沿常数 `0.353 m` 自适应计算站位、触点与水平伸距自适应腕角（`40° ~ 74°`）；
  - 按经典防倾倒力矩准则自动限制触点高度，防止细高箱被推翻；
  - 零质量前馈的纯闭环 PI 抗扭 + 偏航优先降速 + 进度自适应推速，自动适配不同质量（`1 ~ 3 kg`）与摩擦（`0.22 ~ 0.42`）的可推箱体。
- **独立几何防自碰审计**（[`push_skill/collision.py`](push_skill/collision.py)）：实时监测自碰间隙、机身-箱体精确 OBB 距离、机身前沿余量、非指垫禁撞接触力与臂地间隙。

## 快速运行与验收

```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/push_skill

# 1. 运行全量单元测试（orbit 三方向 + 严格箱前 face_forward 左右推 + 域随机化泛化）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh -B -m unittest discover -s tests -v

# 2. 录制前推 / 左推 / 右推 720p 视频（默认严格箱前侧推）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_push.py \
  --direction all --side-mode face_forward --video-dir reports

# 3. 域随机化随机箱体盲测（尺寸 28~46 × 34~56 × 26~46 cm、歪斜 ±18°、质量 1~3 kg、摩擦 0.22~0.42）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_push.py \
  --direction all --side-mode face_forward --seed 100 --randomize-domain
```

## 已验收成果（[`reports/`](reports/)）

- **18/18（100%）大范围域随机化盲测通过**（前 6/6、左 6/6、右 6/6）：[`reports/mujoco_push_generalization_eval.json`](reports/mujoco_push_generalization_eval.json)（全 18 组自碰 `0.0 N`、机身撞箱 `0.0 Ns`、机身始终严格留在箱前 `+6.8 ~ +25.6 cm`）。
- **多随机场景泛化合集视频**：[`reports/push_generalized_showcase.mp4`](reports/push_generalized_showcase.mp4)
- **标称单向演示视频**：[`push_forward_teacher_mujoco.mp4`](reports/push_forward_teacher_mujoco.mp4) / [`push_left_side_teacher_mujoco.mp4`](reports/push_left_side_teacher_mujoco.mp4) / [`push_right_side_teacher_mujoco.mp4`](reports/push_right_side_teacher_mujoco.mp4)
