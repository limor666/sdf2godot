#!/bin/sh
cd ~/Dev/Godot/sdf2godot/output6
for i in  gripper_hand_visual light_link_visual warnign_light_lamp wheel_left_visual wheel_left_collision velodyne_base_link_visual_base warning_light_visual  gripper_hand_sideR_slide_collision gripper_hand_joint gripper_joint; do
	echo "------- sdf ----------------------"
	python3 ../check_tree/trace_sdf.py cache/fuel/MovAi/Tugbot/1/model.sdf $i
	echo "------- godot ---"
	~/Dev/Godot/godot/bin/godot.linuxbsd.editor.x86_64 --headless --script ../check_tree/trace_scene.gd --scene scenes/tugbot.tscn --node $i 2>&1 | head -7
done

