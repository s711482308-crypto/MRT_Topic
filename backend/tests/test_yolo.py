"""Verify model loading and prediction conversion without loading ML weights."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.types.components import BaseDetector

from nodes.yolo_detection.detector import YoloDetector
from nodes.yolo_detection.model import YoloModel


class _Tensor:
    def __init__(self, values):
        self.values = values

    def cpu(self):
        return self

    def tolist(self):
        return self.values


class _Model:
    # Deliberately non-COCO indices: class selection must use actual labels.
    names = {19: "person", 7: "knife", 3: "scissors", 1: "bicycle"}

    def __init__(self, detections):
        self.detections = detections
        self.calls = []

    def predict(self, **kwargs):
        self.calls.append(kwargs)
        return [SimpleNamespace(
            names=self.names,
            boxes=SimpleNamespace(
                xyxy=_Tensor([row[1] for row in self.detections]),
                cls=_Tensor([row[0] for row in self.detections]),
                conf=_Tensor([row[2] for row in self.detections]),
            ),
        )]


class YoloTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.model_path = Path(self.temp.name) / "model.pt"
        self.model_path.write_text("stub model", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_lazy_model_load_and_label_based_prediction_filter(self):
        model = _Model([(19, (0, 0, 20, 40), 0.9), (7, (2, 3, 5, 10), 0.8)])
        created = []

        def factory(path):
            created.append(path)
            return model

        detector = YoloDetector(self.model_path, confidence=0.45, image_size=320,
                                labels=["person", "knife", "scissors"],
                                model_factory=factory)
        self.assertIsInstance(detector, BaseDetector)
        self.assertEqual(created, [])
        result = detector.detect(None)
        self.assertEqual([item.label for item in result], ["person", "knife"])
        self.assertEqual(result[0].bbox, (0.0, 0.0, 20.0, 40.0))
        self.assertAlmostEqual(result[1].confidence, 0.8)
        self.assertEqual(set(model.calls[0]["classes"]), {19, 7, 3})
        self.assertEqual(model.calls[0]["conf"], 0.45)
        self.assertEqual(model.calls[0]["imgsz"], 320)
        for option in ("save", "save_txt", "save_crop", "show"):
            self.assertIs(model.calls[0][option], False)
        detector.detect(None)
        self.assertEqual(created, [str(self.model_path)])

    def test_predictor_device_setup_cannot_override_configured_cpu_thread_budget(self):
        threads = [6]
        torch = SimpleNamespace(get_num_threads=lambda: threads[0],
                                set_num_threads=lambda count: threads.__setitem__(0, count))

        class DeviceSelectingModel(_Model):
            def predict(self, **kwargs):
                threads[0] = 8
                return super().predict(**kwargs)

        model = DeviceSelectingModel([(19, (0, 0, 20, 40), 0.9)])
        with patch.dict("sys.modules", {"torch": torch, "ultralytics": SimpleNamespace(YOLO=lambda path: model)}):
            detector = YoloDetector(self.model_path, labels=["person"], torch_threads=4)
            detector.prepare()
            self.assertEqual(threads[0], 4)
            detector.detect(None)
            self.assertEqual(threads[0], 4)

    def test_invalid_boxes_scores_and_unrequested_classes_are_discarded(self):
        model = _Model([
            (1, (10, 10, 20, 20), 0.8),
            (19, (10, 10, 0, 20), 0.8),
            (19, (0, 0, float("nan"), 20), 0.8),
            (7, (0, 0, 10, 20), float("inf")),
        ])
        detector = YoloDetector(self.model_path, labels=["person", "knife"],
                                model_factory=lambda path: model)
        self.assertEqual(detector.detect(None), [])

    def test_custom_labels_work_without_person_or_weapon_classes(self):
        model = _Model([(42, (0, 0, 20, 20), 0.9), (6, (1, 1, 5, 5), 0.8)])
        model.names = {42: "helmet", 6: "bicycle"}
        detector = YoloDetector(self.model_path, labels=["helmet"],
                                model_factory=lambda path: model)
        result = detector.detect(None)
        self.assertEqual([item.label for item in result], ["helmet"])
        self.assertEqual(model.calls[0]["classes"], [42])

    def test_any_unsupported_configured_label_is_rejected_before_prediction(self):
        model = _Model([])
        model.names = {7: "knife"}
        detector = YoloDetector(self.model_path, labels=["knife", "helmet"],
                                model_factory=lambda path: model)
        with self.assertRaisesRegex(ValueError, "not supported by the model: helmet"):
            detector.detect(None)
        self.assertEqual(model.calls, [])

    def test_configured_labels_are_normalized_and_deduplicated(self):
        model = _Model([(1, (0, 0, 20, 20), 0.9)])
        detector = YoloDetector(self.model_path, labels=[" Bicycle ", "bicycle"],
                                model_factory=lambda path: model)
        self.assertEqual([item.label for item in detector.detect(None)], ["bicycle"])
        self.assertEqual(model.calls[0]["classes"], [1])

    def test_empty_or_invalid_label_configuration_is_rejected(self):
        for labels in ([], [""], [" "], "person", [None]):
            with self.subTest(labels=labels), self.assertRaisesRegex(ValueError, "non-empty sequence"):
                YoloDetector(self.model_path, labels=labels)

    def test_two_detection_policies_borrow_one_model_without_crossing_options_or_ownership(self):
        model = _Model([(19, (0, 0, 20, 40), .9), (7, (2, 3, 5, 10), .8)])
        created = []
        resource = YoloModel(self.model_path, model_factory=lambda path: created.append(path) or model)
        first = YoloDetector(confidence=.2, labels=["person"], model=resource)
        second = YoloDetector(confidence=.8, labels=["knife"], model=resource)
        try:
            self.assertEqual([value.label for value in first.detect(None)], ["person"])
            self.assertEqual([value.label for value in second.detect(None)], ["knife"])
            self.assertEqual([(row["conf"], row["classes"]) for row in model.calls], [(.2, [19]), (.8, [7])])
            first.close()
            self.assertEqual([value.label for value in second.detect(None)], ["knife"])
            self.assertEqual(created, [str(self.model_path)])
            second.close()
            self.assertIs(resource._model, model)
        finally:
            resource.close()
        self.assertIsNone(resource._model)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            second.detect(None)

    def test_missing_model_never_invokes_model_loader(self):
        created = []
        detector = YoloDetector(self.model_path.with_name("missing.pt"),
                                labels=["person"],
                                model_factory=lambda path: created.append(path))
        with self.assertRaises(FileNotFoundError):
            detector.detect(None)
        self.assertEqual(created, [])


if __name__ == "__main__":
    unittest.main()
