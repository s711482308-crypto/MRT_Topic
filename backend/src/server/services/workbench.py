"""Coordinate source and run operations without HTTP dependencies."""

from ..components.manager import ComponentManager
from ..core.errors import ServiceError
from .runs.manager import RunManager
from .sources.catalog import SourceStore


class WorkbenchService:
    def __init__(self, settings, analyzer_factory=None):
        self.settings = settings
        self.components = ComponentManager(settings)
        self._initial_action = self.components.create_actions().status()
        self.sources = SourceStore(settings.runtime_path / "sources")
        self.runs = RunManager(settings, analyzer_factory, self.components)

    def status(self) -> dict:
        current = self.runs.current()
        action = current.snapshot()["action"] if current else None
        action = action if action is not None else self._initial_action
        action_ready = action["state"] in {"warming_up", "ready"}
        metadata = self.components.status_metadata()
        limitations = list(self.settings.pipeline.get("limitations", []))
        if not action_ready:
            limitations.append("action_preprocessing_unconfigured")
        options = self.components.component_options("detector")
        model_path = options.get("model_path")
        capabilities = dict(self.settings.pipeline.get("capabilities", {}), action_detection=action_ready)
        return dict(
            service="MRT Server", model=dict(
                name=model_path.name if model_path else metadata["providers"]["detector"].split(":")[-1],
                available=model_path.is_file() if model_path else True, classes=metadata["labels"]),
            providers=metadata["providers"], defaults=dict(confidence=self.settings.default_confidence),
            capabilities=capabilities, action=action, limitations=limitations,
            max_upload_mb=self.settings.max_upload_mb)

    async def upload_source(self, upload):
        return await self.sources.upload(upload, self.settings.max_upload_mb * 1024 * 1024)

    def delete_source(self, source_id):
        # Deletion and run start form one transaction at the application boundary.
        with self.runs.lock:
            if self.runs.source_is_active(source_id):
                raise ServiceError("source_in_use", 409)
            self.sources.delete(source_id)

    def start_run(self, source_id, confidence, frame_stride):
        with self.runs.lock:
            source = self.sources.get(source_id)
            return self.runs.start(source, self.sources.target(source), confidence, frame_stride).snapshot()

    def current_run(self):
        run = self.runs.current()
        return run.snapshot() if run else None

    def close(self):
        self.runs.close()
