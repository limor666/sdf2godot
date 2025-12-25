git clone https://github.com/wakodeashay/tugbot_ros2_pkgs
python3 -m sdf_to_godot7 tugbot_ros2_pkgs/tugbot_gazebo/worlds/tugbot_depot.sdf --godot  ~/Dev/Godot/godot/bin/godot.linuxbsd.editor.x86_64  output7

cd output7
~/Dev/Godot/godot/bin/godot.linuxbsd.editor.x86_64 --editor

Project->physics->3d : change engine to Jolt

world_demo.tscn : remove ground_plane
world_demo.tscn : depot_collision : scale 1.66666
Depot.tscn : scale 0.01 first child. dont show FAN1 and FAN2 . save
Crates.tscn : scale 0.01 first child
fan1.tscn : edit Depot.tscn , show only FAN1 , Transform to 0. save as..
fan2.tscn : edit fan1.tscn , show only FAN2 , Transform to 0. save as..
model.tscn : drag fan1.tscn from res: to Fan1 node . rename . delete "visual"
model.tscn : drag fan2.tscn from res: to Fan2 node . rename . delete "visual"
mode.tscn : Fan1 and fan2 omni light set Range to 14. 
model.tscn : Fan1 and Fan2 visuals set position.y -0.2
model.tscn : fan1_joint and fan2_joint set Angular Motor X enable and target velocity 100
model.tscn : Fan1 and Fan2 rigidbody3d set Deactivation can sleep false
model.tscn : main rigidbody3d Deactivation freeze set true, collision (floor) box Y (floor thickness) 1, translate Y -0,5, create own physics material with 1 friction
model.tscn : world_joint remove
model.tscn : remove Character+camera + Env + Sun
tugbot.tscn : remove Character+camera + Env + Sun

cp ../gd_scripts/gltf2collision.gd .
~/Dev/Godot/sdf2godot/output7$ ~/Dev/Godot/godot/bin/godot.linuxbsd.editor.x86_64  --headless --quit --script res://gltf2collision.gd  res:// meshes/tugbot_simp.gltf

meshes/tugbot_simp_rigidbody.tscn : copy collision meshes and paste into base_link of tugbot_simp.tscn
tugbot.tscn : wheel_left, wheel_right 5kg
tugbot.tscn : warnign_light add collision shape box 0.01
tugbot.tscn : wheel_front, wheel_back physics material friction 0, dactivation can sleep false, 1kg
tugbot.tscn : wheel_left_joint, wheel_right_joint angular motor X enable + target +-30
tugbot.tscn : gripper_joint angular motor disable, limit X angles to -+ 35
tugbot.tscn : gripper_hand_joint angular motor disable, X = -0.3
tugbot.tscn : gripper_hand friction 0, limit X 0..20
tugbot.tscn : gripper friction 0
