"""Lazy CPU ONNX person embeddings with the model's explicit RGB contract."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image
from server.nodes import EmbeddingModel

from .types import ReIDContract


class OnnxEmbeddingModel(EmbeddingModel):
    """Own one model session per source; never substitute synthetic features.

    Crops are BGR uint8. The official OSNet transform is PIL bilinear
    resize, RGB /255 and ImageNet normalization. Crop selection and batch size
    belong to the caller; output positions preserve unavailable vectors.
    """

    def __init__(self, model_path: str | Path, config_path: str | Path, *,
                 intra_op_threads: int = 2, session_factory: Callable | None = None):
        if type(intra_op_threads) is not int or intra_op_threads < 1:
            raise ValueError("intra_op_threads must be a positive integer")
        self.model_path, self.config_path = Path(model_path), Path(config_path)
        self.intra_op_threads = intra_op_threads
        self._session_factory = session_factory
        self._session = None
        self._contract: ReIDContract | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._state = "unprepared"
        self._error: str | None = None
        self._signature: str | None = None

    @staticmethod
    def _contract_signature(contract: ReIDContract) -> str:
        preprocessing = dict(layout="NCHW", color="RGB", resize="pil_bilinear", pixel_scale="1/255",
                             height=contract.height, width=contract.width, mean=contract.mean, std=contract.std,
                             output_dimensions=contract.dimensions, output_normalization="L2")
        digest = hashlib.sha256(json.dumps(preprocessing, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return f"onnx-reid:{contract.sha256}:{digest}"

    @property
    def model_signature(self) -> str:
        """Identify both learned weights and preprocessing for gallery isolation."""
        with self._lock:
            return self._signature or self._contract_signature(self._read_contract())

    def status(self) -> dict:
        with self._lock:
            return dict(state=self._state, model_signature=self._signature, error=self._error)

    def _read_contract(self) -> ReIDContract:
        configuration = json.loads(self.config_path.read_text(encoding="utf-8"))
        incoming, outgoing = configuration["input"], configuration["output"]
        if (configuration.get("schema_version") != 1 or incoming.get("dtype") != "float32"
                or incoming.get("layout") != "NCHW" or incoming.get("color") != "RGB"
                or incoming.get("resize") != "pil_bilinear" or incoming.get("pixel_scale") != "1/255"
                or outgoing.get("normalization") != "L2"):
            raise ValueError("Unsupported Re-ID preprocessing or embedding contract")
        for value in (incoming["height"], incoming["width"], outgoing["dimensions"]):
            if type(value) is not int or value < 1:
                raise ValueError("Re-ID image and vector dimensions must be positive integers")
        for key, values in (("mean", incoming["mean"]), ("std", incoming["std"])):
            if (not isinstance(values, list) or len(values) != 3
                    or any(isinstance(value, bool) or not isinstance(value, (int, float))
                           or not math.isfinite(value) or (key == "std" and value <= 0) for value in values)):
                raise ValueError("Re-ID normalization requires three finite channels and positive standard deviations")
        digest = configuration["sha256"]
        if (not isinstance(digest, str) or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)):
            raise ValueError("Re-ID model requires a SHA-256 fingerprint")
        if any(not isinstance(value, str) or not value for value in (incoming["name"], outgoing["name"])):
            raise ValueError("Re-ID tensor names must be non-empty strings")
        return ReIDContract(incoming["name"], outgoing["name"], incoming["height"], incoming["width"],
                            outgoing["dimensions"], tuple(incoming["mean"]), tuple(incoming["std"]), digest)

    def prepare(self) -> None:
        """Verify the deployed asset and create the CPU session only on demand."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Re-ID encoder is closed")
            if self._session is not None:
                return
            try:
                self._load()
            except Exception as exc:
                self._state, self._error = "failed", str(exc)
                raise

    def _load(self):
        contract = self._read_contract()
        if hashlib.sha256(self.model_path.read_bytes()).hexdigest() != contract.sha256:
            raise ValueError("Re-ID model hash does not match its deployment contract")
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = self.intra_op_threads
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.enable_profiling = False
        # Yield idle OSNet workers to the other stages and sources.
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        factory = self._session_factory or ort.InferenceSession
        session = factory(str(self.model_path), sess_options=options, providers=["CPUExecutionProvider"])
        inputs, outputs = session.get_inputs(), session.get_outputs()
        if (len(inputs) != 1 or len(outputs) != 1 or inputs[0].name != contract.input_name
                or outputs[0].name != contract.output_name or inputs[0].type != "tensor(float)"
                or outputs[0].type != "tensor(float)"
                or len(inputs[0].shape) != 4 or inputs[0].shape[1:] != [3, contract.height, contract.width]
                or len(outputs[0].shape) != 2 or outputs[0].shape[1] != contract.dimensions
                or isinstance(inputs[0].shape[0], int)):
            raise ValueError("Re-ID ONNX input/output shapes do not match the dynamic-batch contract")
        self._contract, self._session = contract, session
        self._signature = self._contract_signature(contract)
        self._state, self._error = "ready", None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._session = self._contract = None
            self._state, self._error = "closed", None

    def _preprocess(self, crops) -> np.ndarray:
        contract = self._contract
        tensor = np.empty((len(crops), 3, contract.height, contract.width), dtype=np.float32)
        for crop, planes in zip(crops, tensor):
            # PIL resizes each channel independently. Convert BGR to RGB while
            # writing the resized bytes into the final NCHW batch.
            resized = Image.fromarray(crop).resize((contract.width, contract.height), resample=Image.Resampling.BILINEAR)
            planes[:] = np.asarray(resized).transpose(2, 0, 1)[::-1]
        tensor /= np.float32(255)
        tensor -= np.asarray(contract.mean, dtype=np.float32)[None, :, None, None]
        tensor /= np.asarray(contract.std, dtype=np.float32)[None, :, None, None]
        return tensor

    def encode_crops(self, crops):
        """Infer one explicitly bounded crop batch, preserving unavailable positions."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Re-ID model is closed")
            if not crops:
                return []
            self.prepare()
            contract = self._contract
            tensor = self._preprocess(crops)
            try:
                vectors = np.asarray(self._session.run([contract.output_name], {contract.input_name: tensor})[0])
                if vectors.shape != (len(crops), contract.dimensions):
                    raise ValueError("Re-ID inference returned a different batch or vector dimension")
            except Exception as exc:
                self._state, self._error = "failed", str(exc)
                raise
            result = []
            for vector in vectors:
                norm = np.linalg.norm(vector.astype(np.float64))
                result.append(np.asarray(vector / norm, dtype=np.float32).copy()
                              if np.isfinite(vector).all() and norm > 0 and math.isfinite(norm) else None)
            return result
