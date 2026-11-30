# Go2 + Standard PiPER 导航技能包 (`nav_skill`)

完全自包含的导航技能包（自带最新 `hip095` 策略权重及标准 Go2+PiPER 的 MuJoCo / Isaac 模型，零外部项目依赖）：
- **机械臂全程锁定**在与爬楼梯策略（`climb`）完全一致的收臂角度 `HOME_ARM = (0.0, 1.0, -1.2, 0.0, 0.2, 0.0)`，便于导航走到楼梯前直接平滑切换；
- **提供两个标准控制接口**：
  1. **速度接口**：`skill.set_velocity(vx, vy=0.0, wz=0.0, pitch=0.0, dh=0.0)`
  2. **位置接口**：`skill.set_goal(x, y, yaw=None, frame="world"|"robot")`（远距转头朝前走 → `<=0.35 m` 全向微调到点并对齐可选 `yaw` → 到达 `8 cm / 5°` 死区后锁零速站稳，返回 `info["reached"] = True`）
- **同时提供 MuJoCo 与 Isaac Lab 两个独立仿真环境入口**。

---

## 目录结构

```text
/workspace/project/go2-piper-RL-Sim2Sim2Real/nav_skill/
├── nav_skill/
│   ├── __init__.py          # 对外导出 NavSkill, NavState, NavGoalConfig 等
│   ├── contract.py          # 统一常量（HOME_ARM, HOME_LEGS, PD 20/1.5 & 200/10）
│   ├── backend.py           # 底层策略推理（自动支持 policy.onnx 与 TorchScript policy.pt）
│   ├── controller.py        # 两阶段平滑位置控制器（支持 world / robot 坐标系）
│   └── skill.py             # NavSkill 主类（set_velocity / set_goal / step）
├── policy/                  # 自包含最新 hip095 策略副本（policy.onnx, policy.pt, policy_contract.json）
├── assets/
│   ├── mujoco/              # 标准 Go2+PiPER MJCF（go2_piper_standard.xml, scene_flat/rough.xml）
│   └── isaac/               # 标准 Go2+PiPER USD（go2_piper_standard.usd + configuration/）
├── sim/
│   ├── mujoco_nav.py        # MuJoCo 导航仿真（速度 / 位置 / GUI 键盘 / 无头 / 录屏）
│   └── isaac_nav.py         # Isaac Lab 独立导航仿真（速度 / 位置 / GUI 键盘 / 无头）
└── tests/
    └── test_nav_skill.py    # 自动化验收测试
```

---

## Python 调用示例

```python
from nav_skill import NavSkill, NavState

skill = NavSkill()  # 默认加载包内 policy/，自动优先 ONNX
skill.reset()

# 1. 速度接口
skill.set_velocity(vx=0.3, vy=0.0, wz=0.0)

# 2. 位置接口（世界坐标：走到 (1.5, 0.4) 并摆正朝向 yaw=0.0 准备切入爬楼梯）
skill.set_goal(1.5, 0.4, yaw=0.0, frame="world")

# 或机身相对坐标（往前走 1.2 m、左偏 0.2 m）
skill.set_goal(1.2, 0.2, yaw=0.0, frame="robot")

# 50 Hz 控制循环
leg_target_12, arm_target_6, info = skill.step(state)
if info["reached"]:
    print("已到达目标位姿，可切换至 climb 技能！")
```

---

## 仿真运行命令（统一使用全局 `/workspace/isaaclab/_isaac_sim/python.sh`）

### 1. MuJoCo 导航仿真
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/nav_skill

# 位置模式（无头测试：走到世界坐标 (1.2, 0.4) 并对齐朝向 0.5 rad）
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_nav.py \
  --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach

# 速度模式（GUI 键盘 W/S/A/D/Q/E/0）
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_nav.py --mode vel --keyboard

# 位置模式并录屏
/workspace/isaaclab/_isaac_sim/python.sh sim/mujoco_nav.py \
  --mode pos --goal 1.5 0.3 0.0 --headless --stop-on-reach --video reports/nav_pos.mp4
```

### 2. Isaac Lab 导航仿真
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/nav_skill

# 位置模式（无头测试：走到 (1.2, 0.4) 并对齐朝向 0.5 rad）
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_nav.py \
  --mode pos --goal 1.2 0.4 0.5 --frame world --headless --stop-on-reach

# 速度模式（GUI 视口键盘 W/S/A/D/Q/E/0）
/workspace/isaaclab/_isaac_sim/python.sh sim/isaac_nav.py --mode vel
```

### 3. 运行单元测试与 MuJoCo 端到端验收
```bash
cd /workspace/project/go2-piper-RL-Sim2Sim2Real/nav_skill
/workspace/isaaclab/_isaac_sim/python.sh -m unittest discover -s tests -v
```
