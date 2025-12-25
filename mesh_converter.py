import shutil
import subprocess
from pathlib import Path
from typing import Optional, Set, Tuple
import struct
import math
from . import transforms
from .scene_builder import SceneNode
try:
    import pyassimp
    import pyassimp.postprocess
    import pyassimp.errors
    HAS_PYASSIMP = True
except ImportError:
    HAS_PYASSIMP = False


class MeshConverter:
    """
    Converts and copies mesh assets into a Godot-friendly layout.
    Converts raw meshes to glTF2 (.gltf) and wraps each in a tiny inherited
    scene so downstream scenes can instance/override without touching the glTF.
    """

    def __init__(self, output_dir: Path, godot_cmd: str = ""):
        self.output_dir = Path(output_dir)
        self.mesh_dir = self.output_dir / "meshes"
        self.scenes_dir = self.output_dir / "scenes"
        self.material_dir = self.output_dir / "materials"
        self.textures_dir = self.material_dir / "textures"
        self.media_dir = self.output_dir / "media"
        self.godot_cmd = godot_cmd
        self.cache_dir = self.output_dir / "cache"
        # We use pyassimp for mesh conversion, with assimp CLI as fallback
        self.assimp_cmd = shutil.which("assimp")
        self.mesh_dir.mkdir(parents=True, exist_ok=True)
        self.scenes_dir.mkdir(parents=True, exist_ok=True)
        self.material_dir.mkdir(parents=True, exist_ok=True)
        self.textures_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._processed: Set[str] = set()
        self._mesh_scene_cache: dict[str, str] = {}
        self._scene_name_counts: dict[str, int] = {}

    def process_mesh(self, uri: str, uri_handler) -> Optional[str]:
        """
        Ensures a mesh exists inside output_dir/meshes, wraps it in a tiny
        inherited scene, and returns that scene path (relative to project root).
        Every mesh is converted to glTF via assimp/pyassimp when available.
        """
        src = uri_handler.resolve(uri)
        if not src or not src.exists():
            print(f"[Mesh] Missing mesh: {uri}")
            return None

        # Prefer in-process pyassimp, then assimp CLI, then fallbacks.
        if HAS_PYASSIMP:
            converted = self._convert_with_assimp(src)
            if converted:
                return converted
        elif self.assimp_cmd:
            converted = self._convert_with_assimp_cli(src)
            if converted:
                return converted

        if src.suffix.lower() == ".stl":
            converted = self._stl_to_obj_fallback(src)
            if converted:
                return converted

        # If we couldn't convert for any reason, fall back to copying.
        return self._copy_native(src)

    # Internals -----------------------------------------------------------------
    def _copy_native(self, src: Path) -> str:
        dest = self.mesh_dir / src.name
        if dest.resolve() == src.resolve():
            return self._ensure_scene_for_mesh(dest)
        if str(dest) not in self._processed:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
            self._processed.add(str(dest))
            self._copy_related_assets(src)
            # Fix texture paths in DAE files
            if src.suffix.lower() == ".dae":
                self._fix_dae_texture_paths(dest)
        return self._ensure_scene_for_mesh(dest)

    def _convert_with_assimp(self, src: Path) -> Optional[str]:
        """
        Uses pyassimp to convert meshes to glTF (.gltf) (including existing glTF/GLB).
        """
        dest = self.mesh_dir / f"{src.stem}.gltf"
        if str(dest) in self._processed and dest.exists():
            return self._ensure_scene_for_mesh(dest)

        # If destination exists but not processed in this run, we might want to overwrite or skip.
        # But if it exists from previous run, we might skip.
        # Let's assume if it exists, it's good.
        if dest.exists():
            self._processed.add(str(dest))
            return self._ensure_scene_for_mesh(dest)

        try:
            # Load the scene
            # We use aiProcess_Triangulate to ensure we have triangles
            flags = pyassimp.postprocess.aiProcess_Triangulate
            
            with pyassimp.load(src.as_posix(), processing=flags) as scene:
                # 'gltf2' is the format id for glTF 2.0 (JSON + external buffers)
                pyassimp.export(scene, dest.as_posix(), 'gltf2')
            
            self._processed.add(str(dest))
            self._copy_related_assets(src)
            return self._ensure_scene_for_mesh(dest)

        except (pyassimp.errors.AssimpError, Exception) as e:
            print(f"[Mesh] pyassimp conversion failed for {src}: {e}")
            return None

    def _convert_with_assimp_cli(self, src: Path) -> Optional[str]:
        """
        Converts meshes to glTF using the assimp CLI as a fallback when pyassimp is unavailable.
        """
        if not self.assimp_cmd:
            return None

        dest = self.mesh_dir / f"{src.stem}.gltf"
        if str(dest) in self._processed and dest.exists():
            return self._ensure_scene_for_mesh(dest)
        if dest.exists():
            self._processed.add(str(dest))
            return self._ensure_scene_for_mesh(dest)

        dest.parent.mkdir(parents=True, exist_ok=True)

        formats = ["gltf2", "glb2"]
        for fmt in formats:
            cmd = [
                self.assimp_cmd,
                "export",
                src.as_posix(),
                dest.as_posix(),
                "-f",
                fmt,
            ]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode == 0 and dest.exists():
                self._processed.add(str(dest))
                self._copy_related_assets(src)
                return self._ensure_scene_for_mesh(dest)
            # If the first format fails, try the next one.

        print(f"[Mesh] assimp CLI conversion failed for {src}")
        return None

    def _stl_to_obj_fallback(self, src: Path) -> Optional[str]:
        """
        Minimal STL -> OBJ converter (binary or ASCII) as last resort if Assimp fails.
        """
        try:
            vertices, normals = self._load_stl(src)
            if not vertices:
                return self._copy_native(src)

            dest = self.mesh_dir / f"{src.stem}.obj"
            with dest.open("w", encoding="utf-8") as f:
                f.write(f"# Fallback STL->OBJ from {src.name}\\n")
                for vx, vy, vz in vertices:
                    f.write(f"v {vx} {vy} {vz}\\n")
                for nx, ny, nz in normals:
                    f.write(f"vn {nx} {ny} {nz}\\n")
                face_count = len(vertices) // 3
                for face_index in range(face_count):
                    v1 = face_index * 3 + 1
                    v2 = v1 + 1
                    v3 = v1 + 2
                    if normals and len(normals) == face_count:
                        n = face_index + 1
                        f.write(f"f {v1}//{n} {v2}//{n} {v3}//{n}\\n")
                    else:
                        f.write(f"f {v1} {v2} {v3}\\n")

            self._processed.add(str(dest))
            return self._ensure_scene_for_mesh(dest)
        except Exception as exc:
            print(f"[Mesh] STL fallback failed for {src}: {exc}")
            return self._copy_native(src)

    def _load_stl(self, mesh_path: Path) -> Tuple[list, list]:
        """
        Loads STL (binary or ASCII). Returns vertices list and normals list.
        """
        try:
            file_size = mesh_path.stat().st_size
            with open(mesh_path, "rb") as f:
                header = f.read(80)
                tri_count_bytes = f.read(4)
                if len(tri_count_bytes) != 4:
                    return [], []
                tri_count = struct.unpack("<I", tri_count_bytes)[0]
                expected_binary_size = 84 + tri_count * 50
                if expected_binary_size == file_size:
                    return self._load_binary_stl(f, tri_count)
        except Exception:
            pass
        return self._load_ascii_stl(mesh_path)

    def _load_binary_stl(self, file_obj, tri_count: int):
        vertices = []
        normals = []
        for _ in range(tri_count):
            data = file_obj.read(50)
            if len(data) != 50:
                break
            unpacked = struct.unpack("<12fH", data)
            normal = unpacked[0:3]
            v1 = unpacked[3:6]
            v2 = unpacked[6:9]
            v3 = unpacked[9:12]
            normals.append(normal)
            vertices.extend([v1, v2, v3])
        return vertices, normals

    def _load_ascii_stl(self, mesh_path: Path):
        vertices = []
        normals = []
        current_normal = None
        current_vertices = []
        with open(mesh_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                stripped = line.strip().lower()
                if stripped.startswith("facet normal"):
                    parts = stripped.split()
                    if len(parts) >= 5:
                        try:
                            current_normal = (float(parts[2]), float(parts[3]), float(parts[4]))
                        except ValueError:
                            current_normal = (0.0, 0.0, 0.0)
                elif stripped.startswith("vertex"):
                    parts = stripped.split()
                    if len(parts) >= 4:
                        try:
                            vertex = (float(parts[1]), float(parts[2]), float(parts[3]))
                            current_vertices.append(vertex)
                        except ValueError:
                            continue
                elif stripped.startswith("endfacet"):
                    if len(current_vertices) == 3:
                        vertices.extend(current_vertices)
                        normals.append(current_normal or (0.0, 0.0, 0.0))
                    current_vertices = []
                    current_normal = None
        return vertices, normals

    def _copy_related_assets(self, src: Path) -> None:
        """
        Copies sibling material/texture/media assets next to the mesh and into the
        Godot materials directory so relative references keep working.
        """
        texture_exts = {".png", ".jpg", ".jpeg", ".tga", ".bmp"}
        material_exts = {".mtl"}
        banned_exts = {".material", ".mat"}
        banned_dirs = {"scripts"}

        # Fuel and many SDF models place materials/textures next to the meshes folder,
        # not inside it. Look in the mesh folder and one level up to catch both layouts.
        search_bases = [src.parent]
        if src.parent.parent != src.parent:
            search_bases.append(src.parent.parent)

        for base in search_bases:
            # Copy loose sidecar files (e.g., movai-logo.png) that live next to the mesh.
            for sibling in base.iterdir():
                if not sibling.is_file() or sibling == src:
                    continue
                if sibling.suffix.lower() in banned_exts:
                    continue
                if sibling.suffix.lower() in texture_exts or sibling.suffix.lower() in material_exts:
                    rel = sibling.name
                    mesh_side = self.mesh_dir / rel
                    dest = self.textures_dir / sibling.name if sibling.suffix.lower() in texture_exts else self.material_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        shutil.copy(sibling, dest)
                    mesh_side.parent.mkdir(parents=True, exist_ok=True)
                    if not mesh_side.exists():
                        shutil.copy(sibling, mesh_side)

            for folder in ["materials", "Materials", "textures", "Textures"]:
                candidate_dir = base / folder
                if not candidate_dir.exists():
                    continue
                if candidate_dir.name in banned_dirs:
                    continue

                for file in candidate_dir.rglob("*"):
                    if file.is_dir():
                        continue
                    if file.suffix.lower() in banned_exts:
                        continue

                    rel = file.relative_to(candidate_dir)
                    if folder.lower() in ["textures"]:
                        mesh_side = self.mesh_dir / "textures" / file.name
                    else:
                        mesh_side = self.mesh_dir / rel

                    if file.suffix.lower() in texture_exts:
                        dest = self.textures_dir / file.name
                    elif file.suffix.lower() in material_exts:
                        dest = self.material_dir / rel
                    else:
                        dest = self.media_dir / rel

                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        shutil.copy(file, dest)

                    mesh_side.parent.mkdir(parents=True, exist_ok=True)
                    if not mesh_side.exists():
                        shutil.copy(file, mesh_side)

    def _fix_dae_texture_paths(self, dae_path: Path) -> None:
        """
        Updates texture init_from paths in DAE files to point to local textures.
        Changes ../materials/textures/ to nothing, so just filename.
        """
        try:
            with dae_path.open("r", encoding="utf-8") as f:
                content = f.read()

            # Replace the paths
            content = content.replace("../materials/textures/", "textures/")

            with dae_path.open("w", encoding="utf-8") as f:
                f.write(content)

            print(f"[Mesh] Updated texture paths in {dae_path}")

            # Debug: check materials with assimp
            self._debug_dae_materials(dae_path)
        except Exception as e:
            print(f"[Mesh] Failed to update DAE paths for {dae_path}: {e}")

    def _debug_dae_materials(self, dae_path: Path) -> None:
        """
        Debug DAE materials using assimp.
        """
        try:
            with pyassimp.load(str(dae_path), pyassimp.postprocess.aiProcess_Triangulate) as scene:
                print(f"[Mesh] Debugging DAE {dae_path}: {len(scene.materials)} materials")
                for i, mat in enumerate(scene.materials):
                    print(f"  Material {i}:")
                    if hasattr(mat, 'properties') and mat.properties:
                        print(f"    Properties: {mat.properties}")
                    else:
                        print(f"    No properties")
        except Exception as e:
            print(f"[Mesh] Failed to debug DAE {dae_path}: {e}")

    # Scene wrapping (tiny inherited scenes) ---------------------------------
    def _ensure_scene_for_mesh(self, mesh_file: Path) -> str:
        """
        Wraps a mesh asset in a tiny inherited scene so downstream scenes can
        instance it and tweak overrides without touching the glTF directly.
        """
        key = str(mesh_file.resolve())
        if key in self._mesh_scene_cache:
            return self._mesh_scene_cache[key]

        base_name = mesh_file.stem
        scene_name = base_name
        scene_path = self.scenes_dir / f"{scene_name}.tscn"
        scene_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            mesh_rel = mesh_file.relative_to(self.output_dir).as_posix()
        except ValueError:
            mesh_rel = mesh_file.as_posix()

        from .scene_writer import SceneWriter

        writer = SceneWriter(self.output_dir)
        root = SceneWriter.build_mesh_wrapper_tree(
            scene_name=scene_name,
            base_mesh_path=mesh_rel,
            include_gltf_placeholders=True,
        )

        # Determine GLTF structure to apply rotation to the first child
        structure = writer._get_gltf_structure(mesh_rel)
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
            root.children.append(child_node)

        writer.write(root, scene_path)
        rel = scene_path.relative_to(self.output_dir).as_posix()
        self._mesh_scene_cache[key] = rel
        return rel

    def _ensure_project_scaffold(self) -> None:
        """
        Writes a minimal project.godot so Godot importers are available when baking meshes.
        """
        project_path = self.output_dir / "project.godot"
        if project_path.exists():
            return

        contents = [
            "; Minimal scaffold for mesh baking",
            "config_version=5",
            "",
            "[application]",
            f'config/name="{self.output_dir.name}"',
            "",
        ]
        project_path.write_text("\n".join(contents), encoding="utf-8")

    def _prune_unsupported_material_files(self) -> None:
        """
        Removes *.material/*.mat files that confuse Godot's importer.
        """
        banned_exts = {".material", ".mat"}
        for file in self.output_dir.rglob("*"):
            if file.suffix.lower() in banned_exts and file.is_file():
                try:
                    file.unlink()
                except OSError:
                    pass
            if file.is_dir() and file.name.lower() == "scripts":
                try:
                    shutil.rmtree(file)
                except OSError:
                    pass

    def _unique_scene_name(self, base_name: str) -> str:
        """
        Generates a unique scene filename stem for wrapped meshes.
        """
        count = self._scene_name_counts.get(base_name, 0)
        while True:
            candidate = base_name if count == 0 else f"{base_name}_{count}"
            if not (self.scenes_dir / f"{candidate}.tscn").exists():
                break
            count += 1
        self._scene_name_counts[base_name] = count + 1
        return candidate
