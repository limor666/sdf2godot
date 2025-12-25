extends SceneTree

var _exit_code: int = 0
var _to_free: Array[Node] = []

var _per_surface: bool = false
var _keep_visual: bool = true

func _initialize() -> void:
	var args: PackedStringArray = OS.get_cmdline_args()
	var in_path: String = ""
	var out_path: String = ""

	for a in args:
		if a == "--per_surface":
			_per_surface = true
		elif a == "--no_visual":
			_keep_visual = false
		elif (a.ends_with(".gltf") or a.ends_with(".glb")) and in_path.is_empty():
			in_path = a
		elif a.ends_with(".tscn") and out_path.is_empty():
			out_path = a

	if in_path.is_empty():
		printerr("Usage:")
		printerr("  godot4 --headless --quit --script res://gltf2collision.gd  res://input.gltf [res://output.tscn] [--per_surface] [--no_visual]")
		_exit_code = 1
		_finish_later()
		return

	if out_path.is_empty():
		out_path = in_path.get_basename() + "_rigidbody.tscn"

	var inst: Node = _load_gltf(in_path)
	if inst == null:
		_exit_code = 1
		_finish_later()
		return

	_bake_scales_recursive(inst)

	# Output root
	var rb := RigidBody3D.new()
	rb.name = "RigidBody3D"

	if _keep_visual:
		var visual := Node3D.new()
		visual.name = "Visual"
		rb.add_child(visual)
		visual.add_child(inst)
	else:
		# If not keeping visuals, still keep inst around for traversal
		# but don’t attach it to rb (we'll free it after saving).
		pass

	# Collisions: direct children of rb
	if _per_surface:
		_add_collisions_per_surface(rb, inst)
	else:
		_add_collisions_per_meshinstance(rb, inst)

	# Ensure serialization
	_set_owner_recursive(rb, rb)

	var packed := PackedScene.new()
	if packed.pack(rb) != OK:
		printerr("Failed to pack output scene.")
		_exit_code = 1
		_to_free.append(rb)
		_finish_later()
		return

	if ResourceSaver.save(packed, out_path) != OK:
		printerr("Failed to save: ", out_path)
		_exit_code = 1
		_to_free.append(rb)
		_finish_later()
		return

	print("Saved: ", out_path)

	_to_free.append(rb)
	if not _keep_visual:
		_to_free.append(inst) # was never parented
	_finish_later()


# ---------------- cleanup ----------------

func _finish_later() -> void:
	call_deferred("_cleanup_then_quit")

func _cleanup_then_quit() -> void:
	for n in _to_free:
		if n != null and is_instance_valid(n):
			n.queue_free()
	await process_frame
	await process_frame
	quit(_exit_code)


# ------------------------------------------------------------

func _load_gltf(path: String) -> Node:
	var doc := GLTFDocument.new()
	var state := GLTFState.new()

	var err := doc.append_from_file(path, state)
	if err != OK:
		printerr("GLTF load failed: ", err)
		return null

	var scene: Node = doc.generate_scene(state)
	if scene == null:
		printerr("GLTF generate_scene() returned null.")
	return scene


func _set_owner_recursive(node: Node, owner: Node) -> void:
	for c in node.get_children():
		c.owner = owner
		_set_owner_recursive(c, owner)


# -------- scale bake --------

func _bake_scales_recursive(node: Node) -> void:
	if node is MeshInstance3D:
		_bake_scale(node as MeshInstance3D)
	for c in node.get_children():
		_bake_scales_recursive(c)


func _bake_scale(mi: MeshInstance3D) -> void:
	if mi.mesh == null:
		return

	var t: Transform3D = mi.transform
	var s: Vector3 = t.basis.get_scale()
	if s.is_equal_approx(Vector3.ONE):
		return

	var inv_s := Vector3(1.0 / s.x, 1.0 / s.y, 1.0 / s.z)
	t.basis = t.basis.scaled(inv_s)
	mi.transform = t

	mi.mesh = _scaled_mesh(mi.mesh, s)


func _scaled_mesh(mesh: Mesh, scale: Vector3) -> Mesh:
	var out := ArrayMesh.new()
	var sb: Basis = Basis().scaled(scale)
	var nb: Basis = sb.inverse().transposed()

	var surf_count: int = mesh.get_surface_count()
	for si in range(surf_count):
		var arr: Array = mesh.surface_get_arrays(si)
		if arr.is_empty():
			continue

		var verts := arr[Mesh.ARRAY_VERTEX] as PackedVector3Array
		if verts.is_empty():
			continue

		for i in range(verts.size()):
			verts[i] = sb * verts[i]
		arr[Mesh.ARRAY_VERTEX] = verts

		var norms := arr[Mesh.ARRAY_NORMAL] as PackedVector3Array
		if norms.size() > 0:
			for i in range(norms.size()):
				norms[i] = (nb * norms[i]).normalized()
			arr[Mesh.ARRAY_NORMAL] = norms

		out.add_surface_from_arrays(mesh.surface_get_primitive_type(si), arr)

	return out


# -------- collision generation --------

func _add_collisions_per_meshinstance(rb: RigidBody3D, root: Node) -> void:
	var meshes: Array[MeshInstance3D] = []
	_collect_meshes(root, meshes)

	for mi in meshes:
		var m: Mesh = mi.mesh
		if m == null:
			continue

		var faces := m.get_faces() as PackedVector3Array
		if faces.is_empty():
			continue

		var shape := ConvexPolygonShape3D.new()
		shape.points = faces

		var cs := CollisionShape3D.new()
		cs.name = "Col_" + mi.name
		cs.shape = shape
		cs.transform = _transform_relative_to(mi, rb)

		rb.add_child(cs)


func _add_collisions_per_surface(rb: RigidBody3D, root: Node) -> void:
	var meshes: Array[MeshInstance3D] = []
	_collect_meshes(root, meshes)

	for mi in meshes:
		var m: Mesh = mi.mesh
		if m == null:
			continue

		var xform := _transform_relative_to(mi, rb)

		var surf_count: int = m.get_surface_count()
		for si in range(surf_count):
			var faces := _surface_faces(m, si)
			if faces.is_empty():
				continue

			var shape := ConvexPolygonShape3D.new()
			shape.points = faces

			var cs := CollisionShape3D.new()
			cs.name = "Col_%s_s%02d" % [mi.name, si]
			cs.shape = shape
			cs.transform = xform

			rb.add_child(cs)


func _surface_faces(mesh: Mesh, surface_index: int) -> PackedVector3Array:
	# Builds a temporary ArrayMesh for that surface and uses get_faces()
	var arr: Array = mesh.surface_get_arrays(surface_index)
	if arr.is_empty():
		return PackedVector3Array()

	var tmp := ArrayMesh.new()
	tmp.add_surface_from_arrays(mesh.surface_get_primitive_type(surface_index), arr)
	return tmp.get_faces()


# -------- traversal + transforms --------

func _collect_meshes(node: Node, out: Array[MeshInstance3D]) -> void:
	if node is MeshInstance3D:
		out.append(node as MeshInstance3D)
	for c in node.get_children():
		_collect_meshes(c, out)


func _transform_relative_to(node: Node3D, ancestor: Node3D) -> Transform3D:
	var t := Transform3D.IDENTITY
	var cur: Node3D = node
	while cur != null and cur != ancestor:
		t = cur.transform * t
		cur = cur.get_parent() as Node3D
	return t
