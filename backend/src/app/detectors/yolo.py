"""Lazy local YOLO inference for the class labels selected by its caller."""

from __future__ import annotations

from math import isfinite
from pathlib import Path
from typing import Any, Callable, Sequence

from server.types.components import BaseDetector
from server.types.contracts import Detection
from server.utils.geometry import area


class YoloDetector(BaseDetector):
    """Own one model instance; never download a replacement for a missing path."""

    def __init__(self, model_path: str | Path, confidence: float = 0.35,
                 image_size: int = 640, device: str = "cpu", *,
                 labels: Sequence[str],
                 torch_threads: int = 4,
                 model_factory: Callable | None = None):
        if isinstance(labels, str) or not labels or any(
            not isinstance(label, str) or not label.strip() for label in labels
        ):
            raise ValueError("Configured YOLO labels must be a non-empty sequence of names.")
        self.labels = tuple(dict.fromkeys(label.strip().lower() for label in labels))
        self._requested_labels = frozenset(self.labels)
        self.model_path = Path(model_path)
        self.confidence = confidence
        self.image_size = image_size
        self.device = device
        if isinstance(torch_threads, bool) or not isinstance(torch_threads, int) or torch_threads < 1:
            raise ValueError("torch_threads must be a positive integer")
        self.torch_threads = torch_threads
        self._model_factory = model_factory
        self._model: Any = None
        self._class_ids: list[int] = []

    def _load_model(self) -> Any:
        if self._model is None:
            if not self.model_path.is_file():
                raise FileNotFoundError(f"YOLO model not found: {self.model_path}")
            if self._model_factory is None:
                from ultralytics import YOLO

                model = YOLO(str(self.model_path))
            else:
                model = self._model_factory(str(self.model_path))
            names = model.names
            entries = names.items() if isinstance(names, dict) else enumerate(names)
            labels = {int(index): str(label).strip().lower() for index, label in entries}
            missing = self._requested_labels.difference(labels.values())
            if missing:
                raise ValueError(
                    "Configured YOLO labels are not supported by the model: "
                    + ", ".join(sorted(missing))
                )
            self._class_ids = [
                index for index, label in labels.items()
                if label in self._requested_labels
            ]
            self._model = model
        return self._model

    def prepare(self) -> None:
        import numpy as np

        # Initialize the predictor and kernels before advancing the source clock.
        self.detect(np.zeros((self.image_size, self.image_size, 3), dtype=np.uint8))

    def detect(self, frame: Any) -> list[Detection]:
        """Return configured-class boxes in pixels without writing inference artifacts."""
        model = self._load_model()
        predictions = model.predict(
            source=frame, conf=self.confidence, imgsz=self.image_size,
            device=self.device, classes=self._class_ids, verbose=False,
            save=False, save_txt=False, save_crop=False, show=False,
        )
        if self._model_factory is None:
            import torch

            # Predictor setup selects the device and resets PyTorch's process
            # thread count. Apply the configured budget after that setup too.
            if torch.get_num_threads() != self.torch_threads:
                torch.set_num_threads(self.torch_threads)
        detections = self._detections(predictions[0]) if predictions else []
        return [item for item in detections if item.label in self._requested_labels]

    @staticmethod
    def _detections(result: Any) -> list[Detection]:
        if result.boxes is None:
            return []
        boxes = result.boxes.xyxy.cpu().tolist()
        scores = result.boxes.conf.cpu().tolist()
        classes = result.boxes.cls.cpu().tolist()
        detections = []
        for bbox, score, class_id in zip(boxes, scores, classes):
            coordinates = tuple(float(value) for value in bbox)
            if (len(coordinates) != 4 or not all(isfinite(value) for value in coordinates)
                    or not isfinite(score) or area(coordinates) <= 0):
                continue
            detections.append(Detection(
                label=str(result.names[int(class_id)]).strip().lower(),
                bbox=coordinates,
                confidence=float(score),
            ))
        return detections
