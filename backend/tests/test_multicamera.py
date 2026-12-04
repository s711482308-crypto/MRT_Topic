"""Candidate identity behavior from unit features, without images or models."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import numpy as np

from nodes.embedding_identity.matcher import EmbeddingIdentityMatcher

FIRST, SECOND, THIRD = (1., 0., 0.), (0., 1., 0.), (0., 0., 1.)
SPACE = "model-sha256:rgb-256x128-imagenet-v1"


def observation(vectors, *, identifiers=None, marked=False):
    persons, embeddings = [], {}
    for index, vector in enumerate(vectors):
        local_id = index + 1 if identifiers is None else identifiers[index]
        persons.append(dict(id=local_id, bbox=[index * 20, 0, index * 20 + 18, 60],
                            holder=marked, marked=marked, violence=marked, confidence=.9))
        embeddings[local_id] = np.asarray(vector)
    return persons, embeddings


def match(matcher, source, vectors, timestamp=0, feature_space=SPACE, **kwargs):
    persons, embeddings = observation(vectors, **kwargs)
    return matcher.match(persons, embeddings, source, timestamp, feature_space)


class MultiCameraTests(unittest.TestCase):
    def test_model_features_associate_across_cameras_and_preserve_local_ids(self):
        matcher = EmbeddingIdentityMatcher()
        first = match(matcher, "entry", [FIRST, SECOND])
        second = match(matcher, "exit", [SECOND, FIRST], identifiers=[10, 11])
        self.assertEqual([person["id"] for person in second], [10, 11])
        self.assertEqual([person["global_id"] for person in second],
                         [first[1]["global_id"], first[0]["global_id"]])
        self.assertTrue(all(person["identity_status"] == "new" for person in first))
        self.assertTrue(all(person["identity_status"] == "candidate" for person in second))
        self.assertTrue(all(person["identity_scope"] == "group" for person in second))
        self.assertTrue(all(person["identity_similarity"] > .99 for person in second))
        self.assertTrue(all(person["identity_model_signature"] == SPACE for person in second))
        unrelated = match(matcher, "platform", [THIRD])
        self.assertNotIn(unrelated[0]["global_id"], {person["global_id"] for person in first})

    def test_local_binding_survives_feature_change_without_sharing_local_tracker_state(self):
        matcher = EmbeddingIdentityMatcher()
        first = match(matcher, "entry", [FIRST], timestamp=1)
        second = match(matcher, "entry", [SECOND], timestamp=1.1)
        self.assertEqual(second[0]["global_id"], first[0]["global_id"])
        unrelated = match(matcher, "entry", [FIRST], identifiers=[2], timestamp=1.2)
        self.assertNotEqual(unrelated[0]["global_id"], first[0]["global_id"])

    def test_active_same_camera_binding_cannot_be_claimed_by_another_person(self):
        matcher = EmbeddingIdentityMatcher()
        first = match(matcher, "entry", [FIRST])
        crossed = match(matcher, "exit", [FIRST])
        self.assertEqual(crossed[0]["global_id"], first[0]["global_id"])
        next_frame = match(matcher, "entry", [FIRST, FIRST], timestamp=.1)
        self.assertEqual(next_frame[0]["global_id"], first[0]["global_id"])
        self.assertNotEqual(next_frame[0]["global_id"], next_frame[1]["global_id"])

    def test_equal_gallery_candidates_are_ambiguous_even_at_zero_margin(self):
        matcher = EmbeddingIdentityMatcher(ambiguity_margin=0)
        first = match(matcher, "entry", [FIRST, FIRST])
        uncertain = match(matcher, "exit", [FIRST])
        self.assertEqual(uncertain[0]["identity_status"], "new")
        self.assertNotIn(uncertain[0]["global_id"], {person["global_id"] for person in first})

    def test_equal_people_competing_for_one_identity_are_not_forced_to_match(self):
        matcher = EmbeddingIdentityMatcher(ambiguity_margin=0)
        first = match(matcher, "entry", [FIRST])
        uncertain = match(matcher, "exit", [FIRST, FIRST])
        identifiers = [person["global_id"] for person in uncertain]
        self.assertEqual(len(set(identifiers)), 2)
        self.assertNotIn(first[0]["global_id"], identifiers)

    def test_bidirectional_margin_rejects_close_alternatives_and_competing_people(self):
        matcher = EmbeddingIdentityMatcher(ambiguity_margin=.05)
        near = (.99, np.sqrt(1 - .99 ** 2), 0.)
        first = match(matcher, "entry", [FIRST, near])
        uncertain = match(matcher, "exit", [FIRST])
        self.assertNotIn(uncertain[0]["global_id"], {person["global_id"] for person in first})
        other = EmbeddingIdentityMatcher(ambiguity_margin=.05)
        original = match(other, "entry", [FIRST])
        competing = match(other, "exit", [FIRST, near])
        self.assertNotIn(original[0]["global_id"], {person["global_id"] for person in competing})

    def test_invalid_features_and_missing_features_remain_unavailable(self):
        invalid = (None, [], [0., 0., 0.], [1., 1., 0.], [float("nan"), 0., 0.],
                   [float("inf"), 0., 0.], [[1., 0., 0.]], [True, False, False], ["1", "0", "0"])
        for vector in invalid:
            with self.subTest(vector=vector):
                matcher = EmbeddingIdentityMatcher()
                persons, _ = observation([FIRST])
                output = matcher.match(persons, {1: vector}, "entry", 0, SPACE)
                self.assertIsNone(output[0]["global_id"])
                self.assertEqual(output[0]["identity_status"], "unavailable")
                self.assertEqual(matcher._gallery, {})
        matcher = EmbeddingIdentityMatcher()
        persons, _ = observation([FIRST])
        self.assertIsNone(matcher.match(persons, {}, "entry", 0, SPACE)[0]["global_id"])

    def test_unit_norm_rounding_is_tolerated_and_signed_templates_stay_finite(self):
        matcher = EmbeddingIdentityMatcher(template_weight=.5)
        first = match(matcher, "entry", [(1.0001, 0., 0.)])
        self.assertIsNotNone(first[0]["global_id"])
        reverse = match(matcher, "entry", [(-1., 0., 0.)], timestamp=.1)
        self.assertEqual(reverse[0]["global_id"], first[0]["global_id"])
        template = matcher._gallery[first[0]["global_id"]].embedding
        self.assertTrue(np.isfinite(template).all())
        self.assertAlmostEqual(float(np.linalg.norm(template)), 1.)

    def test_model_signatures_isolate_galleries_and_local_bindings(self):
        matcher = EmbeddingIdentityMatcher()
        original = match(matcher, "entry", [FIRST])
        another_model = match(matcher, "exit", [FIRST], feature_space="different-model:rgb-256x128")
        self.assertNotEqual(original[0]["global_id"], another_model[0]["global_id"])
        model_changed = match(matcher, "entry", [FIRST], feature_space="different-model:rgb-256x128")
        self.assertEqual(model_changed[0]["global_id"], another_model[0]["global_id"])
        restored = match(matcher, "exit", [FIRST])
        self.assertEqual(restored[0]["global_id"], original[0]["global_id"])
        self.assertEqual(len(matcher._gallery), 2)
        self.assertEqual(len(matcher._locals), 4)

    def test_signature_dimension_is_fixed_and_inconsistent_first_batch_is_rejected(self):
        matcher = EmbeddingIdentityMatcher()
        first = match(matcher, "entry", [FIRST])
        wrong = match(matcher, "exit", [(1., 0.)])
        self.assertIsNone(wrong[0]["global_id"])
        self.assertEqual(len(matcher._gallery), 1)
        correct = match(matcher, "exit", [FIRST])
        self.assertEqual(correct[0]["global_id"], first[0]["global_id"])
        fresh = EmbeddingIdentityMatcher()
        inconsistent = match(fresh, "entry", [FIRST, (1., 0.)])
        self.assertTrue(all(person["global_id"] is None for person in inconsistent))
        self.assertEqual(fresh._gallery, {})

    def test_duplicate_and_invalid_local_ids_do_not_allocate_false_identities(self):
        matcher = EmbeddingIdentityMatcher()
        duplicate = match(matcher, "entry", [FIRST, SECOND], identifiers=[1, 1])
        self.assertIsNotNone(duplicate[0]["global_id"])
        self.assertIsNone(duplicate[1]["global_id"])
        for identifier in (True, -1, "1", None):
            with self.subTest(identifier=identifier):
                output = matcher.match([dict(id=identifier)], {identifier: FIRST}, "invalid", 0, SPACE)
                self.assertIsNone(output[0]["global_id"])

    def test_output_is_detached_and_never_transfers_alert_or_action_state(self):
        matcher = EmbeddingIdentityMatcher()
        persons, features = observation([FIRST], marked=True)
        original = deepcopy(persons)
        output = matcher.match(persons, features, "entry", 0, SPACE)
        self.assertEqual(persons, original)
        quiet = match(matcher, "exit", [FIRST])
        self.assertEqual(quiet[0]["global_id"], output[0]["global_id"])
        self.assertFalse(quiet[0]["holder"])
        self.assertFalse(quiet[0]["marked"])
        self.assertFalse(quiet[0]["violence"])

    def test_gallery_expires_and_separate_groups_do_not_share_state(self):
        matcher = EmbeddingIdentityMatcher(gallery_ttl_seconds=2, local_ttl_seconds=.5)
        first = match(matcher, "entry", [FIRST], timestamp=10)
        crossed = match(matcher, "exit", [FIRST], timestamp=11)
        self.assertEqual(crossed[0]["global_id"], first[0]["global_id"])
        expired = match(matcher, "exit", [FIRST], timestamp=14)
        self.assertNotEqual(expired[0]["global_id"], first[0]["global_id"])
        isolated = match(EmbeddingIdentityMatcher(), "exit", [FIRST])
        self.assertEqual(isolated[0]["identity_status"], "new")

    def test_out_of_order_observations_use_capture_gap_and_do_not_rewind_templates(self):
        matcher = EmbeddingIdentityMatcher(gallery_ttl_seconds=2, local_ttl_seconds=.5)
        newer = match(matcher, "entry", [FIRST], timestamp=100)
        older = match(matcher, "exit", [FIRST], timestamp=99)
        self.assertEqual(older[0]["global_id"], newer[0]["global_id"])
        self.assertEqual(matcher._gallery[newer[0]["global_id"]].last_seen, 100)
        stale = match(matcher, "another", [FIRST], timestamp=0)
        self.assertIsNone(stale[0]["global_id"])
        self.assertEqual(len(matcher._gallery), 1)
        delayed_local = match(matcher, "entry", [SECOND], timestamp=99)
        self.assertIsNone(delayed_local[0]["global_id"])
        self.assertEqual(matcher._locals[(SPACE, "entry", 1)].last_seen, 100)

    def test_capacity_protects_active_bindings_and_reclaims_retired_entries(self):
        matcher = EmbeddingIdentityMatcher(max_identities=2, local_ttl_seconds=1)
        first = match(matcher, "entry", [FIRST, SECOND])
        full = match(matcher, "exit", [THIRD], timestamp=.1)
        self.assertIsNone(full[0]["global_id"])
        reused = match(matcher, "exit", [THIRD], timestamp=2)
        self.assertIsNotNone(reused[0]["global_id"])
        self.assertNotIn(reused[0]["global_id"], {person["global_id"] for person in first})
        self.assertLessEqual(len(matcher._gallery), 2)

    def test_local_aliases_are_bounded_across_cameras_and_models(self):
        matcher = EmbeddingIdentityMatcher(max_local_tracks=2)
        first = match(matcher, "entry", [FIRST])
        second = match(matcher, "exit", [FIRST])
        self.assertEqual(first[0]["global_id"], second[0]["global_id"])
        overflow = match(matcher, "platform", [FIRST])
        self.assertIsNone(overflow[0]["global_id"])
        another_model = match(matcher, "entry", [FIRST], feature_space="another-model")
        self.assertIsNone(another_model[0]["global_id"])
        self.assertEqual(len(matcher._locals), 2)
        self.assertEqual(len(matcher._gallery), 1)

    def test_capacity_reclamation_keeps_matches_selected_in_the_same_frame(self):
        matcher = EmbeddingIdentityMatcher(max_identities=2, local_ttl_seconds=.5)
        first = match(matcher, "entry", [FIRST, SECOND])
        output = match(matcher, "exit", [THIRD, FIRST], timestamp=1)
        self.assertEqual(output[1]["global_id"], first[0]["global_id"])
        self.assertIsNotNone(output[0]["global_id"])
        self.assertNotEqual(output[0]["global_id"], output[1]["global_id"])

    def test_allocation_is_deterministic_under_person_order_permutation(self):
        first = match(EmbeddingIdentityMatcher(), "entry", [FIRST, SECOND], identifiers=[20, 10])
        reordered = match(EmbeddingIdentityMatcher(), "entry", [SECOND, FIRST], identifiers=[10, 20])
        self.assertEqual({person["id"]: person["global_id"] for person in first},
                         {person["id"]: person["global_id"] for person in reordered})

    def test_concurrent_workers_share_only_group_registry_and_close_discards_it(self):
        matcher = EmbeddingIdentityMatcher()
        with ThreadPoolExecutor(max_workers=8) as executor:
            outputs = list(executor.map(lambda index: match(matcher, f"camera-{index}", [FIRST]), range(8)))
        self.assertEqual(len({output[0]["global_id"] for output in outputs}), 1)
        self.assertEqual(len(matcher._gallery), 1)
        self.assertEqual(len(matcher._locals), 8)
        matcher.close()
        self.assertEqual(matcher._gallery, {})
        self.assertEqual(matcher._locals, {})
        self.assertIsNone(match(matcher, "entry", [FIRST])[0]["global_id"])

    def test_invalid_options_clocks_and_model_signatures_are_rejected(self):
        for options in ({"minimum_similarity": float("nan")}, {"ambiguity_margin": -1},
                        {"gallery_ttl_seconds": 0}, {"max_identities": True}, {"minimum_similarity": -2},
                        {"max_local_tracks": 0}, {"local_ttl_seconds": 31}, {"template_weight": 2}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                EmbeddingIdentityMatcher(**options)
        persons, features = observation([FIRST])
        matcher = EmbeddingIdentityMatcher()
        for timestamp in (float("nan"), float("inf"), -1, True):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                matcher.match(persons, features, "entry", timestamp, SPACE)
        for signature in (None, "", " "):
            with self.subTest(signature=signature), self.assertRaises(ValueError):
                matcher.match(persons, features, "entry", 0, signature)


if __name__ == "__main__":
    unittest.main()
