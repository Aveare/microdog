#!/usr/bin/env python3
r"""
Launch MuJoCo viewer with MicroDuck 12-DOF quadruped in standing pose.
Usage:
    python D:\DOG\urdf\view_mujoco.py
"""

import os
import sys

try:
    import mujoco
    import mujoco.viewer
except ImportError:
    print("未检测到 mujoco，请先运行: pip install mujoco")
    sys.exit(1)

SCENE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "microduck_dog_v5_scene.xml")


def main():
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)

    # Load the 'home' standing keyframe (qpos + ctrl)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")
    if key_id >= 0:
        mujoco.mj_resetDataKeyframe(model, data, key_id)

    mujoco.mj_forward(model, data)
    print(f"Loaded {SCENE_PATH} (keyframe='home').")
    print("提示: 空格键=暂停/继续 | Ctrl+右键拖动车身=施加推力测试抗干扰 | 右侧 Control 面板可调 12 个关节目标角度")
    mujoco.viewer.launch(model, data)


if __name__ == "__main__":
    main()
