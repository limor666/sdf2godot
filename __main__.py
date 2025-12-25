import argparse
from pathlib import Path

from .converter import Converter


def main():
    parser = argparse.ArgumentParser(description="SDF → Godot v4 converter (sdformat + recursive includes).")
    parser.add_argument("input", help="Input SDF/world file")
    parser.add_argument("output", help="Output Godot project directory")
    parser.add_argument(
        "--godot",
        required=True,
        help="Path to the Godot 4 executable (used to bake glTF files into pure scenes)",
    )
    args = parser.parse_args()

    converter = Converter(Path(args.input), Path(args.output), godot_cmd=args.godot)
    scene_path = converter.convert()
    if scene_path:
        print(f"Scene written to: {scene_path}")
    else:
        print("Conversion failed")


if __name__ == "__main__":
    main()
