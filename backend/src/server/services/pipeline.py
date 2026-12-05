"""Discover typed workflow nodes and atomically publish validated graph settings."""

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

from ..components.manager import ROOT_PORTS, ComponentManager
from ..core.errors import ServiceError
from ..nodes.configuration import normalize_configuration
from ..nodes.registry import NodeRegistry


def _encoded(configuration) -> bytes:
    return json.dumps(configuration, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _revision(configuration) -> str:
    return hashlib.sha256(_encoded(configuration)).hexdigest()


class PipelineService:
    """Persist graph settings; the workbench owns admission and runtime locks."""

    def __init__(self, settings):
        self.settings = settings
        self._lock = threading.RLock()
        self._revision_stamp = object()
        self._cached_revision = None

    def revision(self) -> str | None:
        """Observe saved settings without rebuilding the node catalog or models."""
        with self._lock:
            try:
                stat = self.settings.pipeline_config.stat()
                stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
            except OSError:
                stamp = None
            if stamp != self._revision_stamp:
                try:
                    revision = _revision(self._read())
                except ServiceError:
                    revision = None
                self._revision_stamp, self._cached_revision = stamp, revision
            return self._cached_revision

    def _read(self):
        try:
            configuration = json.loads(self.settings.pipeline_config.read_text(encoding="utf-8"))
            _encoded(configuration)
            return configuration
        except (OSError, ValueError, TypeError) as exc:
            raise ServiceError("pipeline_configuration_invalid", 422, str(exc)) from exc

    def _validated(self, configuration):
        try:
            _encoded(configuration)
            candidate = self.settings.with_pipeline(configuration)
            components = ComponentManager(candidate)
            components.catalog()
            return components.settings, components
        except (ValueError, TypeError, KeyError, AttributeError, ImportError, SyntaxError, OSError, RuntimeError) as exc:
            raise ServiceError("pipeline_configuration_invalid", 422, str(exc)) from exc

    def registry(self) -> NodeRegistry:
        """Resolve providers from one current saved configuration snapshot."""
        with self._lock:
            configuration = self._read()
            try:
                return NodeRegistry(self.settings.with_pipeline(configuration))
            except (ValueError, TypeError, KeyError, AttributeError, ImportError, SyntaxError, OSError, RuntimeError) as exc:
                raise ServiceError("pipeline_configuration_invalid", 422, str(exc)) from exc

    def snapshot(self, *, allow_unavailable_catalog=False) -> dict:
        with self._lock:
            configuration = self._read()
            catalog = []
            try:
                candidate = self.settings.with_pipeline(configuration)
                registry = NodeRegistry(candidate)
                catalog = registry.catalog()
                draft = normalize_configuration(candidate.pipeline, registry.providers)
            except (ValueError, TypeError, KeyError, AttributeError, ImportError, SyntaxError, OSError, RuntimeError) as exc:
                if not allow_unavailable_catalog:
                    raise ServiceError("pipeline_configuration_invalid", 422, str(exc)) from exc
                draft = configuration
            # A refreshed collection may remove a kind used by the saved graph.
            # Return that graph for repair; only apply compiles and admits it.
            return dict(configuration=draft, catalog=catalog,
                        root_ports=[dict(name=name, type=kind.__name__) for name, kind in ROOT_PORTS.items()],
                        revision=_revision(configuration))

    def replace(self, configuration: dict, revision: str):
        """Validate before writing; failures preserve the current file and graph."""
        with self._lock:
            if revision != _revision(self._read()):
                raise ServiceError("pipeline_revision_conflict", 409)
            candidate, components = self._validated(configuration)
            destination = self.settings.pipeline_config
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                                 prefix=".pipeline-", suffix=".tmp", delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(candidate.pipeline, output, ensure_ascii=False, indent=2, allow_nan=False)
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
                if revision != _revision(self._read()):
                    raise ServiceError("pipeline_revision_conflict", 409)
                os.replace(temporary, destination)
            except OSError as exc:
                raise ServiceError("pipeline_write_failed", 500, str(exc)) from exc
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
            self.settings = candidate
            return candidate, components
