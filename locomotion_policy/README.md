# Go2 + Standard PiPER 底层运动控制策略 (`locomotion_policy`)

本目录保存 Go2 + 标准 PiPER 的底层全向盲走策略（支持五维指令 `[vx, vy, wz, pitch, Δheight]` + 机械臂六轴运动抗扰动），包含最新权重、Isaac Lab 训练/键盘脚本、MuJoCo 键盘/验证脚本以及旧策略归档。

**统一使用全局 Isaac Sim Python**：`/workspace/isaaclab/_isaac_sim/python.sh`（不再需要独立 `.venv`）。

---

## 目录结构

```text
/workspace/project/go2-piper-RL-Sim2Sim2Real/locomotion_policy/
├── policies/
│   └── go2_piper_hip095/        # 最新生效底层策略（0.095m 腿距，policy.onnx / policy.pt / model_16998.pt）
├── old_policy/                  # 旧策略归档（v2、v5_hip012、hip095 中间训练记录）
├── sim2sim/
│   ├── assets/                  # 标准 Go2+PiPER MuJoCo 模型（go2_piper_standard.xml, scene_flat/rough.xml）
│   ├── mujoco_state.py
│   ├── standard_runtime.py
│   └── play_mujoco_keyboard.py  # MuJoCo 键盘控制 / 无头评估 / 10 项验收 / 录屏
├── scripts/
│   ├── rsl_rl/
│   │   ├── train.py             # Isaac Lab 强化学习训练与续训
│   │   ├── play.py              # Isaac Lab 导出（JIT/ONNX）与定量评估
│   │   └── play_isaac_keyboard.py # Isaac Lab 视口键盘控制 / 无头评估 / 录屏
│   ├── assets/                  # MJCF / 机械臂运动图库 / USD 生成脚本
│   └── validate_export.py       # JIT vs ONNX 数值一致性校验
├── source/locomanipulation_teleop_isaaclab/  # Isaac Lab 训练扩展包与 USD 模型
├── config/                      # arm_motion_library.json, legacy7999_training.json
├── policy_contract.py / motion.py / legacy_features.py
├── tests/ & reports/
```

---

## 常用命令（全局环境直接运行）

### 1. MuJoCo 键盘控制与 10 项测试
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/locomotion_policy

# GUI 键盘控制（W/S 前后, A/D 左右, Q/E 转向, I/K 俯仰, U/O 身高, 0 归零；默认收臂，加 --arm-motion 测试动臂抗扰）
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py --keyboard

# 无头运行 10 项平地自动化测试套
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py --headless --suite --seconds 10

# 无头指定指令并录制视频
/workspace/isaaclab/_isaac_sim/python.sh sim2sim/play_mujoco_keyboard.py \
  --headless --commands 0.3 0 0 0 0 --seconds 8 --video reports/mujoco_forward.mp4
```

### 2. Isaac Lab 键盘控制与无头评估
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/locomotion_policy

# GUI 视口键盘控制（W/S/A/D/Q/E/I/K/U/O/0，默认收臂，加 --arm-motion 测试动臂抗扰）
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/play_isaac_keyboard.py --task Go2-Piper-Standard-Flat-v0

# 无头评估指定指令
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/play_isaac_keyboard.py \
  --task Go2-Piper-Standard-Flat-v0 --headless --commands 0.3 0 0 0 0 --steps 300
```

### 3. 继续微调 / 重新训练
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/locomotion_policy

# 基于最新权重续训微调
/workspace/isaaclab/_isaac_sim/python.sh scripts/rsl_rl/train.py \
  --task Go2-Piper-Standard-Rough-v0 --num_envs 2048 --resume \
  --checkpoint /workspace/project/go2-piper-RL-Sim2Sim2Real/locomotion_policy/policies/go2_piper_hip095/model_16998.pt \
  --headless --device cuda:1
```
