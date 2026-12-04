"""Own the deployed action tensors/session without temporal or decision state."""

import json
from copy import deepcopy
from pathlib import Path

from server.nodes import ActionModel

from .deployment import load_labels, validate_model_configuration
from .inference import create_session, validate_session


class OnnxActionModel(ActionModel):
    def __init__(self, model_path, label_path, config_path, session_factory=None):
        self.model_path = Path(model_path)
        self.session_factory = session_factory
        self.session = None
        self._closed = False
        self._config, self._labels = {}, {}
        self._state, self._reason, self._error, self._missing = "unconfigured", "needs_configuration", None, []
        try:
            self._labels = load_labels(Path(label_path))
            self._config = json.loads(Path(config_path).read_text(encoding="utf-8"))
            self._missing = validate_model_configuration(self._config, self._labels)
            if not self._config.get("enabled", False):
                self._reason = "disabled"
            elif not self.model_path.is_file():
                self._reason = "model_not_found"
            elif self._missing:
                self._reason = "needs_configuration"
            else:
                self._state, self._reason = "warming_up", "buffering"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._state, self._reason, self._error = "failed", "configuration_invalid", str(exc)

    def configuration(self):
        return deepcopy(self._config), dict(self._labels)

    def status(self):
        return dict(state=self._state, reason=self._reason, error=self._error, missing_fields=list(self._missing))

    def prepare(self):
        if self._closed:
            raise RuntimeError("Action model is closed")
        if self.session is None and self._state in {"warming_up", "ready"}:
            try:
                session = create_session(self.model_path, self._config.get("execution", {}), self.session_factory)
                validate_session(session, self._config["model_contract"])
                self.session = session
            except Exception as exc:
                self._state, self._reason, self._error = "failed", "action_inference_failed", str(exc)

    def run(self, outputs, feed):
        self.prepare()
        if self.session is None:
            raise RuntimeError(self._error or self._reason)
        try:
            return self.session.run(outputs, feed)
        except Exception as exc:
            self._state, self._reason, self._error = "failed", "action_inference_failed", str(exc)
            raise

    def close(self):
        self._closed = True
        self.session = None
