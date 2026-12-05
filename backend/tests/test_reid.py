"""Re-ID deployment contract and real shipped-model smoke checks, without downloads."""

import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
from server.nodes import FrameInput, PersonTracks

from nodes.onnx_reid.encoder import (
    OnnxReIDEncoder,
    PersonFeatureEncoder,
)

ASSETS = Path(__file__).resolve().parents[2] / "nodes" / "onnx_reid" / "resources"
MODEL = ASSETS / "reid-osnet-x0_25-msmt17.onnx"
CONFIG = ASSETS / "reid-osnet-x0_25-msmt17.json"


class _Session:
    def __init__(self, output=None):
        self.batches = []
        self.output = output

    def get_inputs(self):
        return [SimpleNamespace(name="images", shape=["batch", 3, 256, 128], type="tensor(float)")]

    def get_outputs(self):
        return [SimpleNamespace(name="embeddings", shape=["batch", 512], type="tensor(float)")]

    def run(self, names, incoming):
        batch = incoming["images"]
        self.batches.append(batch.copy())
        vectors = (self.output(batch) if self.output else
                   np.tile(np.arange(1, 513, dtype=np.float32), (len(batch), 1)))
        return [vectors]


def people(count=1):
    frame = np.full((64, count * 32, 3), (10, 20, 30), dtype=np.uint8)
    persons = [dict(id=index + 1, bbox=[index * 32, 0, (index + 1) * 32, 64]) for index in range(count)]
    return frame, persons


class ReIDTests(unittest.TestCase):
    def encoder(self, session=None, **options):
        session = session or _Session()
        factory = Mock(return_value=session)
        return OnnxReIDEncoder(MODEL, CONFIG, session_factory=factory, **options), session, factory

    def test_import_has_no_model_loading_or_torch_runtime_dependency(self):
        code = "from nodes.onnx_reid.encoder import OnnxReIDEncoder; import sys; assert 'torch' not in sys.modules; assert 'onnxruntime' not in sys.modules"
        completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10,
                                   env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_prepare_is_lazy_once_cpu_only_and_close_releases_session(self):
        encoder, _, factory = self.encoder()
        self.assertEqual(encoder.status()["state"], "unprepared")
        self.assertTrue(encoder.model_signature.startswith("onnx-reid:"))
        factory.assert_not_called()
        encoder.prepare()
        encoder.prepare()
        factory.assert_called_once()
        self.assertEqual(factory.call_args.kwargs["providers"], ["CPUExecutionProvider"])
        options = factory.call_args.kwargs["sess_options"]
        self.assertFalse(options.enable_profiling)
        self.assertEqual(options.get_session_config_entry("session.intra_op.allow_spinning"), "0")
        self.assertEqual(encoder.status()["state"], "ready")
        self.assertEqual(encoder.status()["model_signature"], encoder.model_signature)
        signature = encoder.model_signature
        encoder.close()
        self.assertEqual(encoder.status()["state"], "closed")
        self.assertIsNone(encoder._session)
        self.assertEqual(encoder.model_signature, signature)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            encoder.encode(*people())

    def test_preprocessing_is_rgb_nchw_imagenet_normalized_and_frame_is_read_only(self):
        encoder, session, _ = self.encoder()
        frame, persons = people()
        original = frame.copy()
        vectors = encoder.encode(frame, persons)
        tensor = session.batches[0]
        self.assertEqual(tensor.shape, (1, 3, 256, 128))
        self.assertEqual(tensor.dtype, np.float32)
        expected = (np.array([30, 20, 10], np.float32) / 255 - [.485, .456, .406]) / [.229, .224, .225]
        np.testing.assert_allclose(tensor[0, :, 100, 50], expected, rtol=1e-6)
        np.testing.assert_array_equal(frame, original)
        self.assertAlmostEqual(float(np.linalg.norm(vectors[1])), 1, places=6)

    def test_batch_preprocessing_matches_reference_resize_for_different_crops(self):
        encoder, session, _ = self.encoder()
        frame = np.random.default_rng(3).integers(0, 256, size=(70, 91, 3), dtype=np.uint8)
        boxes = [(3, 1, 30, 35), (35, 2, 90, 65)]
        encoder.encode(frame, [dict(id=index, bbox=box) for index, box in enumerate(boxes)])

        mean = np.array([.485, .456, .406], dtype=np.float32)
        deviation = np.array([.229, .224, .225], dtype=np.float32)
        for actual, (left, top, right, bottom) in zip(session.batches[0], boxes):
            rgb = Image.fromarray(frame[top:bottom, left:right, ::-1])
            resized = np.asarray(rgb.resize((128, 256), Image.Resampling.BILINEAR), dtype=np.float32)
            expected = (resized / np.float32(255) - mean) / deviation
            np.testing.assert_array_equal(actual, expected.transpose(2, 0, 1))
        encoder.close()

    def test_crops_are_batched_and_vectors_are_independent_normalized_arrays(self):
        encoder, session, _ = self.encoder(batch_size=2)
        vectors = encoder.encode(*people(5))
        self.assertEqual(set(vectors), {1, 2, 3, 4, 5})
        self.assertEqual([len(batch) for batch in session.batches], [2, 2, 1])
        for vector in vectors.values():
            self.assertEqual(vector.shape, (512,))
            self.assertEqual(vector.dtype, np.float32)
            self.assertAlmostEqual(float(np.linalg.norm(vector)), 1, places=6)
        vectors[1][0] = 100
        self.assertNotEqual(vectors[2][0], 100)
        encoder.close()

    def test_torso_crop_has_its_own_signature_and_respects_batch_size(self):
        model, session, _ = self.encoder()
        encoder = PersonFeatureEncoder(model, batch_size=2, torso_features=True)
        frame, persons = people(3)
        frame[:] = np.random.default_rng(8).integers(0, 256, size=frame.shape, dtype=np.uint8)
        original = frame.copy()
        source = FrameInput(frame, 0., "camera")
        result = encoder.encode_tracks(PersonTracks(source, persons))
        self.assertIs(result.frame, source)
        self.assertEqual(result.model_signature, model.model_signature + ":torso-rgb-v1")
        self.assertEqual(set(result.vectors), {1, 2, 3})
        self.assertEqual(set(result.torso_vectors), {1, 2, 3})
        self.assertEqual([len(batch) for batch in session.batches], [2, 1, 2, 1])

        crop = Image.fromarray(frame[6:45, 2:30, ::-1])
        rgb = np.asarray(crop.resize((128, 256), Image.Resampling.BILINEAR), dtype=np.float32)
        mean = np.array([.485, .456, .406], dtype=np.float32)
        deviation = np.array([.229, .224, .225], dtype=np.float32)
        expected = (rgb / np.float32(255) - mean) / deviation
        np.testing.assert_array_equal(session.batches[2][0], expected.transpose(2, 0, 1))
        np.testing.assert_array_equal(frame, original)
        self.assertNotIn(":torso-rgb-v1", model.model_signature)

        session.batches.clear()
        self.assertEqual(set(encoder.encode(frame, persons)), {1, 2, 3})
        self.assertEqual([len(batch) for batch in session.batches], [2, 1])
        model.close()

    def test_missing_torso_evidence_keeps_valid_primary_features(self):
        model, session, _ = self.encoder()
        frame, persons = people()
        source = FrameInput(frame, 0., "camera")
        tracks = PersonTracks(source, persons)
        standard = PersonFeatureEncoder(model).encode_tracks(tracks)
        self.assertEqual(standard.model_signature, model.model_signature)
        self.assertEqual(standard.torso_vectors, {})

        encoder = PersonFeatureEncoder(model, torso_features=True, minimum_crop_height=50)
        result = encoder.encode_tracks(tracks)
        self.assertEqual(set(result.vectors), {1})
        self.assertEqual(result.torso_vectors, {})
        self.assertEqual([len(batch) for batch in session.batches], [1, 1])
        model.close()

    def test_continued_tracks_skip_both_crops_and_leave_regular_tracks_available(self):
        model, session, _ = self.encoder()
        encoder = PersonFeatureEncoder(model, torso_features=True)
        frame, persons = people(3)
        frame[:, :32] = 0
        frame[:, 32:64] = 255
        persons[0].update(id=3, tracking_continuation=True)
        persons[1]["detection_recovered"] = True
        source = FrameInput(frame, 0., "camera")
        continued = encoder.encode_tracks(PersonTracks(source, persons[:2]))
        self.assertEqual((continued.vectors, continued.torso_vectors, session.batches), ({}, {}, []))
        result = encoder.encode_tracks(PersonTracks(source, persons))
        self.assertEqual((set(result.vectors), set(result.torso_vectors)), ({3}, {3}))
        self.assertEqual([len(batch) for batch in session.batches], [1, 1])
        expected = (np.array([30, 20, 10], np.float32) / 255 - [.485, .456, .406]) / [.229, .224, .225]
        for batch in session.batches:
            np.testing.assert_allclose(batch[0, :, 100, 50], expected, rtol=1e-6)
        model.close()

    def test_invalid_crops_duplicate_or_noninteger_ids_are_unavailable(self):
        encoder, _, factory = self.encoder()
        frame, _ = people()
        invalid = [dict(id=1, bbox=[0, 0, 1, 1]), dict(id=2, bbox=[50, 80, 90, 120]),
                   dict(id=3, bbox=[float("nan"), 0, 10, 10]), dict(id=4, bbox=None),
                   dict(id=5, bbox=[10, 10, 0, 0]), dict(id=True, bbox=[0, 0, 32, 64]),
                   dict(id="6", bbox=[0, 0, 32, 64]), dict(id=7, bbox=[0, 0, 32, 64]),
                   dict(id=7, bbox=[0, 0, 32, 64])]
        self.assertEqual(encoder.encode(frame, invalid), {})
        self.assertEqual(encoder.encode(None, []), {})
        factory.assert_not_called()
        valid = encoder.encode(frame, [dict(id=8, bbox=[-10, -10, 32, 64])])
        self.assertEqual(set(valid), {8})

    def test_nonfinite_and_zero_model_rows_are_not_replaced_with_fake_vectors(self):
        def output(batch):
            vectors = np.ones((len(batch), 512), dtype=np.float32)
            vectors[0] = 0
            vectors[1] = np.nan
            return vectors

        encoder, _, _ = self.encoder(_Session(output))
        self.assertEqual(set(encoder.encode(*people(3))), {3})

    def test_wrong_inference_batch_shape_is_a_model_error(self):
        encoder, _, _ = self.encoder(_Session(lambda batch: np.ones((len(batch), 3), dtype=np.float32)))
        with self.assertRaisesRegex(ValueError, "dimension"):
            encoder.encode(*people())
        self.assertEqual(encoder.status()["state"], "failed")

    def test_model_hash_and_onnx_shape_are_verified_before_becoming_ready(self):
        encoder, _, factory = self.encoder()
        contract = replace(encoder._read_contract(), sha256="0" * 64)
        with patch.object(encoder, "_read_contract", return_value=contract):
            with self.assertRaisesRegex(ValueError, "hash"):
                encoder.prepare()
        factory.assert_not_called()
        self.assertEqual(encoder.status()["state"], "failed")
        bad_session = _Session()
        bad_session.get_inputs = lambda: [SimpleNamespace(name="images", shape=[1, 3, 256, 128], type="tensor(float)")]
        encoder, _, _ = self.encoder(bad_session)
        with self.assertRaisesRegex(ValueError, "dynamic-batch"):
            encoder.prepare()
        self.assertIsNone(encoder._session)

    def test_signature_changes_when_preprocessing_or_model_weights_change(self):
        encoder, _, _ = self.encoder()
        contract = encoder._read_contract()
        original = encoder.model_signature
        for modified in (replace(contract, mean=(0.1, 0.2, 0.3)), replace(contract, sha256="a" * 64),
                         replace(contract, dimensions=128), replace(contract, height=128)):
            with self.subTest(modified=modified), patch.object(encoder, "_read_contract", return_value=modified):
                self.assertNotEqual(encoder.model_signature, original)
        other, _, _ = self.encoder(batch_size=1, intra_op_threads=1)
        self.assertEqual(other.model_signature, original)

    def test_unsupported_preprocessing_and_invalid_options_are_rejected(self):
        configuration = json.loads(CONFIG.read_text(encoding="utf-8"))
        configuration["input"]["color"] = "BGR"
        encoder, _, _ = self.encoder()
        with patch.object(Path, "read_text", return_value=json.dumps(configuration)):
            with self.assertRaisesRegex(ValueError, "preprocessing"):
                encoder.prepare()
        for options in ({"batch_size": 0}, {"intra_op_threads": True}, {"minimum_crop_pixels": -1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                OnnxReIDEncoder(MODEL, CONFIG, **options)

    def test_concurrent_calls_initialize_once_and_each_source_owns_its_session(self):
        encoder, _, factory = self.encoder()
        with ThreadPoolExecutor(max_workers=4) as executor:
            outputs = list(executor.map(lambda _: encoder.encode(*people()), range(4)))
        self.assertEqual(len(outputs), 4)
        factory.assert_called_once()
        other, _, _ = self.encoder()
        other.prepare()
        self.assertIsNot(encoder._session, other._session)
        encoder.close()
        self.assertEqual(set(other.encode(*people())), {1})
        other.close()

    def test_real_shipped_model_runs_dynamic_batches_and_crop_variants(self):
        encoder = OnnxReIDEncoder(MODEL, CONFIG, batch_size=2)
        frame = np.zeros((256, 256, 3), dtype=np.uint8)
        # Synthetic body patterns verify executable features, not person accuracy.
        frame[:96, :128] = (30, 50, 210)
        frame[96:, :128] = (200, 80, 30)
        frame[:128, 128:] = (50, 180, 80)
        frame[128:, 128:] = (20, 20, 20)
        persons = [dict(id=1, bbox=[0, 0, 128, 256]), dict(id=2, bbox=[128, 0, 256, 256]),
                   dict(id=3, bbox=[2, 2, 126, 254]), dict(id=4, bbox=[0, 0, 128, 256])]
        try:
            vectors = encoder.encode(frame, persons)
            self.assertEqual(set(vectors), {1, 2, 3, 4})
            self.assertEqual(encoder._session.get_providers(), ["CPUExecutionProvider"])
            for vector in vectors.values():
                self.assertEqual(vector.shape, (512,))
                self.assertTrue(np.isfinite(vector).all())
                self.assertAlmostEqual(float(np.linalg.norm(vector)), 1, places=5)
            np.testing.assert_allclose(vectors[1], vectors[4], rtol=1e-5, atol=1e-5)
            self.assertFalse(np.allclose(vectors[1], vectors[2], rtol=1e-3, atol=1e-3))
            self.assertTrue(np.isfinite(vectors[1] @ vectors[3]))
        finally:
            encoder.close()


if __name__ == "__main__":
    unittest.main()
