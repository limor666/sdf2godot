"""
Fourth-iteration SDF → Godot converter.

This package relies on sdformat Python bindings when available, falls back to
XML parsing for robustness, and emits a Godot-ready project with meshes,
materials, and scenes laid out for easy inspection in the editor.
"""

__all__ = ["converter"]
