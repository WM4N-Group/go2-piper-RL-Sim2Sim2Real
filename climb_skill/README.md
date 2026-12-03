# Go2 + Standard PiPER 通用视觉攀爬技能包 (`climb_skill`)

完全自包含的纯视觉通用攀爬技能包（自带最新 `GeneralClimb` 纯视觉学生 `model_7498.pt` 导出的部署权重及标准 Go2+PiPER 的 MuJoCo / Isaac 模型，**零外部仓库依赖、支持零 PyTorch 纯 ONNX 部署**）：
- **纯机头深度相机感知**：仅需前向 D435i 深度图（`10 Hz`，`58×87`）+ 本体 IMU/关节角/足端接触，**零特权状态**，无需外部定位或路标；
- **全地形多形态通用攀爬与登顶停稳**：单策略同时覆盖：
  - **高单台阶 / 窄箱子**：`10 ~ 35 cm`（含 `60 cm` 窄台自动居中对正与登顶刹停）；
  - **多级大平台**：`10 ~ 35 cm × 2~3` 级连续攀爬（如 `35 cm × 2 = 70 cm` 总高）；
  - **多级楼梯**：`6 ~ 20 cm × 3~8` 级（支持 `15°` 斜角起步自动回正）；
- **与 `nav_skill` / `locomotion_policy` / `door_skill` / `push_skill` 天然无缝对齐**：同一 `go2_piper_standard` 模型、同一腿部 PD（`kp=20.0, kd=1.5`）、同一 `0.095 m` 站姿与 `0.30 m` 站高，**PiPER 机械臂全程锁定在 `HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`**；
- **同时提供 MuJoCo 与 Isaac Lab 两个完全独立的仿真环境入口**。

---

## 目录结构

```text
/workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/
├── climb_skill/
│   ├── __init__.py          # 对外导出 ClimbSkill, ClimbState, ClimbConfig 等
│   ├── contract.py          # 统一常量（LEGS/ARMS 顺序、HOME_ARM、HOME_LEGS、PD、相机内参）
│   ├── depth.py             # 深度图预处理（纯 NumPy 裁剪/双三次缩放/归一化 + 10 Hz 滞后缓冲）
│   └── skill.py             # ClimbSkill 主类（支持纯 ONNX 与 TorchScript 双后端）
├── policy/                  # 自包含部署权重（基于 general_climb_student_model_7498.pt 导出）
│   ├── policy.pt            # TorchScript 策略网络（内置速度估计器）
│   ├── depth_latest.pt      # TorchScript 深度编码器（CNN + GRU 时序记忆）
│   ├── policy.onnx          # ONNX 策略网络（JIT vs ONNX 误差 5.72e-6）
│   ├── depth_latest.onnx    # ONNX 循环深度编码器（显式 GRU h_in/h_out，20步误差 1.68e-6，零 PyTorch）
│   └── climb_contract.json  # 完整契约与来源元数据
├── assets/
│   ├── mujoco/              # 标准 Go2+PiPER MJCF（含精确对齐的 d435i_camera）
│   └── isaac/               # 标准 Go2+PiPER USD（go2_piper_standard.usd + configuration/）
├── sim/
│   ├── stairs_scene.py      # MuJoCo XML 与 Isaac Lab Trimesh 通用台阶/平台/楼梯生成器
│   ├── mujoco_climb.py      # MuJoCo 纯视觉攀爬仿真（--suite / --general-suite / --viewer / --video）
│   └── isaac_climb.py       # Isaac Lab 完全独立视觉攀爬仿真（无需 Isaaclab_Parkour）
├── tests/
│   └── test_climb_skill.py  # 单元测试 + 零 PyTorch 校验 + MuJoCo 多形态端到端验收
├── reports/                 # 实测报告与演示视频（13 项全地形 MuJoCo 报告、合集视频与关键帧总览）
└── training/                # 自包含 Isaac Lab 训练与视觉蒸馏工程（含通用爬升 10~35cm 完整任务与断点）
    ├── parkour_isaaclab/    # 地形生成器（楼梯 + 通用多形态爬升）、MDP 奖励/引导/事件
    ├── parkour_tasks/       # Gym 任务注册（Isaac-Stairs-* 与 Isaac-GeneralClimb-*）
    ├── scripts/rsl_rl/      # train.py、play.py、exporter.py、export_depth_onnx.py
    ├── checkpoints/         # 最新通用攀爬 Teacher/Student 权重（Git LFS）
    └── README.md            # 详细训练配置与一键启动命令
```

---

## Python 调用示例

```python
from climb_skill import ClimbSkill, ClimbState

skill = ClimbSkill()   # 默认在 CPU 上自动加载纯 ONNX (policy.onnx + depth_latest.onnx)，零 PyTorch 依赖
skill.reset()
skill.set_speed(0.45)  # 期望爬楼前向速度 [0.30, 0.60] m/s

# 50 Hz 控制循环（每 5 步 = 10 Hz 传入一帧深度图即可）
leg_q_target, arm_q_target, info = skill.step(
    state,
    depth_image=raw_depth_60x106,  # 单位米；MuJoCo z-buffer 传 depth_is_zplane=True，欧氏距离传 False
    depth_is_zplane=True,
)
tau_leg = skill.compute_leg_torque(leg_q_target, state.leg_pos, state.leg_vel)
```

---

## 仿真与验收命令（统一使用全局 `/workspace/isaaclab/_isaac_sim/python.sh`）

### 1. MuJoCo 纯视觉 Sim2Sim 通用攀爬与爬楼梯
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill

# 运行 13 项全地形纯 ONNX 验收（4 组楼梯 + 6 组 20~35cm 宽/窄单台 + 3 组两级多平台）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py --headless --backend onnx --general-suite

# 运行 4 组楼梯纯 ONNX 验收（10cm / 14cm斜角15° / 16cm / 18cm，各 6 级）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py --headless --backend onnx --suite

# 自定义 35 cm × 60 cm 窄高台并录制带实时深度画中画的视频
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py \
  --num-steps 1 --step-height 0.35 --stair-width 0.60 --wider-top-extra 0.0 --top-len 2.6 \
  --seconds 10 --headless --video reports/custom_ledge35.mp4

# 交互 GUI 视图观看
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py --step-height 0.16 --num-steps 6 --viewer
```

### 2. Isaac Lab 独立纯视觉爬楼梯仿真
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill

# 无头运行 16cm x 6 级楼梯验证
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_climb.py \
  --step-height 0.16 --num-steps 6 --start-yaw-deg 10 --headless --device cuda:0
```

### 3. 运行单元测试与 MuJoCo 端到端验收
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh -m unittest discover -s tests -v
```

---

## 已验证效果与演示视频

- **MuJoCo 纯 ONNX（零 PyTorch）13 项全地形 Sim2Sim 全通过**（报告 [mujoco_general_climb_suite_onnx.json](reports/mujoco_general_climb_suite_onnx.json)，**13/13 四足登顶停稳、`v=0.00 m/s`、`0` 次摔倒**）：
  - **多级楼梯（4/4）**：`10 cm / 14 cm@15°斜入 / 16 cm / 18 cm × 6 级`（最高 `1.08 m`），全部稳停在 `dz = +0.29 ~ +0.30 m`（单独楼梯报告：[mujoco_climb_suite.json](reports/mujoco_climb_suite.json) / [mujoco_climb_suite_onnx.json](reports/mujoco_climb_suite_onnx.json)）；
  - **单台阶与窄箱子（6/6）**：`20 / 25 / 30 / 35 cm` 宽台、`25 cm × 60 cm` 与 **`35 cm × 60 cm` 窄高台** 全部四足稳登顶停稳；
  - **两级大平台（3/3）**：`25 cm × 2`（`50 cm`）、`30 cm × 2`（`60 cm`）、**`35 cm × 2`（`70 cm` 总高）** 连续爬升登顶停稳。
- **8 场景合集演示视频（含 D435i 深度画中画）**：[mujoco_general_climb_showcase.mp4](reports/mujoco_general_climb_showcase.mp4)
- **关键帧总览**：[MuJoCo 8 场景拼图](reports/mujoco_general_climb_keyframes.png) / [Isaac Lab 6 边界地形拼图](reports/isaac_general_climb_keyframes.png)

![MuJoCo 通用攀爬 8 场景关键帧](reports/mujoco_general_climb_keyframes.png)
