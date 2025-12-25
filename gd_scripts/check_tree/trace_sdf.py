#!/usr/bin/env python3
"""Trace the pose chain for a named SDF element.

Run with the SDF path and the target name:
    python check_tree/trace_sdf.py path/to/world.sdf chassis
"""

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Optional, Tuple


# Ensure local imports work when running as a standalone script
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    # Reuse the existing pose parser so results match the converter
    from sdf_to_godot6.transforms import parse_pose  # type: ignore
except Exception:  # pragma: no cover - fallback when package is unavailable
    def parse_pose(text: str):
        parts = [float(x) for x in text.strip().split()] if text else []
        while len(parts) < 6:
            parts.append(0.0)
        pos = tuple(parts[:3])
        rot = tuple(parts[3:6])
        return pos, rot


Vector3 = Tuple[float, float, float]


def _build_parent_map(root: ET.Element) -> Dict[ET.Element, ET.Element]:
    """Maps each element to its parent for quick upward traversal."""
    return {child: parent for parent in root.iter() for child in list(parent)}


def _find_by_name(root: ET.Element, target: str) -> Optional[ET.Element]:
    for elem in root.iter():
        if elem.get("name") == target:
            return elem
    return None


def _pose_from_element(elem: ET.Element) -> Tuple[Vector3, Vector3, Optional[str], Optional[str]]:
    """Returns parsed pose, raw text, and relative_to if present."""
    pose_elem = elem.find("pose")
    raw = pose_elem.text.strip() if pose_elem is not None and pose_elem.text else None
    relative_to = pose_elem.attrib.get("relative_to") if pose_elem is not None else None
    pos, rot = parse_pose(raw or "")
    return pos, rot, raw, relative_to


def _format_pose(pos: Vector3, rot: Vector3) -> str:
    return (
        f"pos=({pos[0]:.4f}, {pos[1]:.4f}, {pos[2]:.4f}), "
        f"rpy=({rot[0]:.4f}, {rot[1]:.4f}, {rot[2]:.4f})"
    )


def _print_chain(target: ET.Element, parent_map: Dict[ET.Element, ET.Element]) -> None:
    current: Optional[ET.Element] = target
    while current is not None:
        pos, rot, raw, relative_to = _pose_from_element(current)
        rel_note = f" relative_to='{relative_to}'" if relative_to else ""
        raw_note = f" raw_pose='{raw}'" if raw else ""
        print(
            f"{current.tag} '{current.get('name', '<unnamed>')}' -> "
            f"{_format_pose(pos, rot)}{rel_note}{raw_note}"
        )
        current = parent_map.get(current)


def main() -> int:
    parser = argparse.ArgumentParser(description="Print a node's pose and its parent chain from an SDF file.")
    parser.add_argument("sdf_path", type=Path, help="Path to an .sdf or .world file")
    parser.add_argument("node_name", help="Element name to search for (matches the 'name' attribute)")
    args = parser.parse_args()

    if not args.sdf_path.exists():
        print(f"SDF file not found: {args.sdf_path}")
        return 1

    root = ET.parse(args.sdf_path).getroot()
    parent_map = _build_parent_map(root)
    target = _find_by_name(root, args.node_name)
    if target is None:
        print(f"No element named '{args.node_name}' found in {args.sdf_path}")
        return 1

    _print_chain(target, parent_map)
    return 0


if __name__ == "__main__":
    sys.exit(main())
