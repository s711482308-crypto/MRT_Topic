"""Source-owned RTMDet-m ONNX Runtime session."""

import re
from pathlib import Path
from threading import RLock

from server.nodes import DetectionModel


def execution_provider(device):
    name = device.strip().lower()
    if name == "cpu":
        return "CPUExecutionProvider", {}
    if name == "cuda":
        return "CUDAExecutionProvider", {"device_id": 0}
    match = re.fullmatch(r"(?:cuda:)?([0-9]+)", name)
    if match:
        return "CUDAExecutionProvider", {"device_id": int(match[1])}
    raise ValueError(f"Unsupported RTMDet device {device!r}. Use cpu, cuda, or cuda:<index>.")


class RTMDetPersonModel(DetectionModel):
    def __init__(self, path, device="cpu", intra_op_threads=4):
        self.model_path = Path(path)
        self.device = device
        self.intra_op_threads = intra_op_threads
        self._session = None
        self._closed = False
        self._lock = RLock()

    def prepare(self):
        with self._lock:
            if self._closed:
                raise RuntimeError("RTMDet model is closed")
            if self._session is not None:
                return
            import onnxruntime as ort

            provider, provider_options = execution_provider(self.device)
            if provider not in ort.get_available_providers():
                raise RuntimeError(f"RTMDet device {self.device!r} requires {provider} in ONNX Runtime")
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.intra_op_threads
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            session = ort.InferenceSession(str(self.model_path), sess_options=options,
                                           providers=[(provider, provider_options)])
            if session.get_providers()[0] != provider:
                raise RuntimeError(f"ONNX Runtime could not initialize {provider} for RTMDet device {self.device!r}")
            session.disable_fallback()
            inputs = [(value.name, value.type, value.shape) for value in session.get_inputs()]
            outputs = {value.name: (value.type, value.shape) for value in session.get_outputs()}
            if inputs != [("image", "tensor(float)", [1, 3, 640, 640])] or outputs != {
                "boxes": ("tensor(float)", [1, 8400, 4]), "scores": ("tensor(float)", [1, 8400])
            }:
                raise ValueError("Incompatible RTMDet ONNX input/output names, types or shapes")
            self._session = session

    def predict(self, frame, *, confidence, labels):
        with self._lock:
            self.prepare()
            if labels is not None:
                if set(labels) - {"person"}:
                    raise ValueError("RTMDet person supports only the 'person' label")
                if not labels:
                    return []
            from .inference import detect

            return detect(self._session, frame, confidence)

    def close(self):
        with self._lock:
            self._closed = True
            self._session = None
