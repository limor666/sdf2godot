import copy
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional, Tuple

try:
    import sdformat as sdf
    _SDF_AVAILABLE = True
except ImportError:
    try:
        import sdformat16 as sdf  # type: ignore
        _SDF_AVAILABLE = True
    except ImportError:
        sdf = None
        _SDF_AVAILABLE = False


class SDFLoader:
    """
    Loads SDF files, resolves <include> tags recursively, and returns both the
    XML tree and an sdformat Root() object when the binding is installed.
    """

    def __init__(self, uri_handler):
        self.uri_handler = uri_handler

    def load(self, sdf_path: Path, expand_includes: bool = True) -> Tuple[ET.Element, Optional[object]]:
        """
        Loads an SDF, optionally expanding includes for the returned XML tree.
        sdformat (if available) still receives an expanded copy for parity.
        """
        sdf_path = Path(sdf_path).resolve()
        self.uri_handler.set_current_sdf_path(sdf_path)
        xml_root = ET.parse(sdf_path).getroot()
        xml_root.set("_base_path", str(sdf_path.parent))

        # Build tree for callers
        if expand_includes:
            build_root = self._expand_includes(copy.deepcopy(xml_root))
        else:
            build_root = xml_root

        # Always expand for sdformat to preserve full semantic parsing
        expanded_for_sdformat = self._expand_includes(copy.deepcopy(xml_root))
        sdformat_root = self._load_sdformat_tree(expanded_for_sdformat)
        return build_root, sdformat_root

    # Include handling ---------------------------------------------------------
    def _expand_includes(self, node: ET.Element, visited=None) -> ET.Element:
        """
        Recursively replaces <include> elements with the referenced model/world.
        Implemented with explicit parent traversal to avoid missing replacements.
        """
        visited = visited or set()

        def recurse(elem: ET.Element):
            children = list(elem)
            for idx, child in enumerate(children):
                if child.tag == "include":
                    uri = (child.findtext("uri") or "").strip()
                    if not uri:
                        continue
                    if uri in visited:
                        continue
                    visited.add(uri)

                    resolved = self.uri_handler.resolve_include(uri)
                    if not resolved or not resolved.exists():
                        print(f"[SDF] Could not resolve include {uri}")
                        continue

                    self.uri_handler.set_current_sdf_path(resolved)
                    include_tree = ET.parse(resolved).getroot()
                    include_root = self._get_first_model_or_world(include_tree)
                    if include_root is None:
                        print(f"[SDF] Include {uri} contains no <model> or <world>")
                        continue

                    # Apply overrides
                    name_override = child.findtext("name")
                    pose_override = child.findtext("pose")
                    new_elem = copy.deepcopy(include_root)
                    new_elem.set("_base_path", str(resolved.parent))
                    if name_override:
                        new_elem.set("name", name_override.strip())
                    if pose_override:
                        pose_node = new_elem.find("pose")
                        if pose_node is None:
                            pose_node = ET.SubElement(new_elem, "pose")
                        pose_node.text = pose_override.strip()

                    # Replace child and recurse into the new element
                    elem.remove(child)
                    elem.insert(idx, new_elem)
                    recurse(new_elem)
                else:
                    recurse(child)

        recurse(node)
        return node

    def _get_first_model_or_world(self, root: ET.Element) -> Optional[ET.Element]:
        for tag in ("model", "world"):
            found = root.find(tag)
            if found is not None:
                return found
        return None

    # sdformat helper ----------------------------------------------------------
    def _load_sdformat_tree(self, xml_root: ET.Element):
        """
        Loads the expanded XML with sdformat (when installed) by writing to a
        temporary file. This preserves parity with the C++ parser for semantic
        fields like inertia tensors.
        """
        if not _SDF_AVAILABLE:
            return None

        with tempfile.NamedTemporaryFile("w", suffix=".sdf", delete=False) as tmp:
            ET.ElementTree(xml_root).write(tmp.name, encoding="unicode")
            tmp_path = Path(tmp.name)

        try:
            root = sdf.Root()  # type: ignore
            errors = root.load(str(tmp_path))
            if errors:
                print(f"[SDF] sdformat reported issues: {errors}")
            return root
        except Exception as exc:  # pragma: no cover - sdformat optional
            print(f"[SDF] Failed to load expanded SDF with sdformat: {exc}")
            return None
        finally:
            try:
                tmp_path.unlink()
            except Exception:
                pass
