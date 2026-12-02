# Go2 + Standard PiPER RL Sim2Sim2Real (`zyh`)

本分支目前包含三个完全对齐、已完成 MuJoCo + Isaac Lab 双仿真验收的核心目录（统一采用 `go2_piper_standard` 模型、腿部 PD `20.0 / 1.5`、`0.095 m` 站姿与 `HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)` 收臂姿态，便于平地导航与爬楼梯无缝切换）：

| 目录 | 定位与内容 | 详细文档 |
| --- | --- | --- |
| **`locomotion_policy/`** | Go2 + 标准 PiPER 底层全向盲走策略（最新 `hip095` `0.095 m` 腿距，支持五维指令 `[vx, vy, wz, pitch, Δheight]` + 机械臂六轴运动抗扰动），包含最新导出权重、Isaac Lab 完整训练/键盘控制脚本、MuJoCo 键盘控制/10 项验收脚本以及 `old_policy/`（`v2` / `v5` 最终导出权重归档） | [`locomotion_policy/README.md`](locomotion_policy/README.md) |
| **`nav_skill/`** | 基于 `locomotion_policy` 封装的**完全自包含导航技能包**（自带策略权重与标准 Go2+PiPER 的 MuJoCo XML / Isaac USD，零外部目录依赖）。机械臂全程锁定 `HOME_ARM`，提供速度接口 `set_velocity` 与两阶段位置到点接口 `set_goal(x, y, yaw=None, frame="world"\|"robot")`，含 MuJoCo / Isaac Lab 双仿真与自动化验收 | [`nav_skill/README.md`](nav_skill/README.md) |
| **`climb_skill/`** | 基于深度相机视觉蒸馏的**完全自包含爬升/爬楼梯技能包**（现版 `model_9099.pt` 部署权重支持 `6 ~ 20 cm`、`5 ~ 8` 级楼梯双仿真零样本登顶停稳，零外部依赖；同时在 `climb_skill/training/` 内置完整自包含 Isaac Lab 训练/蒸馏源码、热启动权重及新版 `10 ~ 35 cm` 通用多形态爬升任务） | [`climb_skill/README.md`](climb_skill/README.md) / [`training/README.md`](climb_skill/training/README.md) |

---

## 克隆与 Git LFS

仓库中的模型权重与演示视频（`*.pt`、`*.pth`、`*.jit`、`*.onnx`、`*.mp4`）使用 Git LFS 存储，克隆后请确保已安装并拉取 LFS 对象：

```bash
git clone --branch zyh https://github.com/WM4N-Group/go2-piper-RL-Sim2Sim2Real.git
cd go2-piper-RL-Sim2Sim2Real
git lfs install
git lfs pull
```

---

## 快速运行（统一使用全局 Isaac Sim Python）

三个目录共用全局 Isaac Sim Python 环境（如 `/workspace/isaaclab/_isaac_sim/python.sh`，无需额外 `.venv`；运行 MuJoCo 与 ONNX 推理需安装 `mujoco` 与 `onnxruntime`）。

### 1. 安装底层训练包（仅需在跑 `locomotion_policy` Isaac 训练或键盘脚本时执行一次）

```bash
/workspace/isaaclab/_isaac_sim/python.sh -m pip install --no-deps --no-build-isolation \
  -e locomotion_policy/source/locomanipulation_teleop_isaaclab
```

### 2. `locomotion_policy` 底层策略

```bash
cd locomotion_policy
/workspace/isaaclab/_isaac_sim/python.sh scripts/validate_export.py --policy policies/go2_piper_hip095
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py --headless --suite --seconds 10
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/play_isaac_keyboard.py --task Go2-Piper-Standard-Flat-v0
```

### 3. `nav_skill` 导航技能

```bash
cd nav_skill
/workspace/isaaclab/_isaac_sim/python.sh -m unittest discover -s tests -v
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_nav.py --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_nav.py  --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach
```

### 4. `climb_skill` 视觉爬楼梯与通用爬升训练

```bash
cd climb_skill
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh -m unittest discover -s tests -v
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py --headless --suite
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_climb.py --step-height 0.16 --num-steps 6 --start-yaw-deg 10 --headless --device cuda:0

# 安装 climb_skill 自包含训练包（仅需执行一次）
/workspace/isaaclab/_isaac_sim/python.sh -m pip install --no-deps --no-build-isolation \
  -e training -e training/parkour_tasks
```

---

## 历史目录与旧版本说明

本分支此前包含的旧版目录（`asset/`、旧版 `climb_skill/`、`push_skill/`、旧 `nav_skill/`、`nav_skill2/`、旧 `mujoco/`、`history/`）均与当前标准 Go2+PiPER 策略无代码或资产依赖，已从当前工作树移除，完整历史仍保留在提交 **`340d7d8`** 中，随时可按需检出：

```bash
git ls-tree --name-only 340d7d8
git checkout 340d7d8 -- push_skill
```
