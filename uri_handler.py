import os
import zipfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests


class URIHandler:
    """
    Resolves SDF URIs (local paths, file://, http(s), and Gazebo Fuel) and
    caches downloaded assets.
    """

    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        # Godot scans the project folder recursively; ignore the cache to avoid
        # duplicate UID/import warnings when cached assets mirror copied ones.
        try:
            (self.cache_dir / ".gdignore").write_text("")
        except OSError:
            pass
        self.current_sdf_dir: Optional[Path] = None

    def set_current_sdf_path(self, sdf_path: Path) -> None:
        path = Path(sdf_path).resolve()
        self.current_sdf_dir = path if path.is_dir() else path.parent

    # Public API -----------------------------------------------------------------
    def resolve(self, uri: str) -> Optional[Path]:
        """
        Resolves a URI to a local filesystem path, downloading if necessary.
        """
        if not uri:
            return None

        uri = uri.strip()
        if uri.startswith("file://"):
            return Path(urlparse(uri).path)
        if uri.startswith("model://"):
            return self._resolve_model_uri(uri)
        if uri.startswith("http://") or uri.startswith("https://"):
            if "fuel" in uri or "ignitionrobotics" in uri or "gazebosim" in uri:
                return self._resolve_fuel_uri(uri)
            return self._download_generic(uri)

        # Plain relative/absolute path
        return self._resolve_local_path(uri)

    def resolve_include(self, uri: str) -> Optional[Path]:
        """
        Resolves an <include><uri> to a local SDF file.
        """
        path = self.resolve(uri)
        if not path:
            return None

        if path.is_file() and path.suffix in {".sdf", ".world", ".xacro", ".urdf"}:
            return path

        # Gazebo model folder: look for model.sdf
        candidate = path / "model.sdf"
        if candidate.exists():
            return candidate

        # Some fuel downloads nest by version folder
        for nested in path.glob("**/model.sdf"):
            return nested

        return path if path.is_file() else None

    # Internal helpers -----------------------------------------------------------
    def _resolve_local_path(self, uri: str) -> Optional[Path]:
        if not self.current_sdf_dir:
            return Path(uri).resolve()

        # Search relative to the current SDF folder first
        candidate = (self.current_sdf_dir / uri).resolve()
        if candidate.exists():
            return candidate

        # As a fallback, walk parents (mirrors ROS/Gazebo model search)
        for parent in self.current_sdf_dir.parents:
            candidate = (parent / uri).resolve()
            if candidate.exists():
                return candidate

        return Path(uri).resolve()

    def _resolve_model_uri(self, uri: str) -> Optional[Path]:
        """
        Handles model:// URIs. We treat them as relative to the current SDF
        directory or cached models.
        """
        parsed = urlparse(uri)
        model_path = parsed.path.lstrip("/")
        if not model_path:
            return None

        # Look next to the current SDF
        if self.current_sdf_dir:
            candidate = self.current_sdf_dir / model_path
            if candidate.exists():
                return candidate

        # Look in cache
        cached = self.cache_dir / model_path
        if cached.exists():
            return cached

        return None

    def _download_generic(self, uri: str) -> Optional[Path]:
        """
        Downloads a generic HTTP(S) resource into cache.
        """
        filename = Path(urlparse(uri).path).name or "download"
        dest = self.cache_dir / filename

        if dest.exists():
            return dest

        try:
            response = requests.get(uri, stream=True, timeout=30)
            response.raise_for_status()

            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(dest, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
            return dest
        except requests.RequestException as exc:
            print(f"[URI] Failed to download {uri}: {exc}")
            return None

    def _resolve_fuel_uri(self, uri: str) -> Optional[Path]:
        """
        Handles Gazebo Fuel model URIs by downloading the zip payload.
        The heuristic follows the documented layout:
        https://fuel.gazebosim.org/1.0/<owner>/models/<model>/<version>/<model>.zip
        """
        parsed = urlparse(uri)
        path_parts = parsed.path.strip("/").split("/")
        try:
            # .../<owner>/models/<model>/<version?>
            owner_idx = path_parts.index("models") - 1
            owner = path_parts[owner_idx]
            model = path_parts[owner_idx + 2]
            version = path_parts[owner_idx + 3] if len(path_parts) > owner_idx + 3 else "1"
        except Exception:
            print(f"[URI] Unrecognized Fuel URI format: {uri}")
            return None

        target_dir = self.cache_dir / "fuel" / owner / model / version
        model_sdf = target_dir / "model.sdf"
        if model_sdf.exists():
            return model_sdf

        zip_url = f"{parsed.scheme}://{parsed.netloc}/1.0/{owner}/models/{model}/{version}/{model}.zip"
        zip_path = target_dir.with_suffix(".zip")
        target_dir.mkdir(parents=True, exist_ok=True)

        try:
            print(f"[URI] Downloading Fuel model {owner}/{model}@{version}")
            with requests.get(zip_url, stream=True, timeout=60) as resp:
                resp.raise_for_status()
                with open(zip_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)

            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(target_dir)
            zip_path.unlink(missing_ok=True)

            if model_sdf.exists():
                return model_sdf
        except requests.RequestException as exc:
            print(f"[URI] Failed to download Fuel archive: {exc}")
        except zipfile.BadZipFile:
            print(f"[URI] Bad zip from Fuel: {zip_path}")

        return None
