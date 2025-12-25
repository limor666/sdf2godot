@tool
extends SceneTree

func _init():
	var args = OS.get_cmdline_args()
	var path = ""
	
	# Parse arguments to find the scene path (ends with .tscn)
	for arg in args:
		if arg.ends_with(".tscn"):
			path = arg
	
	if path == "":
		# No path provided, silent exit or error
		quit(1)
		return

	if not FileAccess.file_exists(path):
		printerr("File not found: " + path)
		quit(1)
		return

	var packed = load(path)
	if packed == null:
		printerr("Failed to load scene: " + path)
		quit(1)
		return

	# Instantiate with editing state to allow modifications
	var root = packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
	if root == null:
		printerr("Failed to instantiate scene: " + path)
		quit(1)
		return

	var modified = false
	if root.get_child_count() > 0:
		var child = root.get_child(0)
		if child is Node3D:
			# Check if rotation on X axis is -90 degrees (approx)
			if not is_equal_approx(child.rotation_degrees.x, -90.0):
				child.rotation_degrees.x = -90.0
				modified = true
				print("Applied -90 degree X-rotation to child: " + child.name + " in " + path)
		else:
			print("First child is not a Node3D, skipping rotation: " + child.name)
	
	if modified:
		var result = packed.pack(root)
		if result == OK:
			var err = ResourceSaver.save(packed, path)
			if err != OK:
				printerr("Failed to save modified scene: " + path)
				quit(1)
			else:
				print("Successfully saved modified scene: " + path)
		else:
			printerr("Failed to pack modified scene: " + path)
			quit(1)
	
	quit(0)
