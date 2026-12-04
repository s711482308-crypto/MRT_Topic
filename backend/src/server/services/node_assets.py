"""List and store opaque node assets using each node's declared field schema."""

import logging
import os
import re
from pathlib import Path
from uuid import uuid4

from ..core.errors import ServiceError
from ..nodes.configuration import asset_field
from ..nodes.registry import NodeRegistry

logger = logging.getLogger(__name__)



class NodeAssetService:
    """Keep opaque resources inside the selected provider's own package."""

    def __init__(self, settings, registry_factory=None):
        self.settings = settings
        self.registry_factory = registry_factory or (lambda: NodeRegistry(settings))

    def _location(self, node_kind, field_path):
        try:
            registry = self.registry_factory()
            descriptor = next((entry for entry in registry.catalog() if entry["kind"] == node_kind), None)
            if descriptor is None:
                raise ServiceError("node_kind_not_found", 404, "The selected node kind is not in the current node catalog")
            try:
                field = asset_field(descriptor["config_schema"], field_path)
            except ValueError as exc:
                raise ServiceError("node_asset_field_invalid", 422, str(exc)) from exc
            root = registry.resource_root(node_kind)
            if root is None:
                raise ServiceError("node_asset_path_invalid", 422,
                                   "Asset fields require a provider package with its own resources directory")
            root = Path(root)
            if not root.is_absolute() or not root.is_relative_to(self.settings.root):
                raise ServiceError("node_asset_path_invalid", 422,
                                   "Node package resources must remain inside the project")
            return field, self._checked(root, root)
        except ServiceError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, ImportError, SyntaxError, OSError) as exc:
            raise ServiceError("pipeline_configuration_invalid", 422, str(exc)) from exc

    @staticmethod
    def _checked(root, path):
        # Keep the lexical package boundary: resolving a junction before this
        # check would silently authorize a different node's resources tree.
        if (not root.is_absolute() or not root.parent.is_dir() or root.resolve() != root
                or path.resolve() != path or not path.is_relative_to(root)
                or (root.exists() and not root.is_dir())):
            raise ServiceError("node_asset_path_invalid", 422,
                               "Node assets must remain inside their provider package resources directory")
        return path

    @staticmethod
    def _matches(name, field):
        return not field.extensions or any(name.lower().endswith(extension) for extension in field.extensions)

    def _record(self, root, path):
        self._checked(root, path)
        return dict(path=path.relative_to(root).as_posix(), name=path.name, size_bytes=path.stat().st_size)

    def list(self, node_kind, field_path):
        field, root = self._location(node_kind, field_path)
        assets = []
        if root.is_dir():
            for current, directories, filenames in os.walk(root, followlinks=False):
                directory = Path(current)
                directories[:] = sorted(name for name in directories if not name.startswith(".upload-")
                                        and (directory / name).resolve() == directory / name)
                for name in sorted(filenames):
                    path = directory / name
                    if (path.resolve() == path and path.is_file() and self._matches(name, field)):
                        assets.append(self._record(root, path))
        return dict(assets=assets, extensions=list(field.extensions), asset_kind=field.asset_kind,
                    max_upload_mb=self.settings.max_upload_mb)

    @staticmethod
    def _filename(value, extensions=(), limit=180):
        original = (value or "").replace("\\", "/").split("/")[-1].strip()
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", original).rstrip(". ")
        if not filename:
            raise ServiceError("node_asset_name_invalid", 422, "Choose a named resource file")
        if len(filename) > limit:
            suffix = next((extension for extension in sorted(extensions, key=len, reverse=True)
                           if filename.lower().endswith(extension)), Path(filename).suffix)
            if len(suffix) >= limit:
                raise ServiceError("node_asset_name_invalid", 422, "The resource name is too long for its destination")
            filename = filename[:limit - len(suffix)] + suffix
        if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", filename.split(".")[0]):
            filename = "_" + filename
        return filename

    def _cleanup(self, root, file, directory):
        try:
            self._checked(root, file)
            file.unlink(missing_ok=True)
            directory.rmdir()
        except (OSError, ServiceError):
            logger.warning("Incomplete node asset could not be removed", exc_info=True)

    async def upload(self, node_kind, field_path, upload):
        staging = file = root = None
        try:
            field, root = self._location(node_kind, field_path)
            limit = 180
            if os.name == "nt":
                # Preserve the extension while leaving room for Windows' path
                # limit, including the hidden directory used before publication.
                prefix = root / "uploads" / (".upload-" + "0" * 32)
                limit = min(limit, 240 - len(str(prefix)) - 1)
                if limit < 1:
                    raise ServiceError("node_asset_path_invalid", 422, "The resource directory path is too long")
            filename = self._filename(upload.filename, field.extensions, limit)
            if not self._matches(filename, field):
                raise ServiceError("node_asset_extension_invalid", 415, "The file extension is not allowed by this field")
            uploads = self._checked(root, root / "uploads")
            uploads.mkdir(parents=True, exist_ok=True)
            self._checked(root, uploads)
            identifier = uuid4().hex
            staging = self._checked(root, uploads / f".upload-{identifier}")
            destination = self._checked(root, uploads / identifier)
            if destination.exists():
                raise ServiceError("node_asset_write_failed", 500, "A resource destination already exists")
            staging.mkdir()
            file = self._checked(root, staging / filename)
            size = 0
            with file.open("xb") as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > self.settings.max_upload_mb * 1024 * 1024:
                        raise ServiceError("upload_too_large", 413)
                    output.write(chunk)
            if size == 0:
                raise ServiceError("node_asset_empty", 422, "The resource file is empty")
            self._checked(root, staging)
            self._checked(root, destination)
            if destination.exists():
                raise ServiceError("node_asset_write_failed", 500, "A resource destination already exists")
            staging.rename(destination)
            return self._record(root, destination / filename)
        except OSError as exc:
            raise ServiceError("node_asset_write_failed", 500, str(exc)) from exc
        finally:
            if file is not None and staging is not None and staging.exists():
                self._cleanup(root, file, staging)
            await upload.close()
