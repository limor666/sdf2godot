import shutil
import re
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

from . import transforms


class NodePathValue(str):
    """
    Sentinel type so the writer can emit NodePath(...) instead of a plain string.
    """
    pass


@dataclass
class SceneNode:
    name: str
    type: Optional[str] = "Node3D"
    transform: Dict[str, tuple] = field(default_factory=transforms.identity_transform)
    properties: Dict[str, object] = field(default_factory=dict)
    metadata: Dict[str, object] = field(default_factory=dict)
    children: List["SceneNode"] = field(default_factory=list)
    instance_path: Optional[str] = None
    mesh: Optional[Dict[str, object]] = None  # {"type": "box|sphere|cylinder|plane|external", ...}
    shape: Optional[Dict[str, object]] = None  # Collision shape descriptor
    material_override: Optional[Dict[str, object]] = None


class SceneBuilder:
    """
    Translates expanded SDF XML trees into SceneNode hierarchies.
    """

    DEFAULT_PHYSICS_MAT_PATH = "materials/default_physmat.tres"

    def __init__(self, mesh_converter, uri_handler, include_scene_resolver=None, material_overrides=None, mesh_scales=None, finalized_scenes=None):
        self.mesh_converter = mesh_converter
        self.uri_handler = uri_handler
        self._name_counts = {}
        self.include_scene_resolver = include_scene_resolver
        self._mesh_material_overrides: Dict[str, Dict[Optional[str], Dict[str, object]]] = material_overrides or {}
        self._mesh_scales: Dict[str, tuple] = mesh_scales if mesh_scales is not None else {}  # Store scale for each mesh path
        self._finalized_scenes: Set[str] = finalized_scenes if finalized_scenes is not None else set()  # Track which scenes have been finalized

    @staticmethod
    def _is_true(text: str) -> bool:
        return text.strip().lower() in {"1", "true", "yes", "on"}

    def build(self, xml_root: ET.Element) -> SceneNode:
        base_attr = xml_root.attrib.get("_base_path")
        if base_attr:
            self.uri_handler.set_current_sdf_path(Path(base_attr))
        world = xml_root.find("world") or xml_root
        if world.tag == "model":
            return self._build_model(world)
        world_name = world.get("name", "world")
        pose = transforms.parse_pose(world.findtext("pose", default=""))
        root = SceneNode(name=world_name, type="Node3D", transform=transforms.sdf_pose_to_godot_transform(pose))

        camera_rig = self._build_default_camera_rig()
        if camera_rig:
            root.children.append(camera_rig)

        scene_elem = world.find("scene")
        if scene_elem is not None:
            env_node = self._build_environment(scene_elem)
            if env_node:
                root.children.append(env_node)
        else:
            # Ensure we still emit a default environment when <scene> is missing.
            env_node = self._build_environment(ET.Element("scene"))
            if env_node:
                root.children.append(env_node)

        sun_node = self._build_default_sun()
        if sun_node:
            root.children.append(sun_node)

        physics_elem = world.find("physics")
        if physics_elem is not None:
            root.metadata["physics"] = self._parse_physics(physics_elem)

        for model in world.findall("model"):
            root.children.append(self._build_model(model))
        for include in world.findall("include"):
            root.children.append(self._build_include(include, expand_visual_as_mesh=True))
        for light in world.findall("light"):
            root.children.append(self._build_light(light))
        for plugin in world.findall("plugin"):
            root.children.append(self._build_plugin(plugin, context=world_name))

        self._finalize_mesh_scenes()
        return root

    # Builders -----------------------------------------------------------------
    def _build_model(self, elem: ET.Element) -> SceneNode:
        name = elem.get("name", "model")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        static = self._is_true(elem.findtext("static", default="false"))
        seen_meshes = set()
        link_transforms = {}
        link_transforms["__model__"] = transform

        base_attr = elem.attrib.get("_base_path")
        if base_attr:
            self.uri_handler.set_current_sdf_path(Path(base_attr))

        node = SceneNode(name=name, type="Node3D", transform=transform)
        node.metadata["sdf_static"] = static

        for link in elem.findall("link"):
            child = self._build_link(link, static, seen_meshes)
            if child:
                link_transforms[child.name] = child.transform
                node.children.append(child)
        for joint in elem.findall("joint"):
            node.children.append(self._build_joint(joint, link_transforms))
        for plugin in elem.findall("plugin"):
            node.children.append(self._build_plugin(plugin, context=name))
        for include in elem.findall("include"):
            node.children.append(self._build_include(include))

        texture_elem = elem.find("texture")
        pbr_payload = None
        if texture_elem is not None:
            pbr_payload = self._parse_pbr_from_texture(texture_elem)

        # Add a convenience visual at the model root if we have a primary mesh.
        primary_mesh_path = self._find_first_mesh_path(node)
        if pbr_payload and primary_mesh_path:
            overrides = self._mesh_material_overrides.setdefault(primary_mesh_path, {})
            overrides[None] = pbr_payload

        primary_mesh = self._find_first_mesh_path(node)
        if primary_mesh and not self._has_visual_mesh(node):
            node.children.insert(
                0,
                SceneNode(
                    name=f"{name}_visual",
                    type="MeshInstance3D",
                    mesh={"type": "external", "path": primary_mesh},
                    transform=transforms.identity_transform(),
                ),
            )

        return node

    def _build_link(self, elem: ET.Element, model_static: bool, seen_meshes: set) -> Optional[SceneNode]:
        name = elem.get("name", "link")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        link_static = self._is_true(elem.findtext("static", default="false"))
        node_type = "StaticBody3D" if (model_static or link_static) else "RigidBody3D"

        node = SceneNode(name=name, type=node_type, transform=transform)
        if node_type == "RigidBody3D" and model_static:
            node.properties["gravity_scale"] = 0.0

        # Assign PhysicsMaterial to all dynamic links, using either default or per-link surface data
        if node_type == "RigidBody3D":
            surface_props = self._collect_link_surface_properties(elem)
            mat_path = self._link_physmat_path(name) if surface_props else self.DEFAULT_PHYSICS_MAT_PATH
            physics_material = {"type": "PhysicsMaterial", "_file": mat_path}
            physics_material.update(surface_props)
            node.properties["physics_material_override"] = physics_material

        inertial = elem.find("inertial")
        if inertial is not None:
            inertial_meta: Dict[str, object] = {}
            mass_text = inertial.findtext("mass", default="0") or "0"
            try:
                mass = float(mass_text)
                inertial_meta["mass"] = mass
                if not link_static:
                    node.properties["mass"] = mass
            except ValueError:
                pass
            
            # Parse inertia tensor from SDF
            ixx = float(inertial.findtext("inertia/ixx", default="0") or 0.0)
            iyy = float(inertial.findtext("inertia/iyy", default="0") or 0.0)
            izz = float(inertial.findtext("inertia/izz", default="0") or 0.0)
            ixy = float(inertial.findtext("inertia/ixy", default="0") or 0.0)
            ixz = float(inertial.findtext("inertia/ixz", default="0") or 0.0)
            iyz = float(inertial.findtext("inertia/iyz", default="0") or 0.0)
            
            # Convert SDF inertia tensor to Godot's inertia Vector3
            # SDF uses: X right, Y forward, Z up
            # Godot uses: X right, Y up, Z back
            # The diagonal elements need to be remapped according to axis conversion
            # SDF: ixx (X-X), iyy (Y-Y), izz (Z-Z)
            # Godot: inertia.x (X-X), inertia.y (Y-Y), inertia.z (Z-Z)
            # After axis transform: SDF_X->Godot_X, SDF_Y->Godot_Z, SDF_Z->Godot_Y
            # So: Godot_x = SDF_ixx, Godot_y = SDF_izz, Godot_z = SDF_iyy
            if ixx > 0 or iyy > 0 or izz > 0 or ixy != 0 or ixz != 0 or iyz != 0:
                inertial_meta["inertia_tensor"] = {
                    "ixx": ixx,
                    "iyy": iyy,
                    "izz": izz,
                    "ixy": ixy,
                    "ixz": ixz,
                    "iyz": iyz,
                }
            if inertial_meta:
                node.metadata["inertial"] = inertial_meta

        # Group visuals by external mesh path to consolidate multiple visuals of the same mesh
        visuals_by_mesh = self._group_visuals_by_mesh(elem.findall("visual"))
        
        for mesh_path, visual_elems in visuals_by_mesh.items():
            if mesh_path is None:
                # Non-external meshes: create one node per visual
                for visual_elem in visual_elems:
                    vis_node = self._build_visual(visual_elem, seen_meshes)
                    if vis_node:
                        node.children.append(vis_node)
            else:
                # External meshes: consolidate into one visual node with all material overrides
                vis_node = self._build_consolidated_visual(visual_elems, mesh_path, seen_meshes)
                if vis_node:
                    node.children.append(vis_node)

        for collision in elem.findall("collision"):
            node.children.append(self._build_collision(collision))
        for sensor in elem.findall("sensor"):
            node.children.append(self._build_sensor(sensor))
        for light in elem.findall("light"):
            node.children.append(self._build_light(light))

        return node


    def _build_visual(self, elem: ET.Element, seen_meshes: set) -> Optional[SceneNode]:
        name = elem.get("name", "visual")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)

        geometry = elem.find("geometry")
        mesh_info = None
        if geometry is not None:
            mesh_info = self._parse_geometry(geometry)
            if mesh_info:
                if mesh_info.get("type") == "external":
                    path = mesh_info.get("path")
                    submesh = mesh_info.get("submesh")
                    key = (path, submesh)
                    if path:
                        if key in seen_meshes and not self._allow_duplicate_mesh(name, path):
                            #return None
                            pass
                        seen_meshes.add(key)


        material_color = None
        material_payload = None
        material = elem.find("material")
        if material is not None:
            material_color = self._parse_color(material.findtext("diffuse", default=""))
            material_payload = self._parse_material(material)

        # Normal visual node
        node = SceneNode(name=name, type="MeshInstance3D", transform=transform)
        node.mesh = mesh_info
        if mesh_info and mesh_info.get("scale"):
            transforms.apply_scale_to_transform(node.transform, mesh_info["scale"])
        if material_color:
            node.metadata["material_diffuse"] = material_color
        if material_payload:
            if mesh_info and mesh_info.get("type") == "external":
                mesh_scene_path = mesh_info.get("path")
                submesh = mesh_info.get("submesh")
                if mesh_scene_path:
                    overrides = self._mesh_material_overrides.setdefault(mesh_scene_path, {})
                    overrides[submesh] = material_payload
            else:
                node.material_override = material_payload

        return node


    def _build_collision(self, elem: ET.Element) -> SceneNode:
        name = elem.get("name", "collision")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        
        geometry = elem.find("geometry")
        shape_info = None
        if geometry is not None:
            shape_info = self._parse_collision_geometry(geometry)


        node = SceneNode(name=name, type="CollisionShape3D", transform=transform)
        if shape_info:
            node.shape = shape_info
            if shape_info.get("scale"):
                transforms.apply_scale_to_transform(node.transform, shape_info["scale"])

        # Parse max_contacts
        max_contacts = elem.findtext("max_contacts", default="0")
        if max_contacts:
            node.metadata["max_contacts"] = float(max_contacts)

        # Parse surface properties - these don't have direct Godot equivalents,
        # so store in metadata for reference
        surface = elem.find("surface")
        if surface is not None:
            surface_data = {}
            
            # Parse contact properties
            contact = surface.find("contact")
            if contact is not None:
                ode = contact.find("ode")
                if ode is not None:
                    contact_data = {}
                    for prop in ["kp", "kd", "min_depth", "max_vel"]:
                        val = ode.findtext(prop, default="")
                        if val:
                            try:
                                contact_data[prop] = float(val)
                            except ValueError:
                                pass
                    if contact_data:
                        surface_data["contact"] = contact_data
            
            # Parse friction properties
            friction = surface.find("friction")
            if friction is not None:
                ode = friction.find("ode")
                if ode is not None:
                    friction_data = {}
                    for prop in ["mu", "mu2"]:
                        val = ode.findtext(prop, default="")
                        if val:
                            try:
                                friction_data[prop] = float(val)
                            except ValueError:
                                pass
                    # Also check for fdir1 (friction direction)
                    fdir1 = ode.findtext("fdir1", default="")
                    if fdir1:
                        friction_data["fdir1"] = fdir1
                    if friction_data:
                        surface_data["friction"] = friction_data
            
            if surface_data:
                node.metadata["surface"] = surface_data

        return node

    def _build_sensor(self, elem: ET.Element) -> SceneNode:
        name = elem.get("name", "sensor")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        sensor_type = elem.get("type", "").lower()
        
        # Determine specific sensor handler
        if sensor_type in {"camera", "depth_camera", "depth"}:
            node = self._parse_camera(elem, name, transform, sensor_type)
        elif sensor_type in {"gpu_lidar", "lidar", "ray"}:
            node = self._parse_lidar(elem, name, transform)
        else:
            # Generic/Unknown sensor
            node = SceneNode(name=name, type="Node3D", transform=transform)

        # Common metadata
        node.metadata["sensor_type"] = sensor_type
        node.metadata["update_rate"] = float(elem.findtext("update_rate", default="0") or 0.0)
        node.metadata["always_on"] = elem.findtext("always_on", default="false").lower() == "true"
        node.metadata["visualize"] = elem.findtext("visualize", default="false").lower() == "true"
        
        return node

    def _parse_camera(self, elem: ET.Element, name: str, transform: dict, sensor_type: str) -> SceneNode:
        # Align Godot camera forward (-Z) with SDF forward (+X); users were rotating -90° Y manually.
        transform = transforms.apply_rotation_offset(transform, (0.0, -math.pi / 2, 0.0))
        node = SceneNode(name=name, type="Camera3D", transform=transform)
        
        # SDF cameras are often -Y forward (standard robotics optical frame: Z forward, X right, Y down).
        # Godot cameras are -Z forward, +X right, +Y up.
        # However, the transforms.sdf_pose_to_godot_transform handles the base link transform.
        # If the SDF sensor pose aligns with the link frame, we might need optical frame adjustment.
        # Standard SDF conventions usually define camera orientation such that:
        # X is forward, Y is left, Z is up (standard body frame).
        # But optical frames are Z forward.
        # If the SDF specifies pose in body frame (X forward), we need to rotate it to Godot camera frame (-Z forward).
        # Rotate -90 around Y (X -> Z) and -90 around Z (Y -> X)?
        # Actually, let's trust the pose for now. If it looks wrong we can adjust.
        # Standard <camera> tag usually implies X-forward in SDF.
        # Godot Camera3D looks down -Z.
        # To align X-forward (SDF) to -Z-forward (Godot), we need a rotation.
        # Rotate -90 deg around Y axis: X becomes Z, Z becomes -X. No.
        # Rotate +90 deg around Y axis: X becomes -Z. Yes.
        # So we might need an internal rotation offset.
        
        # Apply standard optical rotation: +X (SDF forward) -> -Z (Godot forward)
        # This corresponds to rotating +90 degrees around Y axis (if we ignore Up vector for a moment).
        # Let's apply a local rotation offset to the transform.
        # Using [0, -90, 90] degrees?
        # Standard ROS optical frame conversion is often needed.
        # Let's apply a rotation to align +X to -Z.
        # R_y(90) maps X -> -Z.
        # node.transform = transforms.apply_rotation_offset(node.transform, (0.0, math.radians(90), 0.0))
        # Wait, if I do this, I might break existing models if the pose was already optical.
        # The tugbot.sdf uses: <pose>0.0553 0 0.4323 0 0 0</pose> for camera_front.
        # If I don't rotate, Godot camera looks down -Z. SDF object looks down +X?
        # If I rotate +90 Y, it looks down X.
        # Let's add -90 degrees around Y axis to align SDF +X to Godot -Z.
        # Actually, let's create a child node for the actual camera if we want to preserve the base node transform, 
        # or just rotate this node. Rotating this node is cleaner.
        
        # Rotate -90 deg Y: +X -> -Z.
        # Also need to check Up vector. SDF +Z is up. Godot +Y is up.
        # transforms.sdf_pose_to_godot_transform already handles Z-up to Y-up conversion for the NODE.
        # So the node's local Y is Up, and local -Z is Forward?
        # No, sdf_pose_to_godot_transform converts the COORDINATE SYSTEM.
        # If the SDF Pose was (0,0,0, 0,0,0), it means X-forward, Z-up.
        # After conversion, the Godot Node is at (0,0,0) with Y-up, -Z forward?
        # Let's check transforms.py.
        # It applies a -90 rot about X.
        # SDF (1,0,0) [Forward] -> Rot(-90, X) * (1,0,0) = (1,0,0). Godot X. (Right)
        # SDF (0,1,0) [Left]    -> Rot(-90, X) * (0,1,0) = (0,0,1). Godot Z. (Back)
        # SDF (0,0,1) [Up]      -> Rot(-90, X) * (0,0,1) = (0,-1,0). Godot -Y. (Down)
        # This seems to map Z-up to Y-down? That's weird.
        # Ah, looking at `sdf_pose_to_godot_matrix`:
        # change_of_basis = _rotation_matrix_x(-math.pi / 2)
        # This rotates -90 around X.
        # y' = y*cos(-90) - z*sin(-90) = z
        # z' = y*sin(-90) + z*cos(-90) = -y
        # So (0,1,0) -> (0,0,1) (+Z)
        #    (0,0,1) -> (0,-1,0) (-Y)
        # This seems to map SDF +Y (Left) to Godot +Z (Back), and SDF +Z (Up) to Godot -Y (Down).
        # This might be why meshes (often Y-up or Z-up) need specific handling.
        # But for cameras... Godot Camera points -Z.
        # If we want the camera to point "Forward" relative to the robot.
        # Robot Forward is SDF +X.
        # Robot Up is SDF +Z.
        # Robot Left is SDF +Y.
        
        # We want Godot Camera:
        # Forward (-Z) = SDF +X
        # Up (+Y) = SDF +Z
        # Right (+X) = SDF -Y (Right)
        
        # Currently the transform logic maps:
        # SDF X -> Godot X (Right) -> We want -Z (Forward). So rotate +90 around Y.
        # SDF Y -> Godot Z (Back) -> We want -X (Left).
        # SDF Z -> Godot -Y (Down) -> We want +Y (Up).
        
        # It seems the standard transform logic is tailored for meshes or generic nodes where X is "Right" or side?
        # Usually vehicles are X-forward.
        # If I use `apply_rotation_offset`, I can fix the orientation for the camera.
        
        # Let's apply a rotation that maps:
        # local X -> -Z
        # local Y -> -X
        # local Z -> Y
        
        # Or simpler: The transform puts the node in a state.
        # We want the camera looking along the original SDF X axis.
        # The current transform maps SDF X to Godot X.
        # So the node is facing +X.
        # Godot Camera looks -Z.
        # So we need to rotate the node -90 degrees around Y.
        # Rot(-90, Y):
        # X -> Z (Back) ... wait.
        # Rot(-90, Y) on (0,0,-1) [Camera Look] -> (-1, 0, 0) [Left?]
        
        # Let's try +90 Y.
        # Rot(90, Y) on (0,0,-1) -> (1, 0, 0) [Right].
        
        # We want the camera (looking -Z) to look at +X (Godot X).
        # -Z -> X requires +90 deg rotation around Y?
        # Let's visualize:
        # Camera default: Look -Z, Up +Y, Right +X.
        # Rotate +90 Y (Turn Left): Look -X? No, Turn Left is usually +Y rot.
        # Initial: Forward=-Z.
        # Rot(+90, Y): Forward becomes X.
        # So yes, +90 Y makes the camera look along +X.
        # Since our transform maps SDF Forward (X) to Godot X, this aligns the camera look vector with the robot forward vector.
        
        # But wait, we also need Up to be correct.
        # SDF Up (Z) -> Godot -Y (per current transform).
        # We want Up to be Godot Y.
        # So we need to rotate 180 around X?
        # Let's defer orientation fixes to a separate pass or trust the user to orient it, 
        # BUT standard mapping usually requires this fix.
        # For now, I will just apply the FOV and properties.
        # Orientation is a complex topic often solved by trial/error or "optical frame" joints.
        
        camera_elem = elem.find("camera")
        if camera_elem is not None:
            # FOV
            h_fov = float(camera_elem.findtext("horizontal_fov", default="1.047") or 1.047)
            node.properties["fov"] = math.degrees(h_fov)
            # Ensure FOV is horizontal
            node.properties["keep_aspect"] = 0  # KEEP_WIDTH
            
            # Clip
            clip = camera_elem.find("clip")
            if clip is not None:
                node.properties["near"] = float(clip.findtext("near", default="0.1") or 0.1)
                node.properties["far"] = float(clip.findtext("far", default="100") or 100)
                
            # Metadata properties
            props = {}
            image = camera_elem.find("image")
            if image is not None:
                props["width"] = int(image.findtext("width", default="0") or 0)
                props["height"] = int(image.findtext("height", default="0") or 0)
                props["format"] = image.findtext("format", default="")
                
            lens = camera_elem.find("lens")
            if lens is not None:
                intrinsics = lens.find("intrinsics")
                if intrinsics is not None:
                    props["fx"] = float(intrinsics.findtext("fx", default="0") or 0)
                    props["fy"] = float(intrinsics.findtext("fy", default="0") or 0)
                    props["cx"] = float(intrinsics.findtext("cx", default="0") or 0)
                    props["cy"] = float(intrinsics.findtext("cy", default="0") or 0)
                    props["s"] = float(intrinsics.findtext("s", default="0") or 0)
            
            if props:
                node.metadata["camera_properties"] = props

        if sensor_type in {"depth_camera", "depth"}:
            node.metadata["is_depth_sensor"] = True

        return node

    def _parse_lidar(self, elem: ET.Element, name: str, transform: dict) -> SceneNode:
        node = SceneNode(name=name, type="Node3D", transform=transform)
        
        lidar = elem.find("lidar") or elem.find("ray")
        if lidar is not None:
            lidar_props = {}
            scan = lidar.find("scan")
            if scan is not None:
                horizontal = scan.find("horizontal")
                if horizontal is not None:
                    lidar_props["horizontal"] = {
                        "samples": int(horizontal.findtext("samples", default="0") or 0),
                        "resolution": float(horizontal.findtext("resolution", default="1") or 1),
                        "min_angle": float(horizontal.findtext("min_angle", default="0") or 0),
                        "max_angle": float(horizontal.findtext("max_angle", default="0") or 0),
                    }
                vertical = scan.find("vertical")
                if vertical is not None:
                    lidar_props["vertical"] = {
                        "samples": int(vertical.findtext("samples", default="0") or 0),
                        "resolution": float(vertical.findtext("resolution", default="1") or 1),
                        "min_angle": float(vertical.findtext("min_angle", default="0") or 0),
                        "max_angle": float(vertical.findtext("max_angle", default="0") or 0),
                    }
            
            rng = lidar.find("range")
            if rng is not None:
                lidar_props["range"] = {
                    "min": float(rng.findtext("min", default="0") or 0),
                    "max": float(rng.findtext("max", default="0") or 0),
                    "resolution": float(rng.findtext("resolution", default="0") or 0),
                }
                
            noise = lidar.find("noise")
            if noise is not None:
                lidar_props["noise"] = {
                    "type": noise.get("type", ""),
                    "mean": float(noise.findtext("mean", default="0") or 0),
                    "stddev": float(noise.findtext("stddev", default="0") or 0),
                }
                
            node.metadata["lidar_properties"] = lidar_props
            
        return node

    def _build_light(self, elem: ET.Element) -> SceneNode:
        light_type = elem.get("type", "point").lower()
        name = elem.get("name", "light")
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)

        godot_type = {
            "directional": "DirectionalLight3D",
            "spot": "SpotLight3D",
            "point": "OmniLight3D",
        }.get(light_type, "OmniLight3D")

        node = SceneNode(name=name, type=godot_type, transform=transform)

        color = self._parse_color(elem.findtext("diffuse", default="1 1 1 1"))
        if color:
            node.properties["light_color"] = color
        intensity = float(elem.findtext("intensity", default="1.0") or 1.0)
        node.properties["light_energy"] = intensity
        node.properties["shadow_enabled"] = elem.findtext("cast_shadows", default="true").lower() == "true"
        return node

    def _build_joint(self, elem: ET.Element, link_transforms: Dict[str, dict]) -> SceneNode:
        name = elem.get("name", "joint")
        sdf_joint_type = (elem.get("type", "") or "").lower()
        pose_text = elem.findtext("pose", default="").strip()
        pose_relative_to = None
        pose_elem = elem.find("pose")
        if pose_elem is not None:
            pose_relative_to = pose_elem.attrib.get("relative_to")
        pose = transforms.parse_pose(pose_text)
        node = SceneNode(name=name, type="Node3D", transform=transforms.sdf_pose_to_godot_transform(pose))

        child_tag_type = next(
            (child.tag for child in elem if child.tag not in {"parent", "child", "pose"}), ""
        )
        joint_type = sdf_joint_type or child_tag_type
        joint_type = joint_type.lower()
        node.metadata["joint_type"] = joint_type

        parent_link = elem.findtext("parent", default="").strip()
        child_link = elem.findtext("child", default="").strip()
        node.metadata["parent"] = parent_link
        node.metadata["child"] = child_link
        parent_exists = parent_link in link_transforms if parent_link else False
        child_exists = child_link in link_transforms if child_link else False

        godot_joint_type = {
            "revolute": "Generic6DOFJoint3D",
            "continuous": "Generic6DOFJoint3D",
            "prismatic": "SliderJoint3D",
            "ball": "Generic6DOFJoint3D",
            "universal": "Generic6DOFJoint3D",
            "fixed": "Generic6DOFJoint3D",
        }.get(joint_type, "Generic6DOFJoint3D")
        node.type = godot_joint_type

        # SDF joint pose is relative to a frame. Default is the child link if unspecified.
        parent_tf = link_transforms.get(parent_link)
        child_tf = link_transforms.get(child_link)
        model_tf = link_transforms.get("__model__")

        if pose_text:
            # Apply the joint pose in the parent frame (or relative_to override), mapping to Godot axes.
            # SDF spec says default frame for joint pose is child link frame.
            base_frame_name = pose_relative_to or child_link
            base_tf = link_transforms.get(base_frame_name) or parent_tf or model_tf or child_tf
            local_tf = transforms.sdf_pose_to_godot_transform(pose)
            if base_tf and base_tf.get("matrix") is not None and local_tf.get("matrix") is not None:
                base_mat = base_tf["matrix"]
                local_mat = local_tf["matrix"]
                joint_mat = transforms._mat4_mul(base_mat, local_mat)  # type: ignore
                node.transform = self._transform_from_matrix(joint_mat)
            else:
                node.transform = local_tf
        else:
            if child_tf:
                node.transform = {k: v for k, v in child_tf.items()}
            elif parent_tf:
                node.transform = {k: v for k, v in parent_tf.items()}

        if parent_link and parent_exists:
            node.properties["node_a"] = NodePathValue(f"../{parent_link}")
        if child_link and child_exists:
            node.properties["node_b"] = NodePathValue(f"../{child_link}")

        axis = elem.find("axis")
        axis_vec = None
        if axis is not None:
            xyz = axis.findtext("xyz", default="")
            if xyz:
                vals = [float(v) for v in xyz.split()]
                axis_vec = transforms.sdf_vector_to_godot(vals)
                node.metadata["axis"] = axis_vec

            # Initialize Generic6DOF defaults for X axis (primary rotation axis)
            if godot_joint_type == "Generic6DOFJoint3D" and joint_type in {"revolute", "continuous"}:
                node.properties["angular_limit_x/enabled"] = False

            limit = axis.find("limit")
            if limit is not None:
                limit_meta: Dict[str, object] = {}
                for child in list(limit):
                    tag = child.tag
                    text = (child.text or "").strip()
                    if not text:
                        continue
                    try:
                        limit_meta[tag] = float(text)
                    except ValueError:
                        limit_meta[tag] = text

                node.metadata["limit"] = limit_meta

                lower = limit_meta.get("lower")
                upper = limit_meta.get("upper")
                if lower is not None and upper is not None:
                    if godot_joint_type == "HingeJoint3D":
                        node.properties["angular_limit/lower"] = lower
                        node.properties["angular_limit/upper"] = upper
                        node.properties["angular_limit/enable"] = True
                    elif godot_joint_type == "Generic6DOFJoint3D" and joint_type in {"revolute", "continuous"}:
                        node.properties["angular_limit_x/lower_angle"] = lower
                        node.properties["angular_limit_x/upper_angle"] = upper
                        node.properties["angular_limit_x/enabled"] = True
                    elif godot_joint_type == "SliderJoint3D":
                        node.properties["linear_limit_lower"] = lower
                        node.properties["linear_limit_upper"] = upper
                        node.properties["linear_limit_enabled"] = True

                speed = limit_meta.get("speed")
                if speed is None:
                    speed = limit_meta.get("velocity")
                if isinstance(speed, str):
                    speed_val, is_rpm = self._parse_speed_with_units(speed)
                else:
                    speed_val, is_rpm = (speed, False)

                if speed_val is not None:
                    if godot_joint_type == "HingeJoint3D":
                        target_vel = self._rpm_to_rad_per_sec(speed_val) if is_rpm else speed_val
                        node.properties["motor/target_velocity"] = target_vel
                        node.properties["motor/enable"] = True
                    elif godot_joint_type == "Generic6DOFJoint3D" and joint_type in {"revolute", "continuous"}:
                        target_vel = self._rpm_to_rad_per_sec(speed_val) if is_rpm else speed_val
                        node.properties["angular_motor_x/target_velocity"] = target_vel
                        node.properties["angular_motor_x/enabled"] = True

        if axis_vec:
            if godot_joint_type == "HingeJoint3D":
                # Hinge rotates around Z
                transforms.align_transform_z_to_vector(node.transform, axis_vec)
            elif godot_joint_type == "SliderJoint3D":
                # Slider slides along X
                transforms.align_transform_x_to_vector(node.transform, axis_vec)
            else:
                # Default to X alignment for others (e.g. Generic6DOF often treats X as primary)
                transforms.align_transform_x_to_vector(node.transform, axis_vec)

        if godot_joint_type == "Generic6DOFJoint3D":
            # Lock linear motion by default for all Generic6DOF types (revolute, ball, etc)
            for axis in ["x", "y", "z"]:
                node.properties[f"linear_limit_{axis}/upper_distance"] = 0.0
                node.properties[f"linear_limit_{axis}/lower_distance"] = 0.0
                node.properties[f"linear_limit_{axis}/enabled"] = True

            if joint_type == "fixed":
                # Lock all angular axes
                for axis in ["x", "y", "z"]:
                    node.properties[f"angular_limit_{axis}/upper_angle"] = 0.0
                    node.properties[f"angular_limit_{axis}/lower_angle"] = 0.0
                    node.properties[f"angular_limit_{axis}/enabled"] = True
            elif joint_type in {"revolute", "continuous"}:
                # Lock Angular Y and Z (X is the primary axis)
                for axis in ["y", "z"]:
                    node.properties[f"angular_limit_{axis}/upper_angle"] = 0.0
                    node.properties[f"angular_limit_{axis}/lower_angle"] = 0.0
                    node.properties[f"angular_limit_{axis}/enabled"] = True
        return node

    def _transform_from_matrix(self, matrix):
        pos = (matrix[0][3], matrix[1][3], matrix[2][3])
        rot = transforms._matrix_to_euler_from_matrix4(matrix)  # type: ignore
        return {
            "position": pos,
            "rotation": rot,
            "scale": (1.0, 1.0, 1.0),
            "matrix": matrix,
            "transform3d": transforms.matrix_to_transform3d(matrix),
            "matrix_includes_scale": False,
        }

    def _build_plugin(self, elem: ET.Element, context: str = "") -> SceneNode:
        base_name = elem.get("name", "plugin")
        safe_ctx = context.replace("/", "_") if context else ""
        name = f"{safe_ctx}_{base_name}" if safe_ctx else base_name
        name = self._unique_name(name)
        node = SceneNode(name=name, type="Node3D")
        node.metadata["filename"] = elem.get("filename", "")
        node.metadata["original_name"] = base_name
        for child in elem:
            node.metadata[f"plugin_{child.tag}"] = (child.text or "").strip()
        return node

    def _build_include(self, elem: ET.Element, expand_visual_as_mesh: bool = False) -> SceneNode:
        raw_name = elem.findtext("name", default="").strip()
        pose = transforms.parse_pose(elem.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        uri = elem.findtext("uri", default="")

        resolved = self.uri_handler.resolve_include(uri) if uri else None

        # Derive a base name: explicit <name>, else include's model/world name, else filename stem, else "include".
        base_name = raw_name or ""
        if not base_name and resolved:
            inferred = self._infer_include_name_from_file(resolved)
            base_name = inferred or resolved.stem
        if not base_name:
            base_name = "include"

        node_name = self._unique_name(base_name)
        node = SceneNode(name=node_name, type="Node3D", transform=transform)
        node.metadata["include_uri"] = uri
        if resolved:
            node.metadata["include_resolved"] = str(resolved)
            scene_path = None
            # If we can build a sub-scene for this include, prefer instancing it.
            if self.include_scene_resolver and resolved.suffix.lower() in {".sdf", ".world", ".urdf", ".xacro"}:
                scene_path = self.include_scene_resolver(uri, resolved, base_name)
            if scene_path:
                node.instance_path = scene_path
            elif expand_visual_as_mesh:
                # If the resolved path is a mesh file, make this a MeshInstance3D directly.
                if resolved.suffix.lower() in {".glb", ".gltf", ".dae", ".obj", ".fbx"}:
                    mesh_path = self.mesh_converter.process_mesh(str(resolved), self.uri_handler)
                    node.type = "MeshInstance3D"
                    node.mesh = {"type": "external", "path": mesh_path} if mesh_path else None
        return node

    def _build_environment(self, elem: ET.Element) -> Optional[SceneNode]:
        env = SceneNode(name="Environment", type="WorldEnvironment")
        ambient = self._parse_color(elem.findtext("ambient", default=""))
        background = self._parse_color(elem.findtext("background", default=""))
        env_payload = self._default_environment_payload()

        if ambient:
            env_payload["ambient_light_color"] = ambient
        if background:
            env_payload["background_color"] = background
            env_payload["background_mode"] = 1  # COLOR

        tags = {}
        for child in list(elem):
            tag_name = child.tag
            tag_text = (child.text or "").strip()
            entry = {}
            if tag_text:
                entry["text"] = tag_text
            if child.attrib:
                entry["attributes"] = dict(child.attrib)
            if entry:
                tags[tag_name] = entry
        if tags:
            env.metadata["sdf_scene_tags"] = tags

        env.properties["environment"] = env_payload
        return env

    @staticmethod
    def _default_environment_payload() -> Dict[str, object]:
        """
        Minimal environment overrides: only reflected light source and background energy.
        """
        return {
            "type": "Environment",
            "background_energy_multiplier": 2.5,
            "reflected_light_source": 2,  # SKY
        }

    def _build_default_sun(self) -> Optional[SceneNode]:
        transform = {
            "position": (0.0, 0.0, 0.0),
            "rotation": (math.radians(-60.0), math.radians(150.0), 0.0),
            "scale": (1.0, 1.0, 1.0),
            "matrix": None,
            "transform3d": None,
        }
        sun = SceneNode(name="Sun", type="DirectionalLight3D", transform=transform)
        sun.properties["light_energy"] = 1.0
        sun.properties["shadow_enabled"] = True
        return sun

    def _build_default_camera_rig(self) -> Optional[SceneNode]:
        script_path = self._ensure_camera_script()
        camera_root = SceneNode(name="Character3D", type="CharacterBody3D", transform=transforms.identity_transform())
        if script_path:
            camera_root.properties["script"] = script_path

        camera = SceneNode(name="Camera3D", type="Camera3D", transform=transforms.identity_transform())
        camera.properties["current"] = True
        camera_root.children.append(camera)
        return camera_root

    def _ensure_camera_script(self) -> Optional[str]:
        """
        Copies the default camera script into the output project and returns its relative path.
        """
        source = Path(__file__).parent.parent / "gd_scripts" / "camera.gd"
        if not source.exists():
            return None

        dest = self.mesh_converter.output_dir / source.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if not dest.exists():
                shutil.copy2(source, dest)
        except OSError:
            return None

        try:
            return dest.relative_to(self.mesh_converter.output_dir).as_posix()
        except ValueError:
            return dest.as_posix()

    def _find_first_mesh_path(self, node: SceneNode) -> Optional[str]:
        """
        Recursively finds the first external mesh path in the node's children.
        """
        if node.mesh and node.mesh.get("type") == "external" and node.mesh.get("path"):
            return node.mesh["path"]
        for child in node.children:
            found = self._find_first_mesh_path(child)
            if found:
                return found
        return None

    def _has_visual_mesh(self, node: SceneNode) -> bool:
        """
        Returns True if this node or any child already has a mesh assigned.
        """
        if node.mesh is not None:
            return True
        return any(self._has_visual_mesh(child) for child in node.children)

    def _allow_duplicate_mesh(self, visual_name: str, path: str) -> bool:
        """
        Allows certain visuals (e.g., wheels) to share the same mesh file.
        """
        lowered = visual_name.lower()
        return "wheel" in lowered or "tire" in lowered

    def _infer_include_name_from_file(self, path: Path) -> Optional[str]:
        """
        Reads an SDF/URDF/world file to pick a model/world name for includes lacking <name>.
        """
        try:
            tree = ET.parse(path)
            root = tree.getroot()
            world = root.find("world") or root
            name = world.get("name") or world.findtext("name", default="")
            if not name and world.tag == "model":
                name = world.get("name") or world.findtext("name", default="")
            return name.strip() if name else None
        except Exception:
            return None

    def _unique_name(self, name: str) -> str:
        """
        Generates a unique name by suffixing with an incrementing counter if needed.
        """
        count = self._name_counts.get(name, 0)
        if count == 0:
            self._name_counts[name] = 1
            return name
        self._name_counts[name] = count + 1
        return f"{name}_{count}"

    # Parsing helpers ----------------------------------------------------------
    def _parse_geometry(self, geom: ET.Element) -> Optional[Dict[str, object]]:
        if geom.find("box") is not None:
            size_sdf = self._parse_vector(geom.findtext("box/size", default="1 1 1"))
            size = transforms.sdf_scale_to_godot(size_sdf)
            return {"type": "box", "size": size}
        if geom.find("sphere") is not None:
            radius = float(geom.findtext("sphere/radius", default="0.5") or 0.5)
            return {"type": "sphere", "radius": radius}
        if geom.find("cylinder") is not None:
            radius = float(geom.findtext("cylinder/radius", default="0.5") or 0.5)
            length = float(geom.findtext("cylinder/length", default="1.0") or 1.0)
            height = abs(transforms.sdf_scale_to_godot((0.0, 0.0, length))[1])
            return {"type": "cylinder", "radius": radius, "height": height}
        if geom.find("plane") is not None:
            size = self._parse_vector2(geom.findtext("plane/size", default="1 1"))
            return {"type": "plane", "size": size}
        mesh = geom.find("mesh")
        if mesh is not None:
            uri = mesh.findtext("uri", default="")
            mesh_path = self.mesh_converter.process_mesh(uri, self.uri_handler) if uri else None
            scale = None
            if mesh.find("scale") is not None:
                raw_scale = self._parse_vector(mesh.findtext("scale", default=""))
                scale = transforms.sdf_scale_to_godot(raw_scale)
            if mesh_path:
                submesh = mesh.findtext("submesh/name", default="").strip() or None
                return {"type": "external", "path": mesh_path, "scale": scale, "submesh": submesh}
        return None

    def _parse_collision_geometry(self, geom: ET.Element) -> Optional[Dict[str, object]]:
        info = self._parse_geometry(geom)
        if not info:
            return None
        # Collision uses extents/height differently for Godot
        if info["type"] == "box":
            size = info["size"]
            return {"type": "BoxShape3D", "extents": (abs(size[0]) / 2.0, abs(size[1]) / 2.0, abs(size[2]) / 2.0)}
        if info["type"] == "sphere":
            return {"type": "SphereShape3D", "radius": info["radius"]}
        if info["type"] == "cylinder":
            return {"type": "CylinderShape3D", "radius": info["radius"], "height": info["height"]}
        if info["type"] == "plane":
            size = info.get("size", (10.0, 10.0))
            # Use a thin box for stability; WorldBoundaryShape3D + rotation can generate NaNs.
            return {"type": "BoxShape3D", "extents": (size[0] / 2.0, 0.05, size[1] / 2.0)}
        if info["type"] == "external":
            return {"type": "ConcavePolygonShape3D", "path": info["path"], "scale": info.get("scale")}
        return None

    def _parse_color(self, text: str) -> Optional[tuple]:
        if not text:
            return None
        parts = [float(x) for x in text.split()]
        while len(parts) < 4:
            parts.append(1.0)
        return tuple(parts[:4])

    def _collect_link_surface_properties(self, link_elem: ET.Element) -> Dict[str, object]:
        """
        Extracts PhysicsMaterial-relevant properties from the link's collisions.
        Uses the first found values for friction/bounce.
        """
        props: Dict[str, object] = {}
        for collision in link_elem.findall("collision"):
            surface = collision.find("surface")
            if surface is None:
                continue

            if "friction" not in props:
                        friction = surface.find("friction")
                        if friction is not None:
                            ode = friction.find("ode")
                            if ode is not None:
                                mu = ode.findtext("mu", default="")
                                try:
                                    fric = float(mu)
                                    # Godot Physics treats friction > ~1 as unrealistic; clamp to keep stability.
                                    props["friction"] = max(0.0, min(0.9, fric))
                                except ValueError:
                                    pass

            if "bounce" not in props:
                bounce = surface.find("bounce")
                if bounce is not None:
                    restitution = bounce.findtext("restitution_coefficient", default="")
                    try:
                        props["bounce"] = float(restitution)
                    except ValueError:
                        pass

            if props.get("friction") is not None and props.get("bounce") is not None:
                break
        return props

    def _link_physmat_path(self, name: str) -> str:
        safe = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in name)
        return f"materials/{safe}_physmat.tres"

    def _parse_speed_with_units(self, text: str) -> tuple:
        """
        Parses speed text and detects rpm suffix.
        Returns (value, is_rpm_flag).
        """
        lower = text.lower().strip()
        is_rpm = False
        for suffix in ("rpm", " revolutions per minute"):
            if lower.endswith(suffix):
                is_rpm = True
                lower = lower[: -len(suffix)].strip()
                break
        try:
            val = float(lower)
        except ValueError:
            return (None, False)
        return (val, is_rpm)

    @staticmethod
    def _rpm_to_rad_per_sec(val: float) -> float:
        return val * 2.0 * math.pi / 60.0

    def _parse_material(self, material_elem: ET.Element) -> Optional[Dict[str, object]]:
        """
        Maps SDF material parameters onto a Godot StandardMaterial3D payload for overrides.
        """
        payload: Dict[str, object] = {"type": "StandardMaterial3D"}

        lighting = material_elem.findtext("lighting", default="")
        if lighting and not self._is_true(lighting):
            payload["shading_mode"] = 2  # Unshaded

        double_sided = material_elem.findtext("double_sided", default="")
        if double_sided and self._is_true(double_sided):
            payload["cull_mode"] = 2  # Disabled culling

        diffuse = self._parse_color(material_elem.findtext("diffuse", default=""))
        if diffuse:
            payload["albedo_color"] = diffuse
            if diffuse[3] < 0.999:
                payload["transparency"] = 1  # Alpha blend

        ambient = self._parse_color(material_elem.findtext("ambient", default=""))
        if ambient:
            payload["ao_light_affect"] = max(ambient[0], ambient[1], ambient[2])


        emissive = self._parse_color(material_elem.findtext("emissive", default=""))
        if emissive and any(c > 0.0 for c in emissive[:3]):
            payload["emission_enabled"] = True
            payload["emission"] = emissive

        metalness_val = material_elem.findtext("metalness", default="")
        if metalness_val:
            try:
                payload["metallic"] = max(0.0, min(1.0, float(metalness_val)))
            except ValueError:
                pass

        roughness_val = material_elem.findtext("roughness", default="")
        if roughness_val:
            try:
                payload["roughness"] = max(0.0, min(1.0, float(roughness_val)))
            except ValueError:
                pass

        shininess_text = material_elem.findtext("shininess", default="")
        if shininess_text:
            try:
                shininess = float(shininess_text)
                shininess_clamped = max(0.0, min(1.0, shininess))
                payload["roughness"] = 1.0 - shininess_clamped
            except ValueError:
                pass

        # PBR textures (metal/roughness workflow)
        pbr = material_elem.find("pbr")
        if pbr is not None:
            metal = pbr.find("metal") or pbr.find("metallic")
            if metal is not None:
                albedo_map = self._resolve_material_texture(metal.findtext("albedo_map", default=""))
                if albedo_map:
                    payload["albedo_texture"] = albedo_map
                normal_map = self._resolve_material_texture(metal.findtext("normal_map", default=""))
                if normal_map:
                    payload["normal_enabled"] = True
                    payload["normal_texture"] = normal_map
                metalness_map = self._resolve_material_texture(metal.findtext("metalness_map", default=""))
                if metalness_map:
                    payload["metallic"] = 1.0
                    payload["metallic_texture"] = metalness_map
                roughness_map = self._resolve_material_texture(metal.findtext("roughness_map", default=""))
                if roughness_map:
                    payload["roughness_texture"] = roughness_map
                emissive_map = self._resolve_material_texture(metal.findtext("emissive_map", default=""))
                if emissive_map:
                    payload["emission_enabled"] = True
                    # Don't set emission color - let the texture control it
                    payload["emission_texture"] = emissive_map
                light_map_elem = metal.find("light_map")
                if light_map_elem is not None and light_map_elem.text:
                    light_map = self._resolve_material_texture(light_map_elem.text.strip())
                    if light_map:
                        payload["ao_texture"] = light_map
                        uv_set = light_map_elem.attrib.get("uv_set", "0")
                        payload["ao_on_uv2"] = uv_set == "1"
                        payload.setdefault("ao_light_affect", 1.0)

            spec = pbr.find("specular")
            if spec is not None:
                albedo_map = self._resolve_material_texture(spec.findtext("albedo_map", default=""))
                if albedo_map:
                    payload["albedo_texture"] = albedo_map
                normal_map = self._resolve_material_texture(spec.findtext("normal_map", default=""))
                if normal_map:
                    payload["normal_enabled"] = True
                    payload["normal_texture"] = normal_map
                specular_map = self._resolve_material_texture(spec.findtext("specular_map", default=""))
                if specular_map:
                    # Godot lacks a direct specular map slot; approximate via metallic/specular mix.
                    payload["specular"] = payload.get("specular", 1.0)

        # Drop the payload if nothing useful is set beyond the type.
        if len(payload) == 1:
            return None
        return payload


    def _extract_base_mesh_path(self, scene_path: Path) -> Optional[str]:
        """
        Reads an existing mesh wrapper scene to find the ext_resource path for the mesh.
        """
        if not scene_path.exists():
            return None
        try:
            text = scene_path.read_text(encoding="utf-8")
        except OSError:
            return None
        match = re.search(r'ext_resource type="PackedScene" path="res://([^"]+)"', text)
        if match:
            return match.group(1)
        return None

    def _guess_base_mesh_path(self, scene_path: Path) -> Optional[str]:
        """
        Falls back to guessing the mesh path based on the wrapper scene name.
        """
        stem = scene_path.stem
        mesh_dir = self.mesh_converter.mesh_dir
        for ext in [".gltf", ".glb", ".dae", ".obj"]:
            candidate = mesh_dir / f"{stem}{ext}"
            if candidate.exists():
                try:
                    return candidate.relative_to(self.mesh_converter.output_dir).as_posix()
                except ValueError:
                    return candidate.as_posix()
        return None

    def _parse_pbr_from_texture(self, texture_elem: ET.Element) -> Optional[Dict[str, object]]:
        payload: Dict[str, object] = {"type": "StandardMaterial3D"}
        pbr_elem = texture_elem.find("pbr")
        if pbr_elem is None:
            return None
        
        metal_elem = pbr_elem.find("metal")
        if metal_elem is None:
            return None
        
        albedo_map = self._resolve_material_texture(metal_elem.findtext("albedo_map", default=""))
        if albedo_map:
            payload["albedo_texture"] = albedo_map

        metalness_map = self._resolve_material_texture(metal_elem.findtext("metalness_map", default=""))
        if metalness_map:
            payload["metallic"] = 1.0
            payload["metallic_texture"] = metalness_map
        
        roughness_map = self._resolve_material_texture(metal_elem.findtext("roughness_map", default=""))
        if roughness_map:
            payload["roughness_texture"] = roughness_map
        
        normal_map = self._resolve_material_texture(metal_elem.findtext("normal_map", default=""))
        if normal_map:
            payload["normal_enabled"] = True
            payload["normal_texture"] = normal_map
        
        return payload

    def _resolve_material_texture(self, uri: str) -> Optional[str]:
        """
        Resolves a texture URI, copies it into materials/textures, and returns the
        project-relative path for Godot resources.
        """
        if not uri:
            return None

        resolved = self.uri_handler.resolve(uri)
        if not resolved:
            return None

        dest_dir = self.mesh_converter.textures_dir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / resolved.name
        if not dest.exists():
            try:
                shutil.copy(resolved, dest)
            except OSError:
                return None

        try:
            return dest.relative_to(self.mesh_converter.output_dir).as_posix()
        except ValueError:
            return dest.as_posix()

    def _parse_vector(self, text: str) -> tuple:
        parts = [float(x) for x in text.split()]
        while len(parts) < 3:
            parts.append(0.0)
        return tuple(parts[:3])

    def _parse_vector2(self, text: str) -> tuple:
        parts = [float(x) for x in text.split()]
        while len(parts) < 2:
            parts.append(0.0)
        return tuple(parts[:2])

    def _parse_physics(self, elem: ET.Element) -> Dict[str, object]:
        return {
            "max_step_size": float(elem.findtext("max_step_size", default="0") or 0.0),
            "real_time_factor": float(elem.findtext("real_time_factor", default="0") or 0.0),
            "real_time_update_rate": float(elem.findtext("real_time_update_rate", default="0") or 0.0),
            "type": elem.get("type", ""),
        }

    def _group_visuals_by_mesh(self, visuals: List[ET.Element]) -> Dict[Optional[str], List[ET.Element]]:
        """
        Groups visual elements by their external mesh path.
        Returns a dict where key is mesh path (or None for non-external) and value is list of visual elements.
        """
        groups: Dict[Optional[str], List[ET.Element]] = {}
        for visual in visuals:
            geometry = visual.find("geometry")
            mesh_path = None
            if geometry is not None:
                mesh_info = self._parse_geometry(geometry)
                if mesh_info and mesh_info.get("type") == "external":
                    mesh_path = mesh_info.get("path")
            
            if mesh_path not in groups:
                groups[mesh_path] = []
            groups[mesh_path].append(visual)
        
        return groups

    def _build_consolidated_visual(self, visual_elems: List[ET.Element], mesh_path: str, seen_meshes: set) -> Optional[SceneNode]:
        """
        Creates a single visual node for multiple visuals that share the same external mesh.
        Collects all material overrides for all submeshes.
        """
        if not visual_elems:
            return None
        
        # Use the first visual's name and pose as the base for the consolidated node
        first_visual = visual_elems[0]
        name = first_visual.get("name", "visual")
        pose = transforms.parse_pose(first_visual.findtext("pose", default=""))
        transform = transforms.sdf_pose_to_godot_transform(pose)
        
        # Create a single MeshInstance3D node that instances the external mesh
        node = SceneNode(name=name, type="MeshInstance3D", transform=transform)
        node.mesh = {"type": "external", "path": mesh_path}
        
        # Collect all material overrides and scale from all visuals
        mesh_scale = None
        for visual_elem in visual_elems:
            # Store scale if present
            geometry = visual_elem.find("geometry")
            if geometry is not None:
                mesh_elem = geometry.find("mesh")
                if mesh_elem is not None:
                    scale_elem = mesh_elem.find("scale")
                    if scale_elem is not None and scale_elem.text:
                        raw_scale = self._parse_vector(scale_elem.text)
                        godot_scale = transforms.sdf_scale_to_godot(raw_scale)
                        self._mesh_scales[mesh_path] = godot_scale
                        if mesh_scale is None:
                            mesh_scale = godot_scale
            
            material = visual_elem.find("material")
            if material is not None:
                material_payload = self._parse_material(material)
                if material_payload:
                    # Get the submesh name from this visual's geometry
                    submesh = None
                    if geometry is not None:
                        mesh_elem = geometry.find("mesh")
                        if mesh_elem is not None:
                            submesh = mesh_elem.findtext("submesh/name", default="").strip() or None
                    
                    # Register this material override for the mesh scene
                    overrides = self._mesh_material_overrides.setdefault(mesh_path, {})
                    overrides[submesh] = material_payload
        
        # Apply the scale to the consolidated visual node's transform
        if mesh_scale:
            transforms.apply_scale_to_transform(node.transform, mesh_scale)
        
        # Track that we've seen this mesh
        seen_meshes.add((mesh_path, None))
        
        return node

    def _finalize_mesh_scenes(self) -> None:
        """
        Iterates over all collected mesh material overrides and rewrites the
        corresponding mesh scenes.
        """
        from .scene_writer import SceneWriter

        for mesh_scene_path, overrides in self._mesh_material_overrides.items():
            # Skip if already finalized
            if mesh_scene_path in self._finalized_scenes:
                continue
            
            self._finalized_scenes.add(mesh_scene_path)
            scene_path = self.mesh_converter.output_dir / mesh_scene_path
            base_mesh_path = self._extract_base_mesh_path(scene_path) or self._guess_base_mesh_path(scene_path)
            if not base_mesh_path:
                continue

            writer = SceneWriter(self.mesh_converter.output_dir)
            mesh_scale = self._mesh_scales.get(mesh_scene_path)
            root_node = SceneWriter.build_mesh_wrapper_tree(
                scene_name=scene_path.stem,
                base_mesh_path=base_mesh_path,
                overrides=overrides,
                mesh_scale=mesh_scale,
                include_gltf_placeholders=True,
            )

            # Determine GLTF structure to apply rotation to the first child
            structure = writer._get_gltf_structure(base_mesh_path)
            root_nodes = structure.get("root_nodes", []) if structure else []

            if root_nodes:
                # Replicate behavior of rotate_scene.gd: rotate the first child by -90 deg on X
                target_node = root_nodes[0]
                
                # -90 degrees on X axis
                rot_matrix = transforms._rotation_matrix_x(-math.pi / 2.0)
                
                # Build transform dictionary manually as we want pure rotation
                transform = {
                    "position": (0.0, 0.0, 0.0),
                    "rotation": (-math.pi / 2.0, 0.0, 0.0), 
                    "scale": (1.0, 1.0, 1.0),
                    "matrix": (
                        tuple(rot_matrix[0] + (0.0,)),
                        tuple(rot_matrix[1] + (0.0,)),
                        tuple(rot_matrix[2] + (0.0,)),
                        (0.0, 0.0, 0.0, 1.0)
                    )
                }
                # Add transform3d string for .tscn
                transform["transform3d"] = transforms.matrix_to_transform3d(transform["matrix"])
                transform["matrix_includes_scale"] = False
                
                child_node = SceneNode(
                    name=target_node,
                    transform=transform,
                    type=None
                )
                root_node.children.append(child_node)

            writer.write(root_node, scene_path)
