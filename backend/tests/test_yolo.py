"""Verify model loading and prediction conversion without loading ML weights."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from pydantic import ValidationError
from server.nodes import DetectionModel
from server.types.components import BaseDetector
from server.types.contracts import Detection

from nodes.object_detection.config import ObjectDetectionConfig
from nodes.object_detection.detector import ObjectDetector
from nodes.object_detection.fall_recovery import FallenPersonRecovery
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

        resource = YoloModel(self.model_path, image_size=320, model_factory=factory)
        detector = ObjectDetector(resource, confidence=0.45, labels=["person", "knife", "scissors"])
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

    def test_predictor_setup_keeps_one_process_thread_budget_between_models(self):
        threads = [6]
        torch = SimpleNamespace(get_num_threads=lambda: threads[0],
                                set_num_threads=Mock(side_effect=lambda count: threads.__setitem__(0, count)))

        class DeviceSelectingModel(_Model):
            def predict(self, **kwargs):
                if not self.calls:
                    threads[0] = 8
                return super().predict(**kwargs)

        def factory(path):
            return DeviceSelectingModel([(19, (0, 0, 20, 40), 0.9)])

        with patch.dict("sys.modules", {"torch": torch, "ultralytics": SimpleNamespace(YOLO=factory)}):
            models = [YoloModel(self.model_path) for _ in range(2)]
            for model in models:
                model.prepare()
                self.assertEqual(threads[0], 4)
            self.assertTrue(all(call.args == (4,) for call in torch.set_num_threads.call_args_list))
            torch.set_num_threads.reset_mock()
            for model in models:
                model.predict(None, confidence=.3, labels=["person"])
            torch.set_num_threads.assert_not_called()

    def test_same_size_pose_crops_run_as_an_ordered_pytorch_batch(self):
        first, second = (_Model([(19, (1, 0, 20, 40), .9)]), _Model([(19, (2, 0, 20, 40), .8)]))
        first_rows = first.predict()
        second_rows = second.predict()
        predictor = SimpleNamespace(names=first.names, predict=Mock(return_value=[*first_rows, *second_rows]))
        torch = SimpleNamespace(get_num_threads=lambda: 4)
        frames = (np.zeros((64, 32, 3)), np.ones((64, 32, 3)))
        with patch.dict("sys.modules", {"torch": torch, "ultralytics": SimpleNamespace(YOLO=lambda path: predictor)}):
            model = YoloModel(self.model_path)
            output = model.predict_batch(frames, confidence=.3, labels=("person",))
        self.assertEqual([row[0].bbox[0] for row in output], [1., 2.])
        predictor.predict.assert_called_once()
        batch = predictor.predict.call_args.kwargs["source"]
        self.assertIs(batch[0], frames[0])
        self.assertIs(batch[1], frames[1])

    def test_pose_predictions_publish_person_boxes_without_keypoints(self):
        class PoseModel(_Model):
            names = {0: "person"}

            def predict(self, **kwargs):
                predictions = super().predict(**kwargs)
                predictions[0].keypoints = SimpleNamespace(data=_Tensor([[[3, 4, .9], [6, 7, .8]]]))
                return predictions

        model = PoseModel([(0, (0, 0, 20, 40), .9)])
        resource = YoloModel(self.model_path, model_factory=lambda path: model)
        result = resource.predict(None, confidence=.3, labels=["person"])
        self.assertEqual(result, [Detection("person", (0., 0., 20., 40.), .9)])
        self.assertFalse(hasattr(result[0], "keypoints"))
        self.assertEqual(model.calls[0]["classes"], [0])

    def test_fallen_person_recovery_maps_a_current_pose_box_back_to_the_source(self):
        first = Detection("person", (59, 14, 105, 79), .9)
        person = Detection("person", (59, 20, 105, 80), .9)
        descending = Detection("person", (60, 27, 108, 81), .8)
        model = Mock(spec=DetectionModel)
        model.predict.side_effect = [[first], [person], [descending], [],
                                     [Detection("person", (44, 7, 77, 56), .48)], [], []]
        model.predict_batch.side_effect = lambda frames, **options: DetectionModel.predict_batch(model, frames, **options)
        detector = ObjectDetector(model, labels=["person"])
        recovery = FallenPersonRecovery(detector)
        frame = np.zeros((140, 180, 3), dtype=np.uint8)
        self.assertEqual(recovery.detect_at(frame, 0.), [first])
        self.assertEqual(recovery.detect_at(frame, .07), [person])
        self.assertEqual(recovery.detect_at(frame, .14), [descending])
        self.assertEqual(recovery.detect_at(frame, .21),
                         [Detection("person", (64, 59, 113, 92), .48, recovered=True)])
        self.assertEqual(recovery.detect_at(frame, .56), [])
        model.predict_batch.assert_called_once()
        self.assertEqual(model.predict.call_count, 7)

    def test_fallen_person_recovery_does_not_search_after_a_single_downward_step(self):
        detector = Mock(labels=("person",))
        first = Detection("person", (59, 20, 105, 80), .9)
        descending = Detection("person", (60, 27, 108, 81), .8)
        detector.detect.side_effect = [[first], [descending], []]
        recovery = FallenPersonRecovery(detector)
        frame = np.zeros((140, 180, 3), dtype=np.uint8)
        recovery.detect_at(frame, 0.)
        recovery.detect_at(frame, .07)
        self.assertEqual(recovery.detect_at(frame, .14), [])
        detector.detect_batch.assert_not_called()

    def test_invalid_boxes_scores_and_unrequested_classes_are_discarded(self):
        model = _Model([
            (1, (10, 10, 20, 20), 0.8),
            (19, (10, 10, 0, 20), 0.8),
            (19, (0, 0, float("nan"), 20), 0.8),
            (7, (0, 0, 10, 20), float("inf")),
        ])
        resource = YoloModel(self.model_path, model_factory=lambda path: model)
        self.assertEqual(resource.predict(None, confidence=.3, labels=["person", "knife"]), [])

    def test_custom_labels_work_without_person_or_weapon_classes(self):
        model = _Model([(42, (0, 0, 20, 20), 0.9), (6, (1, 1, 5, 5), 0.8)])
        model.names = {42: "helmet", 6: "bicycle"}
        resource = YoloModel(self.model_path, model_factory=lambda path: model)
        result = resource.predict(None, confidence=.3, labels=["helmet"])
        self.assertEqual([item.label for item in result], ["helmet"])
        self.assertEqual(model.calls[0]["classes"], [42])

    def test_any_unsupported_configured_label_is_rejected_before_prediction(self):
        model = _Model([])
        model.names = {7: "knife"}
        resource = YoloModel(self.model_path, model_factory=lambda path: model)
        with self.assertRaisesRegex(ValueError, "not supported by the model: helmet"):
            resource.predict(None, confidence=.3, labels=["knife", "helmet"])
        self.assertEqual(model.calls, [])

    def test_configured_labels_are_normalized_and_deduplicated(self):
        model = _Model([(1, (0, 0, 20, 20), 0.9)])
        resource = YoloModel(self.model_path, model_factory=lambda path: model)
        config = ObjectDetectionConfig(labels=[" Bicycle ", "bicycle"])
        detector = ObjectDetector(resource, labels=config.labels)
        self.assertEqual([item.label for item in detector.detect(None)], ["bicycle"])
        self.assertEqual(config.labels, ["bicycle"])
        self.assertEqual(model.calls[0]["classes"], [1])

    def test_empty_or_invalid_label_configuration_is_rejected(self):
        for labels in ([], [""], [" "], "person", [None]):
            with self.subTest(labels=labels), self.assertRaisesRegex(ValidationError, "labels"):
                ObjectDetectionConfig(labels=labels)

    def test_two_detection_policies_borrow_one_model_without_crossing_options_or_ownership(self):
        model = _Model([(19, (0, 0, 20, 40), .9), (7, (2, 3, 5, 10), .8)])
        created = []
        resource = YoloModel(self.model_path, model_factory=lambda path: created.append(path) or model)
        first = ObjectDetector(resource, confidence=.2, labels=["person"])
        second = ObjectDetector(resource, confidence=.8, labels=["knife"])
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
        resource = YoloModel(self.model_path.with_name("missing.pt"),
                             model_factory=lambda path: created.append(path))
        with self.assertRaises(FileNotFoundError):
            resource.predict(None, confidence=.3, labels=["person"])
        self.assertEqual(created, [])


if __name__ == "__main__":
    unittest.main()
