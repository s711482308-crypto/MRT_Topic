"""Exercise RTMDet's single-class image and session contracts without model weights."""

import unittest
from unittest.mock import Mock, patch

import numpy as np

from nodes.rtmdet_person.inference import detect, preprocess
from nodes.rtmdet_person.model import RTMDetPersonModel


class RTMDetPersonTests(unittest.TestCase):
    def test_bgr_normalization_and_bottom_or_right_padding(self):
        bgr = np.array([13, 71, 203], dtype=np.uint8)
        mean = [103.53, 116.28, 123.675]
        std = [57.375, 57.12, 58.395]
        for height, width, resized_h, resized_w in ((5, 7, 457, 640), (7, 5, 640, 457)):
            with self.subTest(height=height, width=width):
                frame = np.full((height, width, 3), bgr, dtype=np.uint8)
                tensor, scale = preprocess(frame)
                self.assertEqual(tensor.shape, (1, 3, 640, 640))
                self.assertEqual(tensor.dtype, np.float32)
                self.assertEqual(scale, (resized_w / width, resized_h / height))
                for y, x in ((0, 0), (resized_h - 1, resized_w - 1)):
                    np.testing.assert_allclose(tensor[0, :, y, x], (bgr - mean) / std, atol=1e-6)
                np.testing.assert_allclose(tensor[0, :, -1, -1], (114 - np.array(mean)) / std, atol=1e-6)

    def test_predict_decodes_clipped_person_boxes_and_suppresses_overlaps_across_levels(self):
        frame = np.zeros((131, 251, 3), dtype=np.uint8)
        scaled_xyxy = np.array([640 / 251, 334 / 131] * 2)
        boxes = np.zeros((1, 8400, 4), dtype=np.float32)
        scores = np.zeros((1, 8400), dtype=np.float32)
        for index, box, score in (
            (0, (-8, 10, 55, 120), .93),
            (6400, (-7, 11, 56, 121), .89),
            (6401, (70, 20, 95, 70), .29),
            (8000, (100, 30, 260, 140), .81),
        ):
            boxes[0, index] = scaled_xyxy * box
            scores[0, index] = score
        session = Mock()
        session.run.return_value = boxes, scores
        detections = detect(session, frame, .35)
        self.assertEqual([det.label for det in detections], ["person", "person"])
        np.testing.assert_allclose([det.bbox for det in detections], [(0, 10, 55, 120), (100, 30, 251, 131)])
        np.testing.assert_allclose([det.confidence for det in detections], [.93, .81])
        outputs, feed = session.run.call_args.args
        self.assertEqual(outputs, ["boxes", "scores"])
        self.assertEqual(feed["image"].shape, (1, 3, 640, 640))

    def test_only_person_labels_are_accepted_and_closed_model_does_not_reopen(self):
        model = RTMDetPersonModel("unused.onnx")
        with patch.object(model, "prepare"), patch("nodes.rtmdet_person.inference.detect") as predict:
            with self.assertRaisesRegex(ValueError, "person"):
                model.predict(None, confidence=.35, labels=["person", "knife"])
            self.assertEqual(model.predict(None, confidence=.35, labels=[]), [])
            predict.assert_not_called()
        model.close()
        model.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            model.prepare()

    def test_requested_cuda_requires_the_cuda_provider(self):
        model = RTMDetPersonModel("unused.onnx", device="cuda:1")
        with patch("onnxruntime.get_available_providers", return_value=["CPUExecutionProvider"]), \
             patch("onnxruntime.InferenceSession") as factory:
            with self.assertRaisesRegex(RuntimeError, "CUDAExecutionProvider"):
                model.prepare()
            factory.assert_not_called()
