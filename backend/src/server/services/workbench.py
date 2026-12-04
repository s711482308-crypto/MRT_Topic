"""Coordinate source and run operations without HTTP dependencies."""

from ..components.manager import ComponentManager
from ..core.errors import ServiceError
from ..input.camera_probe import probe_camera
from .pipeline import PipelineService
from .runs.manager import RunManager
from .sources.catalog import SourceStore


class WorkbenchService:
    def __init__(self, settings, analyzer_factory=None):
        self.settings = settings
        self.components = ComponentManager(settings)
        self.pipeline = PipelineService(settings)
        self._previous_graph_runs = set()
        self.sources = SourceStore(settings.runtime_path / "sources")
        self.runs = RunManager(settings, analyzer_factory, self.components)

    def status(self) -> dict:
        with self.runs.lock:
            return self._status()

    def _status(self) -> dict:
        current = self.runs.current()
        action = current.snapshot()["action"] if current and current.data["id"] not in self._previous_graph_runs else None
        metadata = self.components.status_metadata()
        configured_capabilities = metadata["capabilities"]
        action_ready = (action.get("state") in {"warming_up", "ready"} if action is not None
                        else "action_detection" in configured_capabilities)
        limitations = list(self.settings.pipeline.get("limitations", []))
        if "action_detection" in configured_capabilities and action is not None and not action_ready:
            limitations.append("action_preprocessing_unconfigured")
        capabilities = {name: name in configured_capabilities for name in (
            "person_detection", "tracking", "holder_association", "reid", "multicamera_tracking")}
        capabilities["action_detection"] = action_ready
        return dict(
            service="MRT Server", model=dict(
                name=metadata["model_name"], available=metadata["model_available"], classes=metadata["labels"]),
            providers=metadata["providers"], defaults=dict(confidence=self.settings.default_confidence),
            capabilities=capabilities, action=action, limitations=limitations,
            max_tracking_sources=self.settings.pipeline.get("tracking", {}).get("max_sources", 4),
            max_upload_mb=self.settings.max_upload_mb)

    async def upload_source(self, upload):
        return await self.sources.upload(upload, self.settings.max_upload_mb * 1024 * 1024)

    def add_camera(self, name, device):
        name, device = self.sources.camera_request(name, device)
        probe_camera(device)
        return self.sources.add_camera(name, device)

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

    def start_tracking_group(self, source_ids, confidence, frame_stride):
        with self.runs.lock:
            self.runs.check_group_selection(source_ids)
            sources = [self.sources.get(identifier) for identifier in source_ids]
            targets = [(source, self.sources.target(source)) for source in sources]
            self.runs.check_group_sources(targets)
            self.runs.start_group(targets, confidence, frame_stride)
            return self.runs.batch_snapshot()

    def current_batch(self):
        return self.runs.batch_snapshot()

    def start_batch(self, source_ids, confidence, frame_stride):
        with self.runs.lock:
            self.runs.check_batch_selection(source_ids)
            sources = [self.sources.get(identifier) for identifier in source_ids]
            targets = [(source, self.sources.target(source)) for source in sources]
            self.runs.check_batch_sources(targets)
            return self.runs.start_batch(targets, confidence, frame_stride)

    def pipeline_configuration(self):
        return self.pipeline.snapshot()

    def replace_pipeline(self, configuration, revision):
        # Admission, configuration publication and runtime replacement are one
        # transaction. Existing completed media retain their original metadata.
        with self.runs.lock:
            self.runs.check_configuration_change()
            settings, components = self.pipeline.replace(configuration, revision)
            self.runs.replace_configuration(settings, components)
            self.settings, self.components = settings, components
            self._previous_graph_runs = set(self.runs.runs)
            return self.pipeline.snapshot()

    def close(self):
        self.runs.close()
