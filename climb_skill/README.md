# Go2 + Standard PiPER 视觉爬楼梯技能包 (`climb_skill`)

完全自包含的纯视觉爬楼梯技能包（自带最新 `model_9099.pt` 导出的部署权重及标准 Go2+PiPER 的 MuJoCo / Isaac 模型，**零外部仓库依赖**）：
- **纯机头深度相机感知**：仅需前向 D435i 深度图（`10 Hz`，`58×87`）+ 本体 IMU/关节角/足端接触，**零特权状态**，无需外部定位或路标；
- **全范围楼梯与登顶停稳**：训练覆盖 `6 ~ 20 cm` 单级高度、`5 ~ 8` 级（最高总高 `1.60 m`），支持斜角对正、逐级登梯与登顶后自动减速停稳；
- **与 `nav_skill` / `locomotion_policy` 天然无缝对齐**：同一 `go2_piper_standard` 模型、同一腿部 PD（`kp=20.0, kd=1.5`）、同一 `0.095 m` 站姿与 `0.30 m` 站高，**PiPER 机械臂全程锁定在 `HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`**，方便与 `nav_skill` 之间直接切换；
- **同时提供 MuJoCo 与 Isaac Lab 两个完全独立的仿真环境入口**。

---

## 目录结构

```text
/workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill/
├── climb_skill/
│   ├── __init__.py          # 对外导出 ClimbSkill, ClimbState, ClimbConfig 等
│   ├── contract.py          # 统一常量（LEGS/ARMS 顺序、HOME_ARM、HOME_LEGS、PD、相机内参）
│   ├── depth.py             # 深度图预处理（裁剪/双三次缩放/归一化 + 10 Hz 两帧滞后缓冲）
│   └── skill.py             # ClimbSkill 主类（reset / set_speed / step / compute_leg_torque）
├── policy/                  # 自包含部署权重（基于 model_9099.pt 导出）
│   ├── policy.pt            # TorchScript 策略网络（内置速度估计器）
│   ├── depth_latest.pt      # TorchScript 深度编码器（CNN + GRU 时序记忆）
│   ├── policy.onnx          # ONNX 策略网络（JIT vs ONNX 误差 2.86e-6）
│   ├── depth_latest.onnx    # ONNX 循环深度编码器（显式 GRU h_in/h_out，20步误差 2.98e-7，零 PyTorch）
│   └── climb_contract.json  # 完整契约与来源元数据
├── assets/
│   ├── mujoco/              # 标准 Go2+PiPER MJCF（含精确对齐的 d435i_camera）
│   └── isaac/               # 标准 Go2+PiPER USD（go2_piper_standard.usd + configuration/）
├── sim/
│   ├── stairs_scene.py      # MuJoCo XML 与 Isaac Lab Trimesh 共用楼梯生成器
│   ├── mujoco_climb.py      # MuJoCo 纯视觉爬楼梯仿真（单测 / --suite / --viewer / --video）
│   └── isaac_climb.py       # Isaac Lab 完全独立视觉爬楼梯仿真（无需 Isaaclab_Parkour）
├── tests/
│   └── test_climb_skill.py  # 单元测试 + MuJoCo Sim2Sim 端到端验收
├── reports/                 # 实测报告与演示视频（MuJoCo 带实时深度画中画 + Isaac 演示）
└── training/                # 自包含 Isaac Lab 训练与视觉蒸馏工程（含新“通用爬升 10~35cm”任务与热启动权重）
    ├── parkour_isaaclab/    # 地形生成器（楼梯 + 通用多形态爬升）、MDP 奖励/引导/事件
    ├── parkour_tasks/       # Gym 任务注册（Isaac-Stairs-* 与 Isaac-GeneralClimb-*）
    ├── scripts/rsl_rl/      # train.py（支持 --warm_start / --init_depth_checkpoint）、play.py、exporter.py
    ├── checkpoints/         # 老师与学生最终热启动权重（Git LFS）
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

### 1. MuJoCo 纯视觉 Sim2Sim 爬楼梯
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/climb_skill

# 运行 4 组多难度纯 ONNX 验收（10cm / 14cm斜角15° / 16cm / 18cm，各 6 级）
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py --headless --backend onnx --suite

# 自定义台阶高度/级数/斜角并录制带实时深度画中画的视频
MUJOCO_GL=egl /workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_climb.py \
  --step-height 0.18 --num-steps 6 --start-yaw-deg 10 --headless --video reports/custom_climb.mp4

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

- **MuJoCo Sim2Sim 4 组全通过**（报告 [mujoco_climb_suite.json](reports/mujoco_climb_suite.json)）：
  - `10 cm × 6 级`：一次登顶停稳，`dz = +0.29 m`，朝向 `-1.9°`，速度 `0.01 m/s`；
  - `14 cm × 6 级（斜角 15° 起步）`：自动回正登顶停稳，`dz = +0.29 m`，朝向 `-3.0°`，速度 `0.00 m/s`（视频 [mujoco_climb_h14cm_angled15.mp4](reports/mujoco_climb_h14cm_angled15.mp4)）；
  - `16 cm × 6 级`：一次登顶停稳，`dz = +0.29 m`，朝向 `+8.5°`，速度 `0.00 m/s`；
  - `18 cm × 6 级`：一次登顶停稳，`dz = +0.29 m`，朝向 `+3.5°`，速度 `0.01 m/s`（视频 [mujoco_climb_h18cm_straight.mp4](reports/mujoco_climb_h18cm_straight.mp4)）。
- **Isaac Lab 纯视觉演示视频**：[isaac_climb_demo.mp4](reports/isaac_climb_demo.mp4)。
