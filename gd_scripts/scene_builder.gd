extends SceneTree

# SDF to Godot Scene Builder - Version 2.1
#
# This script reads a JSON file describing a 3D scene and builds the corresponding
# Godot scene tree, then serializes it to a .tscn file.
#
# Features:
# - Comprehensive error handling and logging
# - Default value instantiation for missing SDF data
# - Proper asset path resolution
# - Validation and graceful fallbacks
#
# Usage:
#   godot --headless --script scene_builder.gd -- input.json output.tscn

var json_file_path: String = ""
var output_scene_path: String = ""

# Statistics and logging
var stats = {"total_nodes": 0, "successful_nodes": 0, "failed_nodes": 0, "errors": []}
var log_messages = []

# Cache for loaded resources to avoid reloading the same file
var mesh_cache = {}

# Default values for missing SDF data
const DEFAULT_NODE_NAME = "Node"
const DEFAULT_BOX_SIZE = Vector3(1, 1, 1)
const DEFAULT_CYLINDER_RADIUS = 0.5
const DEFAULT_CYLINDER_HEIGHT = 1.0
const DEFAULT_PLANE_SIZE = Vector2(1, 1)
const DEFAULT_LIGHT_ENERGY = 1.0
const DEFAULT_LIGHT_COLOR = Color(1, 1, 1)

func log_message(level: String, message: String, node_name: String = ""):
    """Log a message with timestamp and node info"""
    var timestamp = Time.get_datetime_string_from_system()
    var full_message = "[" + timestamp + "] " + level.to_upper() + ": " + message
    if node_name:
        full_message += " (Node: " + node_name + ")"

    log_messages.append(full_message)
    print(full_message)

func validate_json_structure(json_data: Dictionary) -> bool:
    """Validate that JSON has required structure"""
    if not json_data.has("nodes"):
        log_message("ERROR", "JSON missing 'nodes' array")
        return false

    if not json_data["nodes"] is Array:
        log_message("ERROR", "'nodes' field is not an array")
        return false

    var nodes = json_data["nodes"]
    if nodes.size() == 0:
        log_message("WARNING", "JSON contains no nodes")
        return true  # Empty scene is valid

    # Validate each node's required fields
    for i in range(nodes.size()):
        var node = nodes[i]
        if not validate_node_structure(node, i):
            return false

    return true

func validate_node_structure(node: Dictionary, index: int) -> bool:
    """Validate that a node has required structure"""
    # Check for required id field
    if not node.has("id"):
        log_message("ERROR", "Node " + str(index) + " missing 'id' field")
        return false

    if not node.has("type"):
        log_message("ERROR", "Node " + str(index) + " missing 'type' field")
        return false

    var node_id = node["id"]
    # Allow both integers and floats (JSON often stores numbers as floats)
    if typeof(node_id) != TYPE_INT and typeof(node_id) != TYPE_FLOAT:
        log_message("ERROR", "Node id must be numeric, got " + str(typeof(node_id)))
        return false

    # Convert to integer if it's a float
    if typeof(node_id) == TYPE_FLOAT:
        node_id = int(node_id)
        node["id"] = node_id  # Update the node data

    # Check for duplicate IDs (this would require tracking previous IDs)
    # For now, just basic validation

    return true

func _init():
    # Parse command line arguments
    var args = OS.get_cmdline_args()
    var user_args = OS.get_cmdline_user_args()

    if user_args.size() < 2:
        print("ERROR: Missing required arguments")
        print("Usage: godot --script scene_builder.gd -- <input.json> <output.tscn>")
        quit_error(1)

    json_file_path = user_args[0]
    output_scene_path = user_args[1]

    print("Scene Builder v2.1 - Enhanced with Error Handling")
    print("Input JSON: ", json_file_path)
    print("Output Scene: ", output_scene_path)
    print()

    # Run the scene building directly in _init() for headless mode
    build_scene()
    quit_success()

func build_scene():
    """Main scene building function with comprehensive error handling"""
    _ensure_log_dir()
    log_message("INFO", "Starting scene building process...")

    # Load and parse JSON
    var json_data = load_json(json_file_path)
    if not json_data:
        log_message("ERROR", "Failed to load JSON file: " + json_file_path)
        quit_error(2)

    # Validate JSON structure
    if not validate_json_structure(json_data):
        log_message("ERROR", "JSON validation failed")
        quit_error(4)

    var world_name = json_data.get("world_name", "world")
    var nodes = json_data.get("nodes", [])

    stats.total_nodes = nodes.size()
    log_message("INFO", "Scene: " + world_name + ", Nodes: " + str(nodes.size()))

    # Create root scene
    var root = Node3D.new()
    root.name = "World"  # Use a consistent root name
    var scene = PackedScene.new()

    # Track nodes by ID for parent relationships
    var node_map = {}

    # First pass: create all nodes
    for node_data in nodes:
        var node = create_node_from_data(node_data, node_map)
        if node:
            stats.successful_nodes += 1
            node_map[node_data["id"]] = node
            if node_data.get("parent") == null:
                root.add_child(node)
                node.owner = root
        else:
            stats.failed_nodes += 1
            log_message("ERROR", "Failed to create node", node_data.get("name", "unnamed"))

    log_message("INFO", "Created " + str(stats.successful_nodes) + " nodes, " + str(stats.failed_nodes) + " failed")

    # Second pass: establish parent relationships
    establish_parent_relationships(nodes, node_map, root)

    # Set owners for all children (including placeholders) to ensure they save in the scene
    for node_id in node_map:
        var node = node_map[node_id]
        for child in node.get_children(true):  # recursive
            if child.owner == null:
                child.owner = root

    # Set up scene
    scene.pack(root)

    # Save scene
    var error = ResourceSaver.save(scene, output_scene_path)
    if error != OK:
        log_message("ERROR", "Failed to save scene: " + error_string(error))
        quit_error(3)

    _set_project_main_scene(output_scene_path)
    log_message("SUCCESS", "Scene building completed successfully")
    print("Output file: ", output_scene_path)
    print_scene_summary()

func load_json(path: String) -> Dictionary:
    """Load and parse JSON file"""
    if not FileAccess.file_exists(path):
        log_message("ERROR", "JSON file not found: " + path)
        return {}

    log_message("INFO", "Loading JSON file...")

    var file = FileAccess.open(path, FileAccess.READ)
    if not file:
        log_message("ERROR", "Cannot open JSON file: " + path)
        return {}

    var content = file.get_as_text()
    file.close()

    var json = JSON.new()
    var error = json.parse(content)
    if error != OK:
        log_message("ERROR", "Failed to parse JSON: " + json.get_error_message() + " at line " + str(json.get_error_line()))
        return {}

    var data = json.get_data()
    if not data is Dictionary:
        log_message("ERROR", "JSON root is not a dictionary")
        return {}

    log_message("INFO", "JSON loaded successfully")
    return data

func _ensure_log_dir():
    # Godot may try to write logs to user://logs; make sure the directory exists.
    var dir := DirAccess.open("user://")
    if dir:
        dir.make_dir_recursive("logs")

func _set_project_main_scene(scene_path: String):
    # Update project.godot to point to the generated scene so running the project works.
    var project_config := ConfigFile.new()
    var err := project_config.load("project.godot")
    if err != OK:
        log_message("WARNING", "Could not load project.godot to set main scene")
        return

    var abs_path := scene_path
    if scene_path.begins_with("res://") or scene_path.begins_with("user://"):
        abs_path = ProjectSettings.globalize_path(scene_path)
    elif not scene_path.begins_with("/"):
        abs_path = ProjectSettings.globalize_path("res://" + scene_path)

    var res_path := ProjectSettings.localize_path(abs_path)
    project_config.set_value("application", "run/main_scene", res_path)
    project_config.set_value("editor", "run/main_scene", res_path)
    project_config.save("project.godot")

func create_node_from_data(node_data: Dictionary, node_map: Dictionary) -> Node:
    """Create a Godot node from JSON data"""

    var node_type = node_data.get("type", "")
    var node_name = node_data.get("name", DEFAULT_NODE_NAME)

    log_message("INFO", "Creating node: " + node_type + " (" + node_name + ")")

    # Create the appropriate node type
    var node = create_node_by_type(node_type)
    if not node:
        log_message("WARNING", "Unknown node type: " + node_type + " - skipping")
        return null

    node.name = node_name

    # Set transform
    var transform_data = node_data.get("transform", {})
    if not transform_data.is_empty():
        set_node_transform(node, transform_data)

    # For RigidBody3D nodes that represent physics bodies, add a placeholder mesh if they lack one
    # This prevents Godot editor warnings about "object has no shape/mesh"
    if node is RigidBody3D:
        var has_visual = false
        # Note: We can't check children yet as they're created separately,
        # but we can add a minimal placeholder that can be removed later
        var placeholder = MeshInstance3D.new()
        placeholder.name = "placeholder_mesh"
        var box_mesh = BoxMesh.new()
        box_mesh.size = Vector3(0.1, 0.1, 0.1)
        placeholder.mesh = box_mesh
        node.add_child(placeholder)
        placeholder.owner = null  # Don't save in scene, just for editor visibility

    # Set node-specific properties
    var properties = node_data.get("properties", {})
    var geometry = node_data.get("geometry", {})
    set_node_properties(node, properties, geometry)

    return node

func create_node_by_type(node_type: String) -> Node:
    """Create a node based on its type string"""

    match node_type:
        "Node3D":
            return Node3D.new()
        "StaticBody3D":
            return StaticBody3D.new()
        "RigidBody3D":
            var rb = RigidBody3D.new()
            # Set default physics properties for bodies
            return rb
        "MeshInstance3D":
            return MeshInstance3D.new()
        "CollisionShape3D":
            return CollisionShape3D.new()
        "DirectionalLight3D":
            var light = DirectionalLight3D.new()
            light.light_energy = DEFAULT_LIGHT_ENERGY
            light.light_color = DEFAULT_LIGHT_COLOR
            return light
        "OmniLight3D":
            var light = OmniLight3D.new()
            light.light_energy = DEFAULT_LIGHT_ENERGY
            light.light_color = DEFAULT_LIGHT_COLOR
            return light
        "SpotLight3D":
            var light = SpotLight3D.new()
            light.light_energy = DEFAULT_LIGHT_ENERGY
            light.light_color = DEFAULT_LIGHT_COLOR
            return light
        _:
            log_message("WARNING", "Unknown node type: " + node_type)
            return null

func set_node_transform(node: Node, transform_data: Dictionary):
    """Set the transform of a node from JSON data"""

    var position_data = transform_data.get("position", [0.0, 0.0, 0.0])
    var rotation_data = transform_data.get("rotation", [0.0, 0.0, 0.0])

    # Validate data
    if position_data.size() != 3:
        log_message("WARNING", "Invalid position data, using defaults", node.name)
        position_data = [0.0, 0.0, 0.0]

    if rotation_data.size() != 3:
        log_message("WARNING", "Invalid rotation data, using defaults", node.name)
        rotation_data = [0.0, 0.0, 0.0]

    # Convert to Godot Vector3 and Basis
    var position = Vector3(position_data[0], position_data[1], position_data[2])
    var rotation = Vector3(rotation_data[0], rotation_data[1], rotation_data[2])
    var quaternion = Quaternion.from_euler(rotation)
    var basis = Basis(quaternion)

    # Ensure basis is finite and valid
    if not basis.is_finite() or basis.determinant() == 0:
        basis = Basis.IDENTITY
        log_message("WARNING", "Invalid basis from rotation, using identity", node.name)

    # Set the full transform at once to avoid intermediate physics updates causing issues
    var transform = Transform3D(basis, position)
    node.transform = transform

func set_node_properties(node: Node, properties: Dictionary, geometry: Dictionary):
    """Set additional properties specific to the node type"""

    # Handle geometry properties (meshes, collisions)
    if geometry.has("type"):
        set_geometry_properties(node, geometry)

    # Handle light properties
    if node is DirectionalLight3D or node is OmniLight3D or node is SpotLight3D:
        set_light_properties(node, properties)

    # Handle RigidBody3D defaults
    if node is RigidBody3D:
        # Set default mass if not specified
        node.mass = properties.get("mass", 1.0)

    # Log unknown properties for debugging
    for prop_name in properties.keys():
        var prop_value = properties[prop_name]
        if prop_name not in ["light_energy", "light_color", "mass", "inertia"]:
            log_message("INFO", "Unprocessed property: " + prop_name + " = " + str(prop_value), node.name)

func set_geometry_properties(node: Node, geometry: Dictionary):
    """Set geometry-specific properties"""

    var geom_type = geometry.get("type", "")

    match geom_type:
        "plane":
            if node is MeshInstance3D:
                set_plane_mesh(node, geometry)
            elif node is CollisionShape3D:
                set_plane_collision(node, geometry)

        "box":
            if node is MeshInstance3D:
                set_box_mesh(node, geometry)
            elif node is CollisionShape3D:
                set_box_collision(node, geometry)

        "cylinder":
            if node is MeshInstance3D:
                set_cylinder_mesh(node, geometry)
            elif node is CollisionShape3D:
                set_cylinder_collision(node, geometry)

        "sphere":
            if node is MeshInstance3D:
                set_sphere_mesh(node, geometry)
            elif node is CollisionShape3D:
                set_sphere_collision(node, geometry)

        "mesh":
            if node is MeshInstance3D:
                set_mesh_resource(node, geometry)

        "WorldBoundaryShape3D","BoxShape3D","CylinderShape3D","SphereShape3D":
            if node is CollisionShape3D:
                set_collision_shape(node, geometry)

        _:
            log_message("WARNING", "Unknown geometry type: " + geom_type, node.name)

func set_plane_mesh(mesh_instance: MeshInstance3D, geometry: Dictionary):
    """Create a plane mesh"""
    var size_data = geometry.get("size", [DEFAULT_PLANE_SIZE.x, DEFAULT_PLANE_SIZE.y])
    var size = Vector2(size_data[0], size_data[1])

    var plane_mesh = PlaneMesh.new()
    plane_mesh.size = size
    mesh_instance.mesh = plane_mesh

func set_plane_collision(collision_shape: CollisionShape3D, geometry: Dictionary):
    """Create a plane collision shape (infinite boundary) - disabled to prevent physics errors"""
    # World boundaries can cause collision solver issues, skip for now
    # var world_boundary = WorldBoundaryShape3D.new()
    # collision_shape.shape = world_boundary
    pass

func set_box_mesh(mesh_instance: MeshInstance3D, geometry: Dictionary):
    """Create a box mesh"""
    var size_data = geometry.get("size", [DEFAULT_BOX_SIZE.x, DEFAULT_BOX_SIZE.y, DEFAULT_BOX_SIZE.z])
    var size = Vector3(size_data[0], size_data[1], size_data[2])

    var box_mesh = BoxMesh.new()
    box_mesh.size = size
    mesh_instance.mesh = box_mesh

func set_box_collision(collision_shape: CollisionShape3D, geometry: Dictionary):
    """Create a box collision shape"""
    var size_data = geometry.get("size", [DEFAULT_BOX_SIZE.x, DEFAULT_BOX_SIZE.y, DEFAULT_BOX_SIZE.z])
    var size = Vector3(size_data[0], size_data[1], size_data[2])

    var box_shape = BoxShape3D.new()
    box_shape.size = size
    collision_shape.shape = box_shape

func set_cylinder_mesh(mesh_instance: MeshInstance3D, geometry: Dictionary):
    """Create a cylinder mesh"""
    var radius = geometry.get("radius", DEFAULT_CYLINDER_RADIUS)
    var height = geometry.get("height", DEFAULT_CYLINDER_HEIGHT)

    var cylinder_mesh = CylinderMesh.new()
    cylinder_mesh.top_radius = radius
    cylinder_mesh.bottom_radius = radius
    cylinder_mesh.height = height
    mesh_instance.mesh = cylinder_mesh

func set_cylinder_collision(collision_shape: CollisionShape3D, geometry: Dictionary):
    """Create a cylinder collision shape"""
    var radius = geometry.get("radius", DEFAULT_CYLINDER_RADIUS)
    var height = geometry.get("height", DEFAULT_CYLINDER_HEIGHT)

    var cylinder_shape = CylinderShape3D.new()
    cylinder_shape.radius = radius
    cylinder_shape.height = height
    collision_shape.shape = cylinder_shape

func set_sphere_mesh(mesh_instance: MeshInstance3D, geometry: Dictionary):
    """Create a sphere mesh"""
    var radius = geometry.get("radius", 1.0)

    var sphere_mesh = SphereMesh.new()
    sphere_mesh.radius = radius
    sphere_mesh.height = radius * 2.0
    mesh_instance.mesh = sphere_mesh

func set_sphere_collision(collision_shape: CollisionShape3D, geometry: Dictionary):
    """Create a sphere collision shape"""
    var radius = geometry.get("radius", 1.0)

    var sphere_shape = SphereShape3D.new()
    sphere_shape.radius = radius
    collision_shape.shape = sphere_shape

func set_mesh_resource(mesh_instance: MeshInstance3D, geometry: Dictionary):
    """Load and set a mesh resource from a URI."""
    var uri = geometry.get("uri", "")
    if uri.is_empty():
        log_message("WARNING", "Mesh geometry missing URI, creating placeholder", mesh_instance.name)
        var placeholder_mesh = BoxMesh.new()
        placeholder_mesh.size = Vector3(0.5, 0.5, 0.5)
        mesh_instance.mesh = placeholder_mesh
        return

    # Construct the full resource path
    var resource_path = "res://" + uri

    # Check cache first
    if mesh_cache.has(resource_path):
        mesh_instance.mesh = mesh_cache[resource_path]
        log_message("INFO", "Used cached mesh: " + resource_path, mesh_instance.name)
        return

    log_message("INFO", "Loading mesh resource: " + resource_path, mesh_instance.name)

    # Load the resource
    var loaded_resource = ResourceLoader.load(resource_path)

    if loaded_resource is PackedScene:
        # If it's a scene, instance it
        var scene_instance = loaded_resource.instantiate()
        # The root of the instanced scene becomes the mesh
        mesh_instance.add_child(scene_instance)
        log_message("INFO", "Instanced scene as mesh: " + resource_path, mesh_instance.name)
        # Cache the scene? But since it's instanced each time, maybe not

    elif loaded_resource is Mesh:
        # If it's a mesh, assign it directly
        mesh_instance.mesh = loaded_resource
        mesh_cache[resource_path] = loaded_resource
        log_message("INFO", "Assigned mesh resource: " + resource_path, mesh_instance.name)

    else:
        # Try inline OBJ parsing as a fallback (useful when importers are missing)
        if resource_path.ends_with(".obj"):
            var obj_mesh = _load_obj_mesh(resource_path)
            if obj_mesh:
                mesh_instance.mesh = obj_mesh
                mesh_cache[resource_path] = obj_mesh
                log_message("INFO", "Loaded OBJ via inline parser: " + resource_path, mesh_instance.name)
                return

        log_message("ERROR", "Failed to load or handle mesh resource: " + resource_path, mesh_instance.name)
        # Fallback to a placeholder
        var placeholder_mesh = BoxMesh.new()
        placeholder_mesh.size = Vector3(0.5, 0.5, 0.5)
        mesh_instance.mesh = placeholder_mesh
        log_message("WARNING", "Created fallback placeholder for missing mesh", mesh_instance.name)

func _load_obj_mesh(path: String) -> Mesh:
    # Minimal OBJ loader for v/vt/vn/f triangles/quads (fan) without materials.
    var full_path = ProjectSettings.globalize_path(path)
    var file = FileAccess.open(full_path, FileAccess.READ)
    if file == null:
        log_message("ERROR", "OBJ fallback: cannot open " + full_path)
        return null

    var positions: Array = []
    var normals: Array = []
    var uvs: Array = []
    var vertices := PackedVector3Array()
    var normals_out := PackedVector3Array()
    var uvs_out := PackedVector2Array()
    var indices := PackedInt32Array()

    while file.get_position() < file.get_length():
        var line = file.get_line().strip_edges()
        if line.begins_with("v "):
            var parts = line.split_floats(" ")
            if parts.size() >= 3:
                positions.append(Vector3(parts[0], parts[1], parts[2]))
        elif line.begins_with("vn "):
            var parts = line.split_floats(" ")
            if parts.size() >= 3:
                normals.append(Vector3(parts[0], parts[1], parts[2]))
        elif line.begins_with("vt "):
            var parts = line.split_floats(" ")
            if parts.size() >= 2:
                uvs.append(Vector2(parts[0], parts[1]))
        elif line.begins_with("f "):
            var tokens = line.split(" ", false)
            tokens.remove_at(0) # remove 'f'
            if tokens.size() < 3:
                continue
            # Fan triangulate
            for i in range(1, tokens.size() - 1):
                var tri = [tokens[0], tokens[i], tokens[i + 1]]
                for face_tok in tri:
                    var v_idx = -1
                    var vt_idx = -1
                    var vn_idx = -1
                    var parts = face_tok.split("/")
                    if parts.size() >= 1 and parts[0] != "":
                        v_idx = int(parts[0])
                    if parts.size() >= 2 and parts[1] != "":
                        vt_idx = int(parts[1])
                    if parts.size() >= 3 and parts[2] != "":
                        vn_idx = int(parts[2])

                    var pos = Vector3.ZERO
                    if v_idx != -1:
                        pos = positions[v_idx - 1 if v_idx > 0 else positions.size() + v_idx]
                    var uv = Vector2.ZERO
                    if vt_idx != -1 and uvs.size() > 0:
                        uv = uvs[vt_idx - 1 if vt_idx > 0 else uvs.size() + vt_idx]
                    var nrm = Vector3.UP
                    if vn_idx != -1 and normals.size() > 0:
                        nrm = normals[vn_idx - 1 if vn_idx > 0 else normals.size() + vn_idx]

                    vertices.append(pos)
                    uvs_out.append(uv)
                    normals_out.append(nrm)
                    indices.append(vertices.size() - 1)

    file.close()

    if vertices.is_empty():
        log_message("ERROR", "OBJ fallback: no vertices parsed for " + path)
        return null

    var arrays = []
    arrays.resize(Mesh.ARRAY_MAX)
    arrays[Mesh.ARRAY_VERTEX] = vertices
    if not uvs_out.is_empty():
        arrays[Mesh.ARRAY_TEX_UV] = uvs_out
    if not normals_out.is_empty():
        arrays[Mesh.ARRAY_NORMAL] = normals_out
    arrays[Mesh.ARRAY_INDEX] = indices

    var mesh = ArrayMesh.new()
    mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
    return mesh

func set_collision_shape(collision_shape: CollisionShape3D, geometry: Dictionary):
    """Set collision shape based on geometry type"""
    var shape_type = geometry.get("type", "")

    match shape_type:
        "BoxShape3D":
            set_box_collision(collision_shape, geometry)
        "CylinderShape3D":
            set_cylinder_collision(collision_shape, geometry)
        "SphereShape3D":
            set_sphere_collision(collision_shape, geometry)
        "WorldBoundaryShape3D":
            set_plane_collision(collision_shape, geometry)
        _:
            log_message("WARNING", "Unknown collision shape type: " + shape_type, collision_shape.name)

func set_light_properties(light_node, properties: Dictionary):
    """Set properties specific to light nodes"""

    # Set energy with default
    var energy = properties.get("light_energy", DEFAULT_LIGHT_ENERGY)
    light_node.light_energy = energy

    # Set color with default
    var color_data = properties.get("light_color", null)
    if color_data is Dictionary and color_data.has_all(["r", "g", "b"]):
        var color = Color(color_data["r"], color_data["g"], color_data["b"])
        light_node.light_color = color
    else:
        light_node.light_color = DEFAULT_LIGHT_COLOR
        log_message("INFO", "Using default light color", light_node.name)

func establish_parent_relationships(nodes: Array, node_map: Dictionary, root: Node):
    """Establish parent-child relationships between nodes"""

    log_message("INFO", "Establishing parent-child relationships...")

    for node_data in nodes:
        var node_id = node_data["id"]
        if not node_map.has(node_id):
            continue

        var node = node_map[node_id]
        var parent_name = node_data.get("parent")

        if parent_name != null:
            # Find parent node
            var parent_node = find_node_by_name(root, parent_name)

            # Special handling: RigidBody3D cannot be parent to another RigidBody3D in Godot physics
            if parent_node and (parent_node is RigidBody3D) and (node is RigidBody3D):
                log_message("INFO", "RigidBody3D '" + node.name + "' cannot be child of RigidBody3D '" + parent_name + "', attaching to root")
                parent_node = root
                parent_name = root.name

            if parent_node and parent_node != node.get_parent():
                # Remove from current parent and add to new parent
                if node.get_parent():
                    node.get_parent().remove_child(node)
                parent_node.add_child(node)
                node.owner = root
                log_message("INFO", "Set parent of '" + node.name + "' to '" + parent_name + "'")
            elif not parent_node:
                log_message("WARNING", "Parent '" + parent_name + "' not found for node '" + node.name + "'")

func find_node_by_name(root: Node, name: String) -> Node:
    """Recursively find a node by name"""
    if root.name == name:
        return root

    for child in root.get_children():
        var found = find_node_by_name(child, name)
        if found:
            return found

    return null

func print_scene_summary():
    """Print a summary of the scene building process"""
    print("\n" + "==================================================")
    print("SCENE BUILDING SUMMARY")
    print("==================================================")
    print("Total nodes processed: ", stats.total_nodes)
    print("Successful nodes: ", stats.successful_nodes)
    print("Failed nodes: ", stats.failed_nodes)
    if stats.total_nodes > 0:
        print("Success rate: ", String.num((float(stats.successful_nodes) / float(stats.total_nodes) * 100), 1) + "%")

    if stats.errors.size() > 0:
        print("\nErrors encountered (" + str(stats.errors.size()) + "):")
        for error in stats.errors:
            print("  - ", error)

    if log_messages.size() > 0:
        print("\nLog messages (last 10):")
        var start_idx = max(0, log_messages.size() - 10)
        for i in range(start_idx, log_messages.size()):
            print("  ", log_messages[i])

    print("==================================================")

func quit_success():
    """Exit successfully"""
    log_message("SUCCESS", "Scene building completed successfully")
    quit(0)

func quit_error(code: int):
    """Exit with error"""
    log_message("FATAL", "Scene building failed with exit code: " + str(code))
    quit(code)
