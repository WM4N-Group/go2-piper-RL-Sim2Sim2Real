# Go2 + Standard PiPER RL Sim2Sim2Real (`zyh`)

本分支目前仅保留已重构并完成 MuJoCo + Isaac Lab 双仿真验收的两个核心目录（后续视觉爬楼梯策略训练完成后将新增 `climb_skill/`）：

| 目录 | 定位与内容 | 详细文档 |
| --- | --- | --- |
| **`locomotion_policy/`** | Go2 + 标准 PiPER 底层全向盲走策略（最新 `hip095` `0.095 m` 腿距，支持五维指令 `[vx, vy, wz, pitch, Δheight]` + 机械臂六轴运动抗扰动），包含最新导出权重、Isaac Lab 完整训练/键盘控制脚本、MuJoCo 键盘控制/10 项验收脚本以及 `old_policy/`（`v2` / `v5` 最终导出权重归档） | [`locomotion_policy/README.md`](locomotion_policy/README.md) |
| **`nav_skill/`** | 基于 `locomotion_policy` 封装的**完全自包含导航技能包**（自带策略权重与标准 Go2+PiPER 的 MuJoCo XML / Isaac USD，零外部目录依赖）。机械臂全程锁定在与爬楼梯一致的收臂姿态 `HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`，提供速度接口 `set_velocity` 与两阶段位置到点接口 `set_goal(x, y, yaw=None, frame="world"\|"robot")`，并提供 MuJoCo / Isaac Lab 双仿真入口与自动化验收测试 | [`nav_skill/README.md`](nav_skill/README.md) |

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

两个目录共用全局 Isaac Sim Python 环境（如 `/workspace/isaaclab/_isaac_sim/python.sh`，无需额外 `.venv`；运行 MuJoCo 与 ONNX 推理需安装 `mujoco` 与 `onnxruntime`）。

### 1. 安装底层训练包（仅需在跑 Isaac Lab 训练或 `locomotion_policy` Isaac 脚本时执行一次）

```bash
/workspace/isaaclab/_isaac_sim/python.sh -m pip install --no-deps --no-build-isolation \
  -e locomotion_policy/source/locomanipulation_teleop_isaaclab
```

### 2. `locomotion_policy` 底层策略键盘控制与验证

```bash
cd locomotion_policy

# JIT vs ONNX 导出数值一致性校验
/workspace/isaaclab/_isaac_sim/python.sh scripts/validate_export.py --policy policies/go2_piper_hip095

# MuJoCo 键盘控制（W/S/A/D/Q/E/I/K/U/O/0，默认收臂，加 --arm-motion 测试动臂抗扰）
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py --keyboard

# MuJoCo 10 项平地自动化验收
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py --headless --suite --seconds 10

# Isaac Lab 键盘控制
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/play_isaac_keyboard.py --task Go2-Piper-Standard-Flat-v0
```

### 3. `nav_skill` 导航技能仿真与验收

```bash
cd nav_skill

# 单元测试 + MuJoCo 速度/位置端到端验收
/workspace/isaaclab/_isaac_sim/python.sh -m unittest discover -s tests -v

# MuJoCo 位置导航（走到世界坐标 (1.2, 0.4) 并摆正朝向 0.5 rad）
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_nav.py \
  --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach

# Isaac Lab 独立位置导航
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_nav.py \
  --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach
```

---

## 历史目录与旧版本说明

本分支此前包含的旧版目录（`asset/`、旧版 `climb_skill/`、`push_skill/`、旧 `nav_skill/`、`nav_skill2/`、旧 `mujoco/`、`history/`）均与当前标准 Go2+PiPER 策略无代码或资产依赖，为保持仓库整洁已从当前工作树移除。

所有旧目录与权重仍完整保留在 Git 历史提交 **`340d7d8`** 中，如需查阅或恢复任意历史目录，可直接执行：

```bash
# 查看历史目录
git ls-tree --name-only 340d7d8

# 按需从历史提交检出单个目录（示例：恢复 push_skill）
git checkout 340d7d8 -- push_skill
```

---

## 后续计划

- 新增 **`climb_skill/`**：集成新版视觉爬楼梯策略（与当前 `locomotion_policy` / `nav_skill` 使用完全一致的 `go2_piper_standard` 模型、`0.095 m` 站姿与 `HOME_ARM` 收臂姿态，实现平地导航与爬楼梯平滑切换）。
