"""Re-ID node schemas, frame provenance and model/matcher separation."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from pydantic import ValidationError
from server.nodes import (
    AnalysisResult,
    EmbeddingModel,
    FrameAnalysis,
    FrameInput,
    NodeContext,
    PersonFeatures,
    PersonTracks,
)
from server.nodes.registry import NodeRegistry

ROOT = Path(__file__).resolve().parents[2]


def registry():
    return NodeRegistry(SimpleNamespace(root=ROOT, pipeline={"node_paths": [
        "nodes/onnx_reid/__init__.py", "nodes/embedding_identity/__init__.py"]}))


PROVIDERS = registry().providers
OnnxReIDNode = PROVIDERS["onnx_reid"]
OnnxReIDConfig = OnnxReIDNode.config_type
ReIDModelNode = PROVIDERS["reid_model"]
EmbeddingIdentityNode = PROVIDERS["embedding_identity"]
EmbeddingIdentityConfig = EmbeddingIdentityNode.config_type


def context(*, source_count=None):
    settings = SimpleNamespace(default_confidence=.35, device="cpu", root=ROOT)
    return NodeContext(settings, resource_root=ROOT / "nodes" / "onnx_reid" / "resources", source_count=source_count)


def observation(source="camera-a", timestamp=1, *, capture_timestamp=100, marked=False):
    frame = FrameInput(np.full((64, 32, 3), (30, 60, 180), dtype=np.uint8), timestamp, source, 1,
                       capture_timestamp, "group-a")
    person = dict(id=1, bbox=[0, 0, 32, 64], holder=marked, marked=marked, confidence=.9)
    result = AnalysisResult([person], [dict(label="knife", holder_id=1)] if marked else [],
                            "alert" if marked else "normal", timestamp,
                            events=[dict(track_id=1, kind="holder_marked")] if marked else [])
    return FrameAnalysis(frame, result), PersonFeatures(frame, {1: np.array([1., 0.])}, "model-a")


class ReIDNodeTests(unittest.TestCase):
    def test_catalog_declares_typed_ports_scope_and_strict_configuration_schema(self):
        catalog = {entry["kind"]: entry for entry in registry().catalog()}
        self.assertEqual(catalog["onnx_reid"]["scope"], "source")
        self.assertEqual(catalog["embedding_identity"]["scope"], "group")
        self.assertEqual(catalog["onnx_reid"]["input_ports"][0]["type"], "PersonTracks")
        self.assertEqual(catalog["onnx_reid"]["output_ports"][0]["type"], "PersonFeatures")
        self.assertFalse(catalog["onnx_reid"]["config_schema"]["additionalProperties"])
        for config_type, values in ((OnnxReIDConfig, {"batch_size": "2"}),
                                    (OnnxReIDConfig, {"minimum_crop_width": 0}),
                                    (OnnxReIDConfig, {"intra_op_threads": True}),
                                    (OnnxReIDConfig, {"unknown": 1}),
                                    (EmbeddingIdentityConfig, {"local_ttl_seconds": 31}),
                                    (EmbeddingIdentityConfig, {"minimum_similarity": float("nan")})):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                config_type.model_validate(values)

    def test_reid_logic_borrows_explicit_model_and_closes_only_its_crop_policy(self):
        analysis, _ = observation()
        encoder, model = Mock(), Mock(spec=EmbeddingModel)
        vector = np.ones(512, dtype=np.float32)
        vector /= np.linalg.norm(vector)
        model.model_signature = "weight-and-preprocess-hash"
        model.status.return_value = {"state": "ready"}
        tracks = PersonTracks(analysis.frame, analysis.result.persons)
        expected = PersonFeatures(analysis.frame, {1: vector}, model.model_signature, state="ready")
        encoder.encode_tracks.return_value = expected
        with patch.object(sys.modules[OnnxReIDNode.__module__], "PersonFeatureEncoder", return_value=encoder) as constructor:
            node = OnnxReIDNode(OnnxReIDConfig(batch_size=4), context())
            constructor.assert_not_called()
            node.prepare()
            output = node.execute({"tracks": tracks, "model": model})["features"]
            constructor.assert_called_once()
            self.assertEqual(constructor.call_args.kwargs["batch_size"], 4)
            self.assertIs(constructor.call_args.args[0], model)
            encoder.encode_tracks.assert_called_once_with(tracks, include_torso=True)
            self.assertIs(output, expected)
            node.close()
            encoder.close.assert_called_once()
            model.close.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                node.execute({"tracks": PersonTracks(analysis.frame, []), "model": model})

    def test_torso_inference_is_elided_only_for_a_known_single_source_job(self):
        analysis, _ = observation()
        tracks = PersonTracks(analysis.frame, analysis.result.persons)
        vector = np.asarray([1., 0.], dtype=np.float32)
        signatures = set()
        for source_count, expected_calls in ((1, 1), (2, 2), (None, 2)):
            with self.subTest(source_count=source_count):
                model = Mock(spec=EmbeddingModel)
                model.model_signature = "weight-and-preprocess-hash"
                model.status.return_value = {"state": "ready"}
                model.encode_crops.return_value = [vector]
                node = OnnxReIDNode(OnnxReIDConfig(torso_features=True), context(source_count=source_count))
                self.addCleanup(node.close)
                features = node.execute({"tracks": tracks, "model": model})["features"]
                self.assertIs(features.frame, tracks.frame)
                self.assertIs(features.vectors[1], vector)
                self.assertEqual(bool(features.torso_vectors), source_count != 1)
                self.assertEqual(model.encode_crops.call_count, expected_calls)
                signatures.add(features.model_signature)
        self.assertEqual(len(signatures), 1)

    def test_real_reid_node_uses_shipped_model_and_invalid_crop_is_unavailable(self):
        analysis, _ = observation()
        provider = ReIDModelNode(ReIDModelNode.config_type(), context())
        node = OnnxReIDNode(OnnxReIDConfig(), context())
        try:
            model = provider.execute({})["model"]
            features = node.execute({"tracks": PersonTracks(analysis.frame, analysis.result.persons), "model": model})["features"]
            self.assertEqual(features.state, "ready")
            self.assertEqual(features.vectors[1].shape, (512,))
            self.assertAlmostEqual(float(np.linalg.norm(features.vectors[1])), 1, places=6)
            self.assertTrue(features.model_signature.startswith("onnx-reid:"))
            unavailable = node.execute({"tracks": PersonTracks(analysis.frame, [dict(id=1, bbox=[0, 0, 1, 1])]), "model": model})["features"]
            self.assertEqual(unavailable.vectors, {})
            node.close()
            self.assertEqual(model.status()["state"], "ready", "Logic close may not release a borrowed model")
        finally:
            node.close()
            provider.close()
        self.assertEqual(model.status()["state"], "closed")

    def test_shared_identity_node_matches_across_sources_without_transferring_marks(self):
        node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        self.assertIsNone(node.association.matcher)
        armed, first_features = observation(marked=True)
        first = node.execute({"analysis": armed, "features": first_features})["analysis"]
        quiet, second_features = observation("camera-b", capture_timestamp=100.1)
        second = node.execute({"analysis": quiet, "features": second_features})["analysis"]
        self.assertEqual(first.result.persons[0]["global_id"], second.result.persons[0]["global_id"])
        self.assertEqual(second.result.persons[0]["identity_status"], "candidate")
        self.assertEqual(first.result.objects[0]["holder_global_id"], first.result.persons[0]["global_id"])
        self.assertEqual(first.result.events[0]["global_id"], first.result.persons[0]["global_id"])
        self.assertEqual(second.result.alert_level, "normal")
        self.assertFalse(second.result.persons[0]["marked"])
        self.assertEqual(second.result.events, [])
        self.assertNotIn("global_id", armed.result.persons[0])
        self.assertNotIn("holder_global_id", armed.result.objects[0])
        self.assertIs(second.frame, quiet.frame)
        node.close()
        self.assertTrue(node.association.closed)
        self.assertEqual(node.association.matcher._gallery, {})
        self.assertEqual(node.association.matcher._locals, {})
        with self.assertRaisesRegex(RuntimeError, "closed"):
            node.prepare()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            node.execute({"analysis": quiet, "features": second_features})

    def test_failed_or_missing_features_never_fall_back_to_pixels_or_local_identity(self):
        for state in ("failed", "unprepared", "closed"):
            node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
            analysis, features = observation(marked=True)
            output = node.execute({"analysis": analysis, "features": replace(features, state=state)})["analysis"]
            self.assertIsNone(output.result.persons[0]["global_id"])
            self.assertEqual(output.result.persons[0]["identity_status"], "unavailable")
            self.assertIsNone(output.result.objects[0]["holder_global_id"])
            self.assertEqual(node.association.matcher._gallery, {})
            node.close()
        node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        analysis, features = observation()
        output = node.execute({"analysis": analysis, "features": replace(features, vectors={})})["analysis"]
        self.assertIsNone(output.result.persons[0]["global_id"])
        node.close()

    def test_mismatched_frame_keys_or_analysis_timestamp_fail_before_gallery_mutation(self):
        analysis, features = observation()
        for changed in (replace(features.frame, source_id="other"), replace(features.frame, index=2),
                        replace(features.frame, timestamp=2), replace(features.frame, capture_timestamp=101),
                        replace(features.frame, group_id="other")):
            node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "same source frame"):
                node.execute({"analysis": analysis, "features": replace(features, frame=changed)})
            self.assertIsNone(node.association.matcher)
            node.close()
        node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        with self.assertRaisesRegex(ValueError, "timestamp"):
            node.execute({"analysis": replace(analysis, result=replace(analysis.result, timestamp=2)), "features": features})
        self.assertIsNone(node.association.matcher)
        node.close()

    def test_association_rejects_mismatched_inputs_before_existing_gallery_mutation(self):
        node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        association = node.association
        analysis, features = observation()
        association.associate(analysis, features)
        matcher = association.matcher
        watermark, next_id = matcher._watermark, matcher._next_id
        vectors = {key: identity.embedding.copy() for key, identity in matcher._gallery.items()}
        try:
            with patch.object(matcher, "match", wraps=matcher.match) as match:
                with self.assertRaisesRegex(ValueError, "same source frame"):
                    association.associate(analysis, replace(features, frame=replace(features.frame, capture_timestamp=1000)))
                with self.assertRaisesRegex(ValueError, "timestamp"):
                    association.associate(replace(analysis, result=replace(analysis.result, timestamp=2)), features)
                match.assert_not_called()
            self.assertEqual(matcher._watermark, watermark)
            self.assertEqual(matcher._next_id, next_id)
            self.assertEqual(set(matcher._gallery), set(vectors))
            for key, vector in vectors.items():
                np.testing.assert_array_equal(matcher._gallery[key].embedding, vector)
        finally:
            node.close()

    def test_independent_associations_isolate_gallery_and_keep_source_local_bindings_separate(self):
        first_node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        second_node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        first, second = first_node.association, second_node.association
        analysis, features = observation()
        try:
            first.associate(analysis, features)
            second.associate(analysis, features)
            other_analysis, other_features = observation("camera-b", capture_timestamp=100.1)
            first.associate(other_analysis, other_features)
            self.assertIsNot(first.matcher, second.matcher)
            self.assertEqual({key[1] for key in first.matcher._locals}, {"camera-a", "camera-b"})
            self.assertEqual({key[1] for key in second.matcher._locals}, {"camera-a"})
            first.close()
            self.assertEqual(first.matcher._gallery, {})
            self.assertEqual(first.matcher._locals, {})
            self.assertFalse(second.closed)
            self.assertTrue(second.matcher._gallery)
            output = second.associate(other_analysis, other_features)
            self.assertEqual(output.result.persons[0]["identity_status"], "candidate")
        finally:
            first_node.close()
            second_node.close()

    def test_observation_clock_and_model_signature_are_used_for_matching(self):
        node = EmbeddingIdentityNode(EmbeddingIdentityConfig(), context())
        analysis, features = observation(timestamp=0, capture_timestamp=100)
        first = node.execute({"analysis": analysis, "features": features})["analysis"]
        second_analysis, second_features = observation("camera-b", timestamp=20, capture_timestamp=100.1)
        second = node.execute({"analysis": second_analysis, "features": second_features})["analysis"]
        self.assertEqual(first.result.persons[0]["global_id"], second.result.persons[0]["global_id"])
        third_analysis, third_features = observation("camera-c", capture_timestamp=100.2)
        third = node.execute({"analysis": third_analysis, "features": replace(third_features, model_signature="model-b")})["analysis"]
        self.assertNotEqual(first.result.persons[0]["global_id"], third.result.persons[0]["global_id"])
        node.close()


if __name__ == "__main__":
    unittest.main()
