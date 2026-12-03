# Go2 + Standard PiPER 爬升与爬楼梯训练工程 (`climb_skill/training`)

本目录包含完整的 Isaac Lab 强化学习（Teacher）与深度视觉蒸馏（Student）训练代码，**完全自包含在 `climb_skill/` 内**，机器人模型直接复用上级目录的 `../assets/isaac/go2_piper_standard.usd`（零外部仓库依赖）。

---

## 目录说明

- `parkour_isaaclab/`：地形生成器、MDP 观测/奖励/事件与动作延迟封装
  - 旧版纯楼梯地形：`STAIRS_PARKOUR_TERRAINS_CFG`（保留不动）
  - **新版通用多形态爬升地形**：`GENERAL_CLIMB_TERRAINS_CFG`（[parkour.py](parkour_isaaclab/terrains/extreme_parkour/config/parkour.py)）
- `parkour_tasks/`：Gym 任务注册与环境/算法配置
  - 旧版任务（保持兼容）：`Isaac-Stairs-{Teacher,Student}-Go2-Piper-{v0,Eval-v0,Play-v0}`
  - **新版通用爬升任务**：`Isaac-GeneralClimb-{Teacher,Student}-Go2-Piper-{v0,Eval-v0,Play-v0}`
- `scripts/rsl_rl/`：训练（`train.py`）、可视化与导出（`play.py` / `exporter.py`）脚本
- `checkpoints/`（Git LFS 托管，旧版纯楼梯断点保留在 Git 历史 `b61dcdb` 中）：
  - `general_climb_teacher_model_4999.pt`（`9.9 MB`）：通用多形态爬升（10~35 cm）Teacher 最终权重（5000 iter，可直接用于后续精修热启动）
  - `general_climb_student_model_7498.pt`（`45 MB`）：通用多形态爬升纯视觉 Student 最终权重（2500 iter，`align_estimator=True` + 余弦退火，`policy/` 部署权重即由此导出）
- `docs/general_climb_terrains_preview.png`：三类通用爬升地形的难度/宽窄/长度预览图

---

## 新版“通用爬升 (`Isaac-GeneralClimb-*`)”设计要点

| 地形子类型 | 占比 | 级数 | 单级高度课程 | 台面宽度（窄/宽均衡采样） | 顶台前后长度 |
| --- | --- | --- | --- | --- | --- |
| **单级高台 / 大箱子** (`climb_single_step`) | `40%` | `1` 级 | **`10 cm → 35 cm`** | `0.50 m → 4.0 m` | `1.0 m → 4.0 m`（含有限长箱子与开放平台） |
| **多级大平台** (`climb_multi_platform`) | `30%` | `2 ~ 3` 级（中间平台长 `1.0 ~ 1.8 m`） | **`10 cm → 35 cm`** | `0.50 m → 4.0 m` | `1.0 m → 3.5 m`（仅最后一级触发停稳） |
| **普通多级楼梯** (`climb_stairs`) | `30%` | `3 ~ 8` 级（踏面 `24 ~ 36 cm`） | `6 cm → 20 cm` | `0.50 m → 4.0 m` | `1.0 m → 4.0 m`（宽窄楼梯全覆盖） |

关键机制：
- **宽度自适应对正**：台面窄时自动瞄准台面中心线对正爬升；台面宽时保持走廊直行，避免歪斜；
- **多级大平台连续爬升**：中间平台（`1.0 ~ 1.8 m`）在视野内可见下一级时不提前停稳，仅在爬上最后一级且前方无更高台阶时刹车停死；若两级间隔超过相机视野（如 `3 ~ 5 m`），停稳后交回 `nav_skill` 走过去再触发下一次爬升；
- **硬件友好型柔和约束**：保留机身/大腿/小腿/机械臂碰撞惩罚、防踢踏面惩罚与动作平滑项，PiPER 机械臂全程锁定 `HOME_ARM = (0, 1.0, -1.2, 0, 0.2, 0)`，登顶站姿与 `nav_skill` 对齐；
- **视觉学生阶段升级**：开启 `align_estimator=True`（学生训练时改用速度估计器输出并同步微调估计器，消除训练/部署落差）及余弦学习率衰减（`8e-4 → 2e-4`）。

![通用多形态爬升地形预览](docs/general_climb_terrains_preview.png)

---

## 安装与训练命令（使用全局 `/workspace/isaaclab/_isaac_sim/python.sh`）

### 1. 首次安装可编辑训练包（新机器克隆后执行一次）

```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/training
/workspace/isaaclab/_isaac_sim/python.sh -m pip install --no-deps --no-build-isolation -e . -e parkour_tasks
```

### 2. 阶段 1：通用爬升老师策略热启动全速训练（建议空闲显存 `>= 12 GiB` 时开 `2048` 环境）

```bash
tmux new -s general_climb_teacher
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/training
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/train.py \
  --task Isaac-GeneralClimb-Teacher-Go2-Piper-v0 \
  --headless --device cuda:0 --num_envs 2048 --max_iterations 5000 \
  --warm_start checkpoints/general_climb_teacher_model_4999.pt \
  --run_name general_climb_v1 \
  --kit_args="--/app/extensions/fswatcher/enabled=false --/rtx/mdltranslator/enableFileWatch=false" \
  2>&1 | tee general_climb_teacher.log
```

*(若显存紧张在 `8 ~ 10 GiB` 左右，可将 `--num_envs` 改为 `1024`；若从已有通用爬升断点续训，将 `--warm_start` 改为 `--resume --checkpoint <path>`。)*

### 3. 阶段 2：深度视觉学生蒸馏（同时继承新老师动作 + 老学生深度视觉编码器）

等阶段 1 老师收敛验收后，将 `<NEW_TEACHER_CKPT>` 替换为新老师权重路径：

```bash
tmux new -s general_climb_student
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/training
PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/train.py \
  --task Isaac-GeneralClimb-Student-Go2-Piper-v0 \
  --headless --device cuda:0 --num_envs 128 --max_iterations 2500 \
  --checkpoint <NEW_TEACHER_CKPT> \
  --init_depth_checkpoint checkpoints/general_climb_student_model_7498.pt \
  --run_name general_climb_student_v1 \
  --kit_args="--/app/extensions/fswatcher/enabled=false --/rtx/mdltranslator/enableFileWatch=false" \
  2>&1 | tee general_climb_student.log
```

### 4. 可视化验收与导出部署权重

```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/training
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/play.py \
  --task Isaac-GeneralClimb-Student-Go2-Piper-Play-v0 \
  --headless --device cuda:0 --checkpoint <NEW_STUDENT_CKPT> \
  --kit_args="--/app/extensions/fswatcher/enabled=false --/rtx/mdltranslator/enableFileWatch=false"
```
