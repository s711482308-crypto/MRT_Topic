"""YOLO weights, tensor deployment and hardware ownership, without motion state."""

from math import isfinite
from pathlib import Path
from threading import RLock

from server.nodes import DetectionModel
from server.types.contracts import Detection
from server.utils.geometry import area


class YoloModel(DetectionModel):
    def __init__(self, path, image_size=640, device="cpu", torch_threads=4, model_factory=None):
        self.model_path = Path(path)
        self.image_size, self.device, self.torch_threads = image_size, device, torch_threads
        self._factory = model_factory
        self._model = None
        self._closed = False
        self._prepared = False
        self._lock = RLock()

    def _load(self):
        if self._closed:
            raise RuntimeError("YOLO model is closed")
        if self._model is None:
            if not self.model_path.is_file():
                raise FileNotFoundError(f"YOLO model not found: {self.model_path}")
            if self._factory is None:
                from ultralytics import YOLO
                self._model = YOLO(str(self.model_path))
            else:
                self._model = self._factory(str(self.model_path))
        return self._model

    def prepare(self):
        # Predictor initialization happens once, before source observations.
        import numpy as np
        with self._lock:
            if self._closed:
                raise RuntimeError("YOLO model is closed")
            if not self._prepared:
                self.predict(np.zeros((self.image_size, self.image_size, 3), dtype=np.uint8), confidence=.35, labels=None)
                self._prepared = True

    def predict(self, frame, *, confidence, labels):
        with self._lock:
            model = self._load()
            names = model.names
            entries = names.items() if isinstance(names, dict) else enumerate(names)
            available = {int(index): str(label).strip().lower() for index, label in entries}
            requested = None if labels is None else frozenset(labels)
            if requested is not None:
                missing = requested.difference(available.values())
                if missing:
                    raise ValueError("Configured YOLO labels are not supported by the model: " + ", ".join(sorted(missing)))
            predictions = model.predict(source=frame, conf=confidence, imgsz=self.image_size, device=self.device,
                classes=None if requested is None else [index for index, label in available.items() if label in requested],
                verbose=False, save=False, save_txt=False, save_crop=False, show=False)
            if self._factory is None:
                import torch
                if torch.get_num_threads() != self.torch_threads:
                    torch.set_num_threads(self.torch_threads)
            values = decode_predictions(predictions[0]) if predictions else []
            return values if requested is None else [value for value in values if value.label in requested]

    def close(self):
        with self._lock:
            self._closed = True
            self._model = None


def decode_predictions(result) -> list[Detection]:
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
