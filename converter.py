from pathlib import Path
from typing import Dict, Optional

from .mesh_converter import MeshConverter
from .project_builder import ProjectBuilder
from .scene_builder import SceneBuilder
from .scene_writer import SceneWriter
from .sdf_loader import SDFLoader
from .uri_handler import URIHandler


class Converter:
    """
    High-level orchestrator for the SDF → Godot v4 pipeline.
    """

    def __init__(self, input_file: Path, output_dir: Path, godot_cmd: str = ""):
        self.input_file = Path(input_file)
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.uri_handler = URIHandler(self.output_dir / "cache")
        if not godot_cmd:
            raise ValueError("godot_cmd is required (path to the Godot executable)")
        self.mesh_converter = MeshConverter(self.output_dir, godot_cmd=godot_cmd)
        self.loader = SDFLoader(self.uri_handler)
        self.writer = SceneWriter(self.output_dir)
        self.project_builder = ProjectBuilder(self.output_dir)
        self.scenes_dir = self.output_dir / "scenes"
        self.scenes_dir.mkdir(parents=True, exist_ok=True)
        self._include_scene_cache: Dict[str, str] = {}
        self._scene_name_counts: Dict[str, int] = {}
        self._finalized_scenes: set = set()  # Shared across all SceneBuilder instances

    def convert(self) -> Optional[Path]:
        if not self.input_file.exists():
            print(f"Input file not found: {self.input_file}")
            return None

        # First, do a full expansion to collect all material overrides and mesh scales
        full_expanded_root, _ = self.loader.load(self.input_file, expand_includes=True)
        material_builder = SceneBuilder(self.mesh_converter, self.uri_handler, finalized_scenes=self._finalized_scenes)
        material_builder.build(full_expanded_root)
        material_overrides = material_builder._mesh_material_overrides
        mesh_scales = material_builder._mesh_scales

        scene_tree = self._build_scene_tree(self.input_file, material_overrides=material_overrides, mesh_scales=mesh_scales)
        base_scene_name = scene_tree.name or self.input_file.stem
        scene_name = self._unique_scene_name(base_scene_name)
        scene_path = self.scenes_dir / f"{scene_name}.tscn"
        self.writer.write(scene_tree, scene_path)
        self.project_builder.write_project(scene_path.relative_to(self.output_dir).as_posix())

        print(f"[Converter] Created Godot project at {self.output_dir}")
        print(f"[Converter] Scene: {scene_path}")
        return scene_path

    # Internal helpers ---------------------------------------------------------
    def _build_scene_tree(self, sdf_path: Path, material_overrides=None, mesh_scales=None):
        xml_root, sdformat_root = self.loader.load(sdf_path, expand_includes=False)
        resolver = lambda uri, resolved, name: self._resolve_include_scene(uri, resolved, name, material_overrides=material_overrides, mesh_scales=mesh_scales)
        builder = SceneBuilder(self.mesh_converter, self.uri_handler,
                               include_scene_resolver=resolver,
                               material_overrides=material_overrides,
                               mesh_scales=mesh_scales,
                               finalized_scenes=self._finalized_scenes)
        scene_tree = builder.build(xml_root)

        version = xml_root.attrib.get("version", "")
        if version:
            scene_tree.metadata["sdf_version"] = version
        if sdformat_root:
            scene_tree.metadata["sdformat_loaded"] = True
        return scene_tree

    def _resolve_include_scene(self, uri: str, resolved: Path, include_name: Optional[str] = None, material_overrides=None, mesh_scales=None) -> Optional[str]:
        """
        Builds (once) and returns a relative path to a sub-scene for the given include.
        """
        key = str(resolved.resolve())
        if key in self._include_scene_cache:
            return self._include_scene_cache[key]

        base_name = include_name or resolved.stem or "include"
        safe_name = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in base_name)
        scene_basename = self._unique_scene_name(safe_name)
        scene_path = self.scenes_dir / f"{scene_basename}.tscn"
        scene_rel = scene_path.relative_to(self.output_dir).as_posix()

        # Cache early to break potential recursive include cycles
        self._include_scene_cache[key] = scene_rel

        sub_tree = self._build_scene_tree(resolved, material_overrides=material_overrides, mesh_scales=mesh_scales)
        self.writer.write(sub_tree, scene_path)
        return scene_rel

    def _unique_scene_name(self, base_name: str) -> str:
        """
        Generates a unique scene filename stem within the converter run.
        """
        count = self._scene_name_counts.get(base_name, 0)
        while True:
            candidate = base_name if count == 0 else f"{base_name}_{count}"
            if not (self.scenes_dir / f"{candidate}.tscn").exists():
                break
            count += 1
        self._scene_name_counts[base_name] = count + 1
        return candidate
