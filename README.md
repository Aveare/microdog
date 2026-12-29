# MicroDuck 12-DOF Quadruped Robot Dog

12 自由度优必选闭环总线舵机（UBT-12HB / MicroDuck 魔改 SCS 协议固件）+ 达妙 DM-MC01-V2.0（STM32C593 + 恒温 BMI088）+ NVIDIA Jetson Nano 4GB 强化学习四足机器狗完整工程。

## 目录结构

- `dog基础/microduck_dog_cad/` — SolidWorks 2025 参数化建模脚本、零件库（`parts/` → `parts_v5/`）、装配体历史（`microduck_dog.SLDASM` → `microduck_dog_v5.SLDASM`）及四视图复核渲染图（`review/*.png`）
  - **最新推荐装配体**：`dog基础/microduck_dog_cad/microduck_dog_v5.SLDASM`（含 12× UBT-12HB + 12× 20T 舵盘 + 实测 Jetson Nano 4GB + 实测达妙 MC01-V2 + 24 颗嵌入式 `F688ZZ`/`MF63ZZ` 法兰轴承 + 64 条同心运动配合）
- `dog基础/舵机模型/` — `servo_bus.SLDPRT`、`20T舵盘.SLDPRT`、`舵机+舵盘.SLDASM`
- `dog基础/主控板/` — 达妙 `mc01-v2_0.stp`
- `dog基础/算力nano/` — Jetson Nano 4GB 实测 CAD 模型
- `urdf/` — 12-DOF URDF 模型（`microduck_dog_v5.urdf`）、MuJoCo 场景（`microduck_dog_v5_scene.xml`）、米制 ROS/MuJoCo 网格（`meshes_ros/`）及一键预览脚本（`view_mujoco.py`）
- `优必选舵机/` — MicroDuck 舵机魔改固件（SAMD10 v8.04 / ATmega8）、上位机与使用说明书
- `DMMC01V2/` — 达妙 DM-MC-Board01-V2.0 开发板使用说明书
- `AT9s PRO遥控器/` — 乐迪 AT9S Pro 遥控器说明书
- `机械图纸/` — 机械工程图与辅助资料

## 快速启动 MuJoCo 仿真

```bash
pip install mujoco
python urdf/view_mujoco.py
```

- 空格键：暂停/继续仿真
- `Ctrl` + 右键拖动车身：施加外力测试站立抗干扰
- 右侧 `Control` 面板：拖动 12 个关节执行器滑条（`±2.0 N·m` 限幅）

## 外部参考开源仓库（未打入本仓库，按需自行克隆）

- `andresjjn/alpha1s-ros2-twin`: https://github.com/andresjjn/alpha1s-ros2-twin
- `GitHub-Xuming/robot_dog`: https://github.com/GitHub-Xuming/robot_dog
- `mangdangroboticsclub/mini_pupper_4_rl`: https://github.com/mangdangroboticsclub/mini_pupper_4_rl
- `stm32f303ret6/quadruped_robot_residual_locomotion`: https://github.com/stm32f303ret6/quadruped_robot_residual_locomotion
