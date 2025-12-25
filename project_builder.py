from pathlib import Path


class ProjectBuilder:
    """
    Writes minimal Godot project scaffolding so the converted scene opens cleanly.
    """

    def __init__(self, output_dir: Path):
        self.output_dir = Path(output_dir)

    def write_project(self, main_scene: str) -> None:
        project_path = self.output_dir / "project.godot"
        if project_path.exists():
            return

        project_contents = [
            "; Engine configuration file.",
            "; It is best edited using the editor UI and not directly,",
            "; since the parameters that go here are not all obvious.",
            ";",
            "; Format:",
            ";   [section] ; section goes between []",
            ";   param=value ; assign values to parameters",
            "",
            "config_version=5",
            "",
            "[application]",
            f'config/name="{self.output_dir.name}"',
            f'run/main_scene="res://{main_scene}"',
            "",
            "[rendering]",
            "renderer/render_loop_enabled=true",
            "",
            "[physics]",
            "common/enable_pause_aware_picking=true",
            "",
        ]

        project_path.write_text("\n".join(project_contents), encoding="utf-8")

        icon = self.output_dir / "icon.svg"
        if not icon.exists():
            icon.write_text(
                """<svg height="128" width="128" xmlns="http://www.w3.org/2000/svg">
<rect width="128" height="128" fill="#1e88e5"/>
<circle cx="64" cy="64" r="36" fill="#bbdefb"/>
<text x="64" y="74" font-size="48" text-anchor="middle" fill="#0d47a1">S</text>
</svg>
""",
                encoding="utf-8",
            )
