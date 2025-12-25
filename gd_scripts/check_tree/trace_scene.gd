# Traces a node and its parent transforms inside a Godot scene.
# Usage:
#   godot --headless --script check_tree/trace_scene.gd --scene path/to/scene.tscn --node Target
#   godot --headless --script check_tree/trace_scene.gd path/to/scene.tscn Target

extends SceneTree


func _init() -> void:
    var args := OS.get_cmdline_args()
    var scene_path := ""
    var node_name := ""

    for i in range(args.size()):
        match args[i]:
            "--scene":
                if i + 1 < args.size():
                    scene_path = args[i + 1]
            "--node":
                if i + 1 < args.size():
                    node_name = args[i + 1]
            "-h", "--help":
                _print_usage()
                quit(0)

    if scene_path == "" and args.size() >= 1:
        scene_path = args[0]
    if node_name == "" and args.size() >= 2:
        node_name = args[1]

    if scene_path == "" or node_name == "":
        _print_usage()
        quit(1)

    var scene := load(scene_path)
    if scene == null:
        push_error("Failed to load scene: %s" % scene_path)
        quit(1)
        return

    var root: Node = scene.instantiate()
    var target: Node = root.find_child(node_name, true, false)
    if target == null and root.name == node_name:
        target = root

    if target == null:
        push_error("Node '%s' not found in %s" % [node_name, scene_path])
        quit(1)
        return

    _print_chain(target)
    quit(0)


func _print_chain(target: Node) -> void:
    var current: Node = target
    while current != null:
        print("%s [%s] -> %s" % [current.name, current.get_class(), _describe_node(current)])
        current = current.get_parent()


func _describe_node(node: Node) -> String:
    if node is Node3D:
        var n := node as Node3D
        var pos := n.position
        var rot := n.rotation_degrees
        var scale := n.scale
        return "pos=(%.4f, %.4f, %.4f) rot_deg=(%.2f, %.2f, %.2f) scale=(%.4f, %.4f, %.4f)" % [
            pos.x, pos.y, pos.z,
            rot.x, rot.y, rot.z,
            scale.x, scale.y, scale.z,
        ]
    elif node is Node2D:
        var n2 := node as Node2D
        var pos2 := n2.position
        return "pos2d=(%.4f, %.4f) rot_deg=%.2f scale=(%.4f, %.4f)" % [
            pos2.x, pos2.y,
            rad_to_deg(n2.rotation),
            n2.scale.x, n2.scale.y,
        ]
    else:
        return "no transform info for %s" % node.get_class()


func _print_usage() -> void:
    print("Trace a node and its parent transforms inside a scene.")
    print("Usage: godot --headless --script check_tree/trace_scene.gd --scene path/to/scene.tscn --node NodeName")
    print("       godot --headless --script check_tree/trace_scene.gd path/to/scene.tscn NodeName")
