import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Set

from . import transforms
from .scene_builder import NodePathValue, SceneNode

Vector = Tuple[float, float, float]

class ExtResourceRef(str):
    """
    Sentinel so _format_value can emit ExtResource(...) for texture slots.
    """
    pass


class SubResourceRef(str):
    """
    Sentinel so _format_value can emit SubResource(...) for nested sub-resources.
    """
    pass


class SceneWriter:
    """
    Serializes SceneNode trees into .tscn files with ext/sub-resources.
    """

    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)
        self.ext_resources: Dict[str, int] = {}
        self.sub_resources: Dict[str, Tuple[int, Dict[str, object]]] = {}
        self._next_ext_id = 1
        self._next_sub_id = 1
        self._physics_material_files: Dict[str, Dict[str, object]] = {}
        # Cache GLTF node structure (parents, indices, mesh flags, root ordering)
        self._gltf_node_cache: Dict[str, Dict[str, object]] = {}

    def write(self, root: SceneNode, scene_path: Path) -> Path:
        self.ext_resources.clear()
        self.sub_resources.clear()
        self._next_ext_id = 1
        self._next_sub_id = 1
        self._physics_material_files = {}

        self._collect_resources(root)

        ext_lines = self._write_ext_resources()
        sub_lines = self._write_sub_resources()
        node_lines: List[str] = []
        self._write_node(root, parent_path=None, lines=node_lines)

        load_steps = len(self.ext_resources) + len(self.sub_resources) + 1
        header = [f"[gd_scene load_steps={load_steps} format=3]\n"]
        content = header + ext_lines + sub_lines + node_lines

        scene_path.parent.mkdir(parents=True, exist_ok=True)
        scene_path.write_text("\n".join(content), encoding="utf-8")
        self._write_physics_material_files()
        return scene_path

    @staticmethod
    def build_mesh_wrapper_tree(
        scene_name: str,
        base_mesh_path: str,
        overrides: Optional[Dict[Optional[str], Dict[str, object]]] = None,
        mesh_scale: Optional[Tuple[float, float, float]] = None,
        include_gltf_placeholders: bool = False,
    ) -> SceneNode:
        """
        Builds a SceneNode tree for a mesh wrapper whose root node directly instances
        the GLTF.
        """
        scene_transform = transforms.identity_transform()
        if mesh_scale:
            transforms.apply_scale_to_transform(scene_transform, mesh_scale)
        
        root = SceneNode(
            name=scene_name,
            type=None,
            transform=scene_transform,
            instance_path=base_mesh_path,
        )
        if include_gltf_placeholders:
            root.metadata["_emit_gltf_placeholders"] = True

        overrides = overrides or {}
        root_override = overrides.get(None)
        if root_override:
            root.material_override = root_override

        apply_submesh_overrides = str(base_mesh_path).lower().endswith((".gltf", ".glb"))
        for sub_name, mat in overrides.items():
            if sub_name is None or not apply_submesh_overrides:
                continue
            root.properties[f"{sub_name}:surface_material_override/0"] = mat

        return root

    # Resource collection ------------------------------------------------------
    def _collect_resources(self, node: SceneNode):
        if node.instance_path:
            self._register_ext(node.instance_path)

        if node.mesh:
            if node.mesh["type"] == "external":
                path = node.mesh["path"]
                self._register_ext(path)
            else:
                key = self._mesh_key(node.mesh)
                self._register_sub(key, node.mesh)

        if node.shape:
            if node.shape.get("type") == "ConcavePolygonShape3D" and node.shape.get("path"):
                # Keep as metadata-only; concave needs Godot to import mesh
                pass
            else:
                key = f"shape:{json.dumps(node.shape, sort_keys=True)}"
                self._register_sub(key, node.shape)

        if node.material_override:
            mat_key = self._material_key(node.material_override)
            self._register_material_textures(node.material_override)
            self._register_sub(mat_key, node.material_override)
        
        # Check for PhysicsMaterial in physics_material_override property
        physics_mat = node.properties.get("physics_material_override")
        if physics_mat and isinstance(physics_mat, dict):
            mat_path = physics_mat.get("_file")
            payload = {k: v for k, v in physics_mat.items() if k not in {"_file", "type"}}
            if mat_path:
                self._register_ext(mat_path)
                self._physics_material_files.setdefault(mat_path, {}).update(payload)
            else:
                phys_key = f"physics_material:{json.dumps(physics_mat, sort_keys=True)}"
                self._register_sub(phys_key, physics_mat)

        script_path = node.properties.get("script")
        if isinstance(script_path, str) and script_path.lower().endswith(".gd"):
            self._register_ext(script_path)

        # Register any dict-based resources stored directly on properties (e.g., Environment)
        for val in node.properties.values():
            self._register_payload_dict(val)
        
        # Also check for material overrides in properties (for GLTF submeshes)
        for prop, val in node.properties.items():
            if prop.endswith(":surface_material_override/0") and isinstance(val, dict):
                mat_key = self._material_key(val)
                self._register_material_textures(val)
                self._register_sub(mat_key, val)

        for child in node.children:
            self._collect_resources(child)

    def _register_payload_dict(self, payload: object) -> None:
        """
        Recursively registers sub-resources embedded as dictionaries on node properties.
        """
        if not isinstance(payload, dict):
            return

        if payload.get("_file"):
            # External resource; handled separately.
            return

        for val in payload.values():
            self._register_payload_dict(val)

        if payload.get("type"):
            key = self._resource_key(payload)
            self._register_sub(key, payload)

    def _register_ext(self, path: str):
        if path not in self.ext_resources:
            self.ext_resources[path] = self._next_ext_id
            self._next_ext_id += 1

    def _register_sub(self, key: str, payload: Dict[str, object]):
        if key not in self.sub_resources:
            self.sub_resources[key] = (self._next_sub_id, payload)
            self._next_sub_id += 1

    def _register_material_textures(self, material: Dict[str, object]) -> None:
        """
        Adds ext_resource entries for any texture paths referenced by a material override.
        """
        for key, path in material.items():
            if isinstance(path, str) and key.endswith("_texture"):
                self._register_ext(path)

    # Writing helpers ----------------------------------------------------------
    def _write_ext_resources(self) -> List[str]:
        lines: List[str] = []
        for path, idx in self.ext_resources.items():
            godot_path = f"res://{path}"
            res_type = self._guess_ext_type(path)
            lines.append(f'[ext_resource type="{res_type}" path="{godot_path}" id={idx}]')
        if lines:
            lines.append("")  # spacer
        return lines

    def _write_sub_resources(self) -> List[str]:
        lines: List[str] = []
        for key, (idx, payload) in self.sub_resources.items():
            res_type = self._resource_type_for_payload(payload)
            lines.append(f'[sub_resource type="{res_type}" id={idx}]')
            for prop, val in self._subresource_properties(payload).items():
                lines.append(f"{prop} = {self._format_value(val)}")
            lines.append("")  # spacer
        return lines

    def _write_physics_material_files(self) -> None:
        """
        Writes external PhysicsMaterial resources collected from scene nodes.
        """
        for rel_path, payload in self._physics_material_files.items():
            target_path = self.project_root / rel_path
            target_path.parent.mkdir(parents=True, exist_ok=True)

            values = {"friction": 1.0, "bounce": 0.0, "rough": False, "absorbent": False}
            values.update(payload)

            lines: List[str] = ['[gd_resource type="PhysicsMaterial" format=3]', "", "[resource]"]
            for key in ("friction", "bounce", "rough", "absorbent"):
                if key in values:
                    lines.append(f"{key} = {self._format_value(values[key])}")
            if lines and lines[-1] != "":
                lines.append("")
            target_path.write_text("\n".join(lines), encoding="utf-8")

    def _write_node(self, node: SceneNode, parent_path: Optional[str], lines: List[str]):
        instance_id = None
        if node.mesh and node.mesh.get("type") == "external":
            ext_id = self.ext_resources.get(node.mesh["path"])
            ext_type = self._guess_ext_type(node.mesh["path"])
            if ext_type == "PackedScene":
                instance_id = ext_id
        if node.instance_path:
            instance_id = self.ext_resources.get(node.instance_path)

        header_parts = [f'[node name="{node.name}"']
        if node.type and instance_id is None:
            header_parts.append(f'type="{node.type}"')
        if parent_path is not None:
            header_parts.append(f'parent="{parent_path}"')
        if instance_id is not None:
            header_parts.append(f'instance=ExtResource("{instance_id}")')
        header_parts.append("]")
        lines.append(" ".join(header_parts))

        transform = node.transform or transforms.identity_transform()
        scale = transform.get("scale", (1, 1, 1))
        matrix = transform.get("matrix")
        transform3d = transform.get("transform3d")
        matrix_includes_scale = transform.get("matrix_includes_scale", False)
        
        if node.name == "gripper_hand_visual":
            print(f"DEBUG SceneWriter: node={node.name}, matrix_includes_scale={matrix_includes_scale}")
            print(f"DEBUG SceneWriter: transform3d={transform3d}")

        if matrix is not None and not matrix_includes_scale:
            # Rebuild Transform3D from the matrix. Apply scale only if it hasn't been baked yet.
            effective_matrix = matrix
            if not self._is_identity_scale(scale):
                effective_matrix = transforms.matrix_with_scale(matrix, scale)
            transform3d = transforms.matrix_to_transform3d(effective_matrix)
        # If matrix_includes_scale is True, use the transform3d that was already computed

        if transform3d is not None and not self._is_identity_transform(transform3d):
            lines.append(f"transform = Transform3D({self._format_transform3d(transform3d)})")
        else:
            pos = transform.get("position", (0, 0, 0))
            rot = transform.get("rotation", (0, 0, 0))
            lines.append(f"position = {self._format_vector3(pos)}")
            lines.append(f"rotation = {self._format_vector3(rot)}")
            lines.append(f"scale = {self._format_vector3(scale)}")

        # Mesh/shape
        if node.mesh and node.mesh.get("type") != "external":
            key = self._mesh_key(node.mesh)
            sub_id = self.sub_resources.get(key, (None,))[0]
            if sub_id:
                lines.append(f"mesh = SubResource(\"{sub_id}\")")
        elif node.mesh and node.mesh.get("type") == "external":
            ext_id = self.ext_resources.get(node.mesh["path"])
            ext_type = self._guess_ext_type(node.mesh["path"])
            if ext_type != "PackedScene" and ext_id:
                lines.append(f"mesh = ExtResource(\"{ext_id}\")")

        if node.shape:
            if node.shape.get("type") == "ConcavePolygonShape3D":
                if node.shape.get("path"):
                    lines.append(f"# Collision mesh: {node.shape.get('path')}")
            else:
                key = f"shape:{json.dumps(node.shape, sort_keys=True)}"
                sub_id = self.sub_resources.get(key, (None,))[0]
                if sub_id:
                    lines.append(f"shape = SubResource(\"{sub_id}\")")

        # Properties and metadata (collect submesh overrides for later)
        submesh_overrides = {}
        for prop, val in node.properties.items():
            if prop.endswith(":surface_material_override/0") and isinstance(val, dict):
                # Extract submesh name to create as a separate child node
                submesh_name = prop.split(":")[0]
                submesh_overrides[submesh_name] = val
            elif prop == "physics_material_override" and isinstance(val, dict):
                mat_path = val.get("_file")
                if mat_path:
                    ext_id = self.ext_resources.get(mat_path)
                    if ext_id:
                        lines.append(f"physics_material_override = ExtResource(\"{ext_id}\")")
                    else:
                        lines.append(f"{prop} = {self._format_value(val)}")
                else:
                    # Convert physics_material_override dict to SubResource reference
                    phys_key = f"physics_material:{json.dumps(val, sort_keys=True)}"
                    phys_id = self.sub_resources.get(phys_key, (None,))[0]
                    if phys_id:
                        lines.append(f"physics_material_override = SubResource(\"{phys_id}\")")
            elif prop == "script" and isinstance(val, str):
                ext_id = self.ext_resources.get(val)
                if ext_id:
                    lines.append(f"script = ExtResource(\"{ext_id}\")")
                else:
                    lines.append(f"{prop} = {self._format_value(val)}")
            elif isinstance(val, dict) and val.get("type"):
                res_key = self._resource_key(val)
                res_id = self.sub_resources.get(res_key, (None,))[0]
                if res_id:
                    lines.append(f"{prop} = SubResource(\"{res_id}\")")
                else:
                    lines.append(f"{prop} = {self._format_value(val)}")
            else:
                lines.append(f"{prop} = {self._format_value(val)}")

        # Handle material_override (generic, apply to root or distribute to children)
        if node.material_override:
            mat_key = self._material_key(node.material_override)
            mat_id = self.sub_resources.get(mat_key, (None,))[0]

            if mat_id:
                write_to_root = True
                # Check if this is an instanced GLTF where root might not be the mesh
                if node.instance_path and node.instance_path.lower().endswith((".gltf", ".glb")):
                    structure = self._get_gltf_structure(node.instance_path)
                    if structure:
                        mesh_nodes = structure.get("mesh_nodes", set())
                        root_nodes = structure.get("root_nodes", [])
                        # If no root node is a mesh node, we must apply to children
                        if not any(r in mesh_nodes for r in root_nodes) and mesh_nodes:
                            write_to_root = False
                            # Apply to all meshes that don't have an override yet
                            for m_name in mesh_nodes:
                                if m_name not in submesh_overrides:
                                    submesh_overrides[m_name] = node.material_override

                if write_to_root:
                    lines.append(f"surface_material_override/0 = SubResource(\"{mat_id}\")")

        emitted_submesh_nodes: Set[str] = set(submesh_overrides.keys())

        for key, val in node.metadata.items():
            if key.startswith("_"):
                continue
            lines.append(f'metadata/{key} = {self._format_value(val)}')

        lines.append("")  # spacer

        # Build child path (Godot uses "." for the root)
        if parent_path is None:
            current_path = "."
        elif parent_path == ".":
            current_path = node.name
        else:
            current_path = f"{parent_path}/{node.name}"

        for child in node.children:
            self._write_node(child, parent_path=current_path, lines=lines)
            emitted_submesh_nodes.add(child.name)

        # Write submesh override nodes as children of the instance
        for submesh_name, material in submesh_overrides.items():
            mat_key = self._material_key(material)
            mat_id = self.sub_resources.get(mat_key, (None,))[0]
            if mat_id:
                # Get the node info from the instanced scene
                parent_name, index = self._get_gltf_node_info(node, submesh_name)
                parent_path = self._compose_parent_path(current_path, parent_name)
                index_suffix = f' index="{index}"' if index is not None else ""
                lines.append(f'[node name="{submesh_name}" parent="{parent_path}"{index_suffix}]')
                lines.append(f'surface_material_override/0 = SubResource("{mat_id}")')
                lines.append("")  # spacer
                emitted_submesh_nodes.add(submesh_name)

        if node.metadata.get("_emit_gltf_placeholders"):
            self._write_gltf_placeholders(node, current_path, emitted_submesh_nodes, lines)

    # Formatting ---------------------------------------------------------------
    def _compose_parent_path(self, current_path: str, parent_name: Optional[str]) -> str:
        """
        Builds the parent path for nodes inside an instanced scene, prefixing with
        the current path when the instance is not at the root.
        """
        if not parent_name:
            return current_path if current_path else "."

        # Avoid duplicating the parent name when current_path already ends with it.
        if current_path and (
            current_path == parent_name or current_path.endswith(f"/{parent_name}")
        ):
            return current_path

        if current_path and current_path != ".":
            return f"{current_path}/{parent_name}"
        return parent_name

    def _write_gltf_placeholders(
        self,
        node: SceneNode,
        current_path: str,
        emitted: Set[str],
        lines: List[str],
    ) -> None:
        """
        Emits stub nodes mirroring the GLTF mesh node hierarchy so material overrides
        can be applied later, even if no overrides are present during generation.
        """
        gltf_path = node.instance_path
        if not gltf_path:
            if node.mesh and node.mesh.get("type") == "external":
                gltf_path = node.mesh.get("path")
        if not gltf_path:
            return
        lower_path = str(gltf_path).lower()
        if not lower_path.endswith((".gltf", ".glb")):
            return

        structure = self._get_gltf_structure(gltf_path)
        if not structure:
            return

        node_map: Dict[str, Tuple[Optional[str], Optional[int]]] = structure.get("node_map", {})
        mesh_nodes: Set[str] = structure.get("mesh_nodes", set())
        root_nodes: List[str] = structure.get("root_nodes", [])
        root_order: Dict[str, int] = structure.get("root_order", {})

        targets = mesh_nodes or set(root_nodes)
        for mesh_name in targets:
            if mesh_name in emitted:
                continue
            if mesh_name == node.name:
                continue
            parent_name, index = node_map.get(mesh_name, (None, None))
            parent_path = self._compose_parent_path(current_path, parent_name)
            if parent_name is None:
                # Root nodes use ordering from the GLTF scene if available
                index = root_order.get(mesh_name)
            index_suffix = f' index="{index}"' if index is not None else ""
            lines.append(f'[node name="{mesh_name}" parent="{parent_path}"{index_suffix}]')
            lines.append("")

    def _format_value(self, val):
        if isinstance(val, NodePathValue):
            return f"NodePath(\"{val}\")"
        if isinstance(val, ExtResourceRef):
            return f"ExtResource(\"{val}\")"
        if isinstance(val, SubResourceRef):
            return f"SubResource(\"{val}\")"
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, (int, float)):
            return f"{val:.6g}"
        if isinstance(val, (list, tuple)):
            if len(val) == 3:
                return self._format_vector3(val)
            if len(val) == 2:
                return f"Vector2({val[0]:.6g}, {val[1]:.6g})"
            if len(val) == 4:
                return f"Color({val[0]:.6g}, {val[1]:.6g}, {val[2]:.6g}, {val[3]:.6g})"
        if isinstance(val, dict):
            return json.dumps(val)
        return f'"{val}"'

    def _format_transform3d(self, values) -> str:
        return ", ".join(f"{float(v):.6g}" for v in values)

    def _format_vector3(self, vec: Vector) -> str:
        x, y, z = vec
        return f"Vector3({x:.6g}, {y:.6g}, {z:.6g})"

    def _is_identity_scale(self, scale: Vector) -> bool:
        return all(abs(s - 1.0) < 1e-9 for s in scale)

    def _is_identity_transform(self, values: Tuple[float, ...]) -> bool:
        if not values or len(values) != 12:
            return False
        # Basis rows and origin
        expected = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
        return all(abs(v - e) < 1e-6 for v, e in zip(values, expected))

    def _mesh_key(self, mesh: Dict[str, object]) -> str:
        return f"mesh:{json.dumps(mesh, sort_keys=True)}"

    def _material_key(self, material: Dict[str, object]) -> str:
        return f"material:{json.dumps(material, sort_keys=True)}"

    def _resource_key(self, payload: Dict[str, object]) -> str:
        return f"resource:{json.dumps(payload, sort_keys=True)}"

    def _guess_ext_type(self, path: str) -> str:
        ext = Path(path).suffix.lower()
        if ext in {".tscn", ".scn"}:
            return "PackedScene"
        if ext in {".glb", ".gltf", ".dae", ".obj", ".fbx"}:
            return "PackedScene"
        if ext in {".png", ".jpg", ".jpeg", ".tga", ".bmp"}:
            return "Texture2D"
        if ext in {".gd"}:
            return "Script"
        if ext in {".tres"}:
            return "PhysicsMaterial"
        return "ArrayMesh"

    def _get_gltf_node_info(self, node: SceneNode, submesh_name: str) -> Tuple[Optional[str], Optional[int]]:
        """
        For an instanced GLTF/GLB scene, determines the parent node name and child index
        for a submesh node, by parsing the GLTF JSON structure.
        Returns (parent_name, index) or (None, None) if not found.
        """
        if not node.instance_path and not (node.mesh and node.mesh.get("type") == "external"):
            return (None, None)
        
        # Get the GLTF path
        gltf_path = node.instance_path
        if not gltf_path and node.mesh:
            gltf_path = node.mesh.get("path")
        
        if not gltf_path:
            return (None, None)
        
        # Only handle GLTF/GLB files
        if not gltf_path.lower().endswith((".gltf", ".glb")):
            return (None, None)
        
        structure = self._get_gltf_structure(gltf_path)
        if not structure:
            return (None, None)

        node_map: Dict[str, Tuple[Optional[str], Optional[int]]] = structure.get("node_map", {})
        return node_map.get(submesh_name, (None, None))
    
    def _get_gltf_structure(self, gltf_path: str) -> Dict[str, object]:
        """
        Returns cached GLTF structure for the given path, parsing if needed.
        """
        if gltf_path in self._gltf_node_cache:
            return self._gltf_node_cache[gltf_path]
        structure = self._parse_gltf_structure(gltf_path)
        self._gltf_node_cache[gltf_path] = structure
        return structure

    def _parse_gltf_structure(self, gltf_path: str) -> Dict[str, object]:
        """
        Parses a GLTF file to build a map of node_name -> (parent_name, index_in_parent),
        along with mesh node names and root ordering.
        """
        full_path = self.project_root / gltf_path
        if not full_path.exists():
            return {}
        
        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}
        
        nodes = data.get('nodes', [])
        if not nodes:
            return {}

        root_indices: List[int] = []
        for scene in data.get('scenes', []):
            root_indices.extend(scene.get('nodes', []))

        root_order = {}
        for order, idx in enumerate(root_indices):
            if idx < len(nodes):
                name = nodes[idx].get('name', f'node_{idx}')
                root_order[name] = order

        node_map: Dict[str, Tuple[Optional[str], Optional[int]]] = {}
        mesh_nodes: Set[str] = set()
        
        for i, node_data in enumerate(nodes):
            node_name = node_data.get('name', f'node_{i}')
            if 'mesh' in node_data:
                mesh_nodes.add(node_name)
            children = node_data.get('children', []) or []
            
            for child_idx, child_node_idx in enumerate(children):
                if child_node_idx < len(nodes):
                    child_node_data = nodes[child_node_idx]
                    child_name = child_node_data.get('name', f'node_{child_node_idx}')
                    node_map[child_name] = (node_name, child_idx)
        
        root_nodes = [nodes[idx].get('name', f'node_{idx}') for idx in root_indices if idx < len(nodes)]
        return {
            "node_map": node_map,
            "mesh_nodes": mesh_nodes,
            "root_nodes": root_nodes,
            "root_order": root_order,
        }

    def _resource_type_for_payload(self, payload: Dict[str, object]) -> str:
        kind = payload.get("type")
        if kind == "box":
            return "BoxMesh"
        if kind == "sphere":
            return "SphereMesh"
        if kind == "cylinder":
            return "CylinderMesh"
        if kind == "plane":
            return "PlaneMesh"
        if kind == "StandardMaterial3D":
            return "StandardMaterial3D"
        if kind in {"Environment", "Sky", "SkyMaterial", "ProceduralSkyMaterial"}:
            return kind
        # Check if it's a PhysicsMaterial (has friction but no type)
        if "friction" in payload and "type" not in payload:
            return "PhysicsMaterial"
        return str(kind)

    def _subresource_properties(self, payload: Dict[str, object]) -> Dict[str, object]:
        kind = payload.get("type")
        if kind == "box":
            size = payload.get("size", (1, 1, 1))
            return {"size": size}
        if kind == "sphere":
            return {"radius": payload.get("radius", 0.5)}
        if kind == "cylinder":
            radius = payload.get("radius", 0.5)
            return {"top_radius": radius, "bottom_radius": radius, "height": payload.get("height", 1.0)}
        if kind == "plane":
            return {"size": payload.get("size", (1, 1))}

        # Collision shapes
        if payload.get("type") == "BoxShape3D":
            extents = payload.get("extents", (0.5, 0.5, 0.5))
            size = tuple(e * 2 for e in extents)
            return {"size": size}
        if payload.get("type") == "SphereShape3D":
            return {"radius": payload.get("radius", 0.5)}
        if payload.get("type") == "CylinderShape3D":
            return {"radius": payload.get("radius", 0.5), "height": payload.get("height", 1.0)}
        if payload.get("type") == "WorldBoundaryShape3D":
            return {}

        # PhysicsMaterial
        if "friction" in payload and "type" not in payload:
            props = {}
            if "friction" in payload:
                props["friction"] = payload["friction"]
            if "bounce" in payload:
                props["bounce"] = payload["bounce"]
            if "rough" in payload:
                props["rough"] = payload["rough"]
            if "absorbent" in payload:
                props["absorbent"] = payload["absorbent"]
            return props

        if payload.get("type") == "StandardMaterial3D":
            props = {}
            for key in (
                "albedo_color",
                "specular",
                "metallic",
                "roughness",
                "emission",
                "emission_enabled",
                "transparency",
                "ao_light_affect",
                "normal_enabled",
                "ao_on_uv2",
                "cull_mode",
                "shading_mode",
            ):
                if key in payload:
                    props[key] = payload[key]

            # Texture slots -> ExtResource references
            for tex_key, path in payload.items():
                if not tex_key.endswith("_texture") or not path:
                    continue
                ext_id = self.ext_resources.get(path)
                if ext_id:
                    props[tex_key] = ExtResourceRef(ext_id)
            return props
        if payload.get("type") == "Environment":
            props = {}
            sky_payload = payload.get("sky")
            if isinstance(sky_payload, dict):
                sky_key = self._resource_key(sky_payload)
                sky_id = self.sub_resources.get(sky_key, (None,))[0]
                if sky_id:
                    props["sky"] = SubResourceRef(sky_id)

            for key in (
                "background_mode",
                "background_color",
                "ambient_light_source",
                "ambient_light_color",
                "ambient_light_energy",
                "ambient_light_sky_contribution",
                "reflected_light_source",
                "background_energy",
                "tonemap_mode",
                "tonemap_exposure",
                "glow_enabled",
                "glow_intensity",
            ):
                if key in payload:
                    props[key] = payload[key]
            return props
        if payload.get("type") == "Sky":
            props = {}
            sky_mat = payload.get("sky_material")
            if isinstance(sky_mat, dict):
                mat_key = self._resource_key(sky_mat)
                mat_id = self.sub_resources.get(mat_key, (None,))[0]
                if mat_id:
                    props["sky_material"] = SubResourceRef(mat_id)
            return props
        if payload.get("type") in {"SkyMaterial", "ProceduralSkyMaterial"}:
            return {}

        return {}
