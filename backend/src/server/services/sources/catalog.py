"""Video and camera catalog, with one metadata record per source."""

import asyncio
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from ...core.errors import ServiceError
from ...utils.video import probe_video


class SourceError(ServiceError):
    """Source-specific validation failure."""


class SourceStore:
    EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v"}

    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._sources = {}
        for path in self.directory.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                source_id = record["id"]
                if path.stem != source_id or not self._valid_id(source_id):
                    continue
                if record.get("kind") == "camera":
                    record["device"] = self._camera_device(record["device"])
                    self._sources[source_id] = record
                elif self.path(record).is_file():
                    self._sources[source_id] = record
            except (ValueError, OSError, KeyError, TypeError):
                continue

    @staticmethod
    def _valid_id(value: str) -> bool:
        return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)

    def path(self, source: dict) -> Path:
        candidate = (self.directory / source["filename"]).resolve()
        if candidate.parent != self.directory:
            raise SourceError("invalid_source")
        return candidate

    def list(self) -> list[dict]:
        with self._lock:
            return [self.public(source) for source in self._sources.values()]

    @staticmethod
    def public(source: dict) -> dict:
        return {key: value for key, value in source.items() if key not in {"filename", "device"}}

    @staticmethod
    def _camera_device(device: int | str) -> int | str:
        if type(device) is int and 0 <= device <= 255:
            return device
        if isinstance(device, str):
            try:
                parsed = urlsplit(device.strip())
                if parsed.scheme in {"rtsp", "rtsps", "http", "https"} and parsed.hostname:
                    return device.strip()
            except ValueError:
                pass
        raise SourceError("invalid_camera", 422)

    @classmethod
    def camera_request(cls, name: str, device: int | str) -> tuple[str, int | str]:
        device = cls._camera_device(device)
        name = name.strip()
        if not name or len(name) > 180:
            raise SourceError("invalid_camera", 422)
        return name, device

    def add_camera(self, name: str, device: int | str) -> dict:
        name, device = self.camera_request(name, device)
        source_id = uuid4().hex
        record = dict(id=source_id, name=name, kind="camera", device=device,
                      fps=None, width=None, height=None, total_frames=None,
                      duration_seconds=None, size_bytes=0)
        with self._lock:
            (self.directory / f"{source_id}.json").write_text(
                json.dumps(record, ensure_ascii=False), encoding="utf-8")
            self._sources[source_id] = record
        return self.public(record)

    def target(self, source: dict) -> Path | str | int:
        return source["device"] if source.get("kind") == "camera" else self.path(source)

    def get(self, source_id: str) -> dict:
        with self._lock:
            if source_id not in self._sources:
                raise SourceError("source_not_found", 404)
            return dict(self._sources[source_id])

    def resolve(self, source_id: str) -> tuple[dict, Path | str | int]:
        source = self.get(source_id)
        return source, self.target(source)

    async def upload(self, upload, limit_bytes: int) -> dict:
        # Never use the client-supplied filename as a filesystem path.
        name = (upload.filename or "video").replace("\\", "/").split("/")[-1][:180]
        extension = Path(name).suffix.lower()
        source_id = uuid4().hex
        filename = source_id + extension
        destination = self.directory / filename
        size = 0
        try:
            if extension not in self.EXTENSIONS:
                raise SourceError("unsupported_video", 415)
            with destination.open("wb") as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit_bytes:
                        raise SourceError("upload_too_large", 413)
                    output.write(chunk)
            metadata = await asyncio.to_thread(probe_video, destination)
            record = dict(id=source_id, name=name, kind="video", filename=filename,
                          size_bytes=size, **metadata)
            (self.directory / f"{source_id}.json").write_text(
                json.dumps(record, ensure_ascii=False), encoding="utf-8")
            with self._lock:
                self._sources[source_id] = record
            return self.public(record)
        except BaseException:
            destination.unlink(missing_ok=True)
            (self.directory / f"{source_id}.json").unlink(missing_ok=True)
            raise
        finally:
            await upload.close()

    def delete(self, source_id: str) -> None:
        with self._lock:
            source = self.get(source_id)
            if source.get("kind") != "camera":
                self.path(source).unlink(missing_ok=True)
            (self.directory / f"{source_id}.json").unlink(missing_ok=True)
            del self._sources[source_id]
