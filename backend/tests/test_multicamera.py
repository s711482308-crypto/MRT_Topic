"""Candidate identity behavior from unit features, without images or models."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import numpy as np
from server.components.runtime import SourceProgress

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


def match_with_torso(matcher, source, vectors, torso_vectors, timestamp=0, **kwargs):
    persons, embeddings = observation(vectors, **kwargs)
    torso_embeddings = {person["id"]: np.asarray(vector)
                        for person, vector in zip(persons, torso_vectors) if vector is not None}
    return matcher.match(persons, embeddings, source, timestamp, SPACE, torso_embeddings=torso_embeddings)


class MultiCameraTests(unittest.TestCase):
    def test_fast_empty_source_cannot_expire_a_slower_sources_continuous_track(self):
        def ids(fast_time):
            matcher = EmbeddingIdentityMatcher(source_progress=SourceProgress(["fast", "slow"]))
            match(matcher, "fast", [], timestamp=fast_time)
            return [match(matcher, "slow", [FIRST], timestamp=t)[0]["global_id"] for t in (0, .1, .2)]

        for t in (0, 5, 35):
            self.assertEqual(ids(t), [1, 1, 1])

    def test_slow_source_can_match_retired_fast_observations_in_its_time_window(self):
        clocks = SourceProgress(["fast", "slow"])
        matcher = EmbeddingIdentityMatcher(source_progress=clocks)
        first, = match(matcher, "fast", [FIRST], timestamp=0)
        match(matcher, "fast", [], timestamp=40)
        clocks.finish("fast")
        older, = match(matcher, "slow", [FIRST], timestamp=.5)
        self.assertEqual(older["global_id"], first["global_id"])
        match(matcher, "slow", [], timestamp=40)
        self.assertFalse(matcher._locals)
        self.assertFalse(matcher._gallery)

    def test_stalled_source_does_not_block_processing_or_unbound_gallery_growth(self):
        clocks = SourceProgress(["active", "paused"])
        matcher = EmbeddingIdentityMatcher(source_progress=clocks, max_identities=2, max_local_tracks=2)
        paused, = match(matcher, "paused", [SECOND], timestamp=0)
        for t in range(1, 301, 3):
            person, = match(matcher, "active", [FIRST], timestamp=t, identifiers=[t])
            self.assertIsNotNone(person["global_id"])
            self.assertLessEqual(len(matcher._gallery), 2)
            self.assertLessEqual(len(matcher._locals), 2)
        resumed, = match(matcher, "paused", [SECOND], timestamp=.1)
        self.assertEqual(resumed["global_id"], paused["global_id"])
        clocks.finish("paused")
        match(matcher, "active", [], timestamp=400)
        self.assertFalse(matcher._gallery)

    def test_finite_group_rejects_fully_expired_observations_from_the_same_source(self):
        matcher = EmbeddingIdentityMatcher(source_progress=SourceProgress(["one"]))
        first, = match(matcher, "one", [FIRST], timestamp=100)
        stale, = match(matcher, "one", [FIRST], timestamp=0)
        self.assertIsNone(stale["global_id"])
        current, = match(matcher, "one", [FIRST], timestamp=100.1)
        self.assertEqual(first["global_id"], current["global_id"])

    def test_continued_box_only_displays_a_live_same_camera_binding_without_updating_it(self):
        for flag in ("detection_recovered", "tracking_continuation"):
            with self.subTest(flag=flag):
                matcher = EmbeddingIdentityMatcher(local_ttl_seconds=.5, gallery_ttl_seconds=.7)
                original, = match_with_torso(matcher, "entry", [FIRST], [THIRD])
                people, features = observation([SECOND])
                people[0][flag] = True
                local, = matcher.match(people, features, "entry", .2, SPACE, torso_embeddings=features)
                stranger, = matcher.match(people, features, "exit", .3, SPACE)
                expired, = matcher.match(people, features, "entry", .6, SPACE)
                self.assertEqual(local["global_id"], original["global_id"])
                self.assertIsNone(stranger["global_id"])
                self.assertIsNone(expired["global_id"])
                identity = matcher._gallery[original["global_id"]]
                self.assertEqual((identity.last_seen, identity.track_samples, identity.torso_samples), (0, 1, 1))
                np.testing.assert_array_equal(identity.embedding, FIRST)
                np.testing.assert_array_equal(identity.torso_mean, THIRD)
                match(matcher, "entry", [], timestamp=.75)
                self.assertFalse(matcher._gallery)

    def test_regular_update_precedes_continuation_even_when_local_id_is_duplicated(self):
        for weak_first in (False, True):
            with self.subTest(weak_first=weak_first):
                matcher = EmbeddingIdentityMatcher()
                original, = match(matcher, "entry", [FIRST])
                people, features = observation([SECOND, SECOND], identifiers=[1, 1])
                weak = 0 if weak_first else 1
                people[weak]["tracking_continuation"] = True
                result = matcher.match(people, features, "entry", .2, SPACE)
                self.assertIsNone(result[weak]["global_id"])
                self.assertEqual(result[1 - weak]["global_id"], original["global_id"])
                self.assertEqual(matcher._gallery[original["global_id"]].last_seen, .2)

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

    def test_provisional_ids_can_merge_when_later_frames_support_a_match(self):
        matcher = EmbeddingIdentityMatcher()
        entry, = match(matcher, "entry", [FIRST], identifiers=[10])
        exit_, = match(matcher, "exit", [SECOND], identifiers=[20])
        self.assertNotEqual(entry["global_id"], exit_["global_id"])
        self.assertEqual((entry["identity_status"], exit_["identity_status"]), ("new", "new"))

        for index in range(1, 21):
            timestamp = index / 10
            match(matcher, "entry", [FIRST], timestamp, identifiers=[10])
            latest_exit, = match(matcher, "exit", [FIRST], timestamp, identifiers=[20])

        latest_entry, = match(matcher, "entry", [FIRST], 2.1, identifiers=[10])
        self.assertEqual((latest_entry["id"], latest_exit["id"]), (10, 20))
        self.assertEqual(latest_entry["global_id"], latest_exit["global_id"])
        self.assertEqual((latest_entry["identity_status"], latest_exit["identity_status"]), ("candidate", "candidate"))
        self.assertEqual(set(matcher._gallery), {latest_entry["global_id"]})

    def test_independent_track_templates_can_agree_when_individual_frames_do_not(self):
        matcher = EmbeddingIdentityMatcher()
        first_view = [(0.8, 0.6, 0.), (0.8, -0.6, 0.)]
        second_view = [(0.8, 0., 0.6), (0.8, 0., -0.6)]
        self.assertTrue(all(np.dot(first, second) < matcher.minimum_similarity
                            for first in first_view for second in second_view))
        for index in range(4):
            match(matcher, "entry", [first_view[index % 2]], timestamp=index / 10)
            match(matcher, "exit", [second_view[index % 2]], timestamp=index / 10)
        entry, = match(matcher, "entry", [first_view[0]], timestamp=.4)
        exit_, = match(matcher, "exit", [second_view[0]], timestamp=.4)
        self.assertEqual(entry["global_id"], exit_["global_id"])
        self.assertEqual((entry["identity_status"], exit_["identity_status"]), ("candidate", "candidate"))

    def test_duplicate_source_timestamp_does_not_confirm_a_proposal(self):
        matcher = EmbeddingIdentityMatcher()
        entry, = match(matcher, "entry", [FIRST])
        match(matcher, "entry", [FIRST], timestamp=.05)
        provisional, = match(matcher, "exit", [(0.8, 0.6, 0.)])
        self.assertNotEqual(entry["global_id"], provisional["global_id"])
        for _ in range(5):
            same_frame, = match(matcher, "exit", [FIRST], timestamp=.1)
            self.assertEqual(same_frame["global_id"], provisional["global_id"])
        later, = match(matcher, "exit", [FIRST], timestamp=.2)
        self.assertEqual(later["global_id"], entry["global_id"])

    def test_fresh_gallery_alternative_still_blocks_ambiguous_provisional_reassignment(self):
        matcher = EmbeddingIdentityMatcher()
        match(matcher, "entry", [FIRST])
        provisional, = match(matcher, "exit", [(0.8, 0.6, 0.)])
        near = (.999, np.sqrt(1 - .999 ** 2), 0.)
        match(matcher, "entry", [FIRST, near], timestamp=.05)
        for timestamp in (.1, .2, .3):
            uncertain, = match(matcher, "exit", [FIRST], timestamp=timestamp)
            self.assertEqual(uncertain["global_id"], provisional["global_id"])
            self.assertEqual(uncertain["identity_status"], "new")

    def test_provisional_and_fresh_tracks_compete_against_the_same_reference(self):
        matcher = EmbeddingIdentityMatcher(template_weight=1)
        entry, = match(matcher, "entry", [FIRST])
        provisional, = match(matcher, "exit", [(0.8, 0.6, 0.)])
        for index in range(1, 10):
            match(matcher, "entry", [FIRST], timestamp=index / 10)
        match(matcher, "entry", [SECOND], timestamp=1.)
        next_exit, = match(matcher, "exit", [FIRST], timestamp=1.1)
        self.assertEqual(next_exit["global_id"], provisional["global_id"])
        competing = match(matcher, "exit", [FIRST, FIRST], timestamp=1.2)
        self.assertEqual(competing[0]["global_id"], provisional["global_id"])
        self.assertTrue(all(person["global_id"] != entry["global_id"] for person in competing))

    def test_torso_confirms_the_same_provisional_match_after_two_observations(self):
        matcher = EmbeddingIdentityMatcher()
        near = (.85, np.sqrt(1 - .85 ** 2), 0.)
        entry, = match_with_torso(matcher, "entry", [FIRST], [THIRD])
        match_with_torso(matcher, "entry", [FIRST], [THIRD], .05)
        provisional, = match_with_torso(matcher, "exit", [near], [THIRD], identifiers=[9])
        first_proposal, = match_with_torso(matcher, "exit", [near], [THIRD], .1, identifiers=[9])
        duplicate, = match_with_torso(matcher, "exit", [near], [THIRD], .1, identifiers=[9])
        confirmed, = match_with_torso(matcher, "exit", [near], [THIRD], .2, identifiers=[9])

        self.assertNotEqual(provisional["global_id"], entry["global_id"])
        self.assertEqual(first_proposal["global_id"], provisional["global_id"])
        self.assertEqual(duplicate["global_id"], provisional["global_id"])
        self.assertEqual(confirmed["global_id"], entry["global_id"])
        self.assertEqual(confirmed["identity_status"], "candidate")
        self.assertEqual(confirmed["id"], 9)

    def test_identical_torso_cannot_reassign_a_track_with_unrelated_rgb(self):
        matcher = EmbeddingIdentityMatcher()
        entry, = match_with_torso(matcher, "entry", [FIRST], [THIRD])
        match_with_torso(matcher, "entry", [FIRST], [THIRD], .05)
        provisional, = match_with_torso(matcher, "exit", [SECOND], [THIRD])
        self.assertNotEqual(provisional["global_id"], entry["global_id"])
        for timestamp in (.1, .2, .3):
            observed, = match_with_torso(matcher, "exit", [SECOND], [THIRD], timestamp)
            self.assertEqual(observed["global_id"], provisional["global_id"])
            self.assertEqual(observed["identity_status"], "new")

    def test_torso_and_rgb_must_rank_the_same_identity_first(self):
        matcher = EmbeddingIdentityMatcher()
        near = (.85, np.sqrt(1 - .85 ** 2), 0.)
        match_with_torso(matcher, "entry", [FIRST, SECOND], [FIRST, THIRD])
        match_with_torso(matcher, "entry", [FIRST, SECOND], [FIRST, THIRD], .05)
        provisional, = match_with_torso(matcher, "exit", [near], [THIRD])
        for timestamp in (.1, .2, .3):
            observed, = match_with_torso(matcher, "exit", [near], [THIRD], timestamp)
            self.assertEqual(observed["global_id"], provisional["global_id"])
            self.assertEqual(observed["identity_status"], "new")

    def test_torso_fallback_requires_a_clearer_margin_than_direct_body_matching(self):
        near_body = (.85, np.sqrt(1 - .85 ** 2), 0.)
        for similar_torso, should_merge in ((.94, False), (.93, True)):
            with self.subTest(other_torso_similarity=similar_torso):
                matcher = EmbeddingIdentityMatcher()
                other_torso = (similar_torso, np.sqrt(1 - similar_torso ** 2), 0.)
                entry = match_with_torso(matcher, "entry", [FIRST, THIRD], [FIRST, other_torso])
                match_with_torso(matcher, "entry", [FIRST, THIRD], [FIRST, other_torso], .05)
                initial, = match_with_torso(matcher, "exit", [near_body], [FIRST])
                for timestamp in (.1, .2):
                    latest, = match_with_torso(matcher, "exit", [near_body], [FIRST], timestamp)
                expected = entry[0] if should_merge else initial
                self.assertEqual(latest["global_id"], expected["global_id"])

    def test_fresh_torso_alternative_still_blocks_an_ambiguous_match(self):
        matcher = EmbeddingIdentityMatcher()
        near = (.85, np.sqrt(1 - .85 ** 2), 0.)
        similar_torso = (0., np.sqrt(1 - .99 ** 2), .99)
        match_with_torso(matcher, "entry", [FIRST], [THIRD])
        match_with_torso(matcher, "entry", [FIRST], [THIRD], .05)
        provisional, = match_with_torso(matcher, "exit", [near], [THIRD])
        proposed, = match_with_torso(matcher, "exit", [near], [THIRD], .1)
        self.assertEqual(proposed["global_id"], provisional["global_id"])
        match_with_torso(matcher, "entry", [FIRST, SECOND], [THIRD, similar_torso], .15)
        for timestamp in (.2, .3):
            observed, = match_with_torso(matcher, "exit", [near], [THIRD], timestamp)
            self.assertEqual(observed["global_id"], provisional["global_id"])
            self.assertEqual(observed["identity_status"], "new")

    def test_torso_competitor_blocks_reassignment_even_with_weak_rgb(self):
        matcher = EmbeddingIdentityMatcher()
        near = (.85, np.sqrt(1 - .85 ** 2), 0.)
        match_with_torso(matcher, "entry", [FIRST], [THIRD])
        match_with_torso(matcher, "entry", [FIRST], [THIRD], .05)
        provisional = match_with_torso(matcher, "exit", [near, SECOND], [THIRD, THIRD])
        for timestamp, rival_torso in ((.1, THIRD), (.2, None), (.3, None)):
            observed = match_with_torso(matcher, "exit", [near, SECOND], [THIRD, rival_torso], timestamp)
            self.assertEqual([person["global_id"] for person in observed],
                             [person["global_id"] for person in provisional])
            self.assertTrue(all(person["identity_status"] == "new" for person in observed))

    def test_valid_rgb_match_keeps_priority_over_an_outstanding_torso_proposal(self):
        matcher = EmbeddingIdentityMatcher()
        near = (.85, np.sqrt(1 - .85 ** 2), 0.)
        entry, = match_with_torso(matcher, "entry", [FIRST], [THIRD])
        match_with_torso(matcher, "entry", [FIRST], [THIRD], .05)
        provisional, = match_with_torso(matcher, "exit", [near], [THIRD])
        proposed, = match_with_torso(matcher, "exit", [near], [THIRD], .1)
        self.assertEqual(proposed["global_id"], provisional["global_id"])
        retry, fresh = match_with_torso(matcher, "exit", [near, FIRST], [THIRD, SECOND], .2)

        self.assertEqual(retry["global_id"], provisional["global_id"])
        self.assertEqual(fresh["global_id"], entry["global_id"])
        self.assertEqual(fresh["identity_status"], "candidate")

    def test_later_frames_do_not_resolve_equally_plausible_alternatives(self):
        matcher = EmbeddingIdentityMatcher()
        entry = match(matcher, "entry", [FIRST, FIRST])
        provisional, = match(matcher, "exit", [SECOND])

        for index in range(1, 21):
            timestamp = index / 10
            match(matcher, "entry", [FIRST, FIRST], timestamp)
            retry, = match(matcher, "exit", [FIRST], timestamp)
            self.assertEqual(retry["global_id"], provisional["global_id"])
            self.assertEqual(retry["identity_status"], "new")

        self.assertNotIn(provisional["global_id"], {person["global_id"] for person in entry})

    def test_repeated_appearance_change_preserves_an_established_cross_camera_id(self):
        matcher = EmbeddingIdentityMatcher()
        match(matcher, "entry", [FIRST])
        established, = match(matcher, "exit", [FIRST])
        match(matcher, "platform", [SECOND])
        other, = match(matcher, "concourse", [SECOND])
        self.assertEqual((established["identity_status"], other["identity_status"]), ("candidate", "candidate"))
        self.assertNotEqual(established["global_id"], other["global_id"])

        for index in range(1, 16):
            timestamp = index / 10
            match(matcher, "entry", [FIRST], timestamp)
            exit_, = match(matcher, "exit", [SECOND], timestamp)
            self.assertEqual(exit_["global_id"], established["global_id"])

    def test_active_same_camera_binding_cannot_be_claimed_by_another_person(self):
        matcher = EmbeddingIdentityMatcher()
        first = match(matcher, "entry", [FIRST])
        crossed = match(matcher, "exit", [FIRST])
        self.assertEqual(crossed[0]["global_id"], first[0]["global_id"])
        next_frame = match(matcher, "entry", [FIRST, FIRST], timestamp=.1)
        self.assertEqual(next_frame[0]["global_id"], first[0]["global_id"])
        self.assertNotEqual(next_frame[0]["global_id"], next_frame[1]["global_id"])

    def test_single_source_reactivates_dormant_identity_after_repeated_evidence(self):
        matcher = EmbeddingIdentityMatcher(reactivate_same_source=True)
        first, = match(matcher, "entry", [FIRST], identifiers=[11])
        match(matcher, "entry", [FIRST], timestamp=.1, identifiers=[11])
        provisional, = match(matcher, "entry", [FIRST], timestamp=2.2, identifiers=[12])
        self.assertNotEqual(first["global_id"], provisional["global_id"])
        for _ in range(2):
            candidate, = match(matcher, "entry", [FIRST], timestamp=2.3, identifiers=[12])
            self.assertEqual(candidate["global_id"], provisional["global_id"])
        recovered, = match(matcher, "entry", [FIRST], timestamp=2.4, identifiers=[12])
        later, = match(matcher, "entry", [SECOND], timestamp=2.5, identifiers=[12])
        self.assertEqual(recovered["id"], 12)
        self.assertEqual(recovered["global_id"], first["global_id"])
        self.assertEqual(later["global_id"], first["global_id"])

    def test_single_source_does_not_merge_tracks_that_were_visible_together(self):
        matcher = EmbeddingIdentityMatcher(reactivate_same_source=True)
        early = match(matcher, "entry", [FIRST, FIRST], identifiers=[11, 12])
        match(matcher, "entry", [FIRST, FIRST], timestamp=.1, identifiers=[11, 12])
        latest = early[1]
        for timestamp in (1., 2., 2.2, 2.3, 2.4):
            latest, = match(matcher, "entry", [FIRST], timestamp=timestamp, identifiers=[12])
        self.assertEqual(latest["global_id"], early[1]["global_id"])
        self.assertNotEqual(latest["global_id"], early[0]["global_id"])

    def test_single_source_leaves_ambiguous_dormant_candidates_separate(self):
        matcher = EmbeddingIdentityMatcher(reactivate_same_source=True)
        nearby = (.99, np.sqrt(1 - .99 ** 2), 0.)
        first = match(matcher, "entry", [FIRST, nearby], identifiers=[11, 12])
        match(matcher, "entry", [FIRST, nearby], timestamp=.1, identifiers=[11, 12])
        for timestamp in (2.2, 2.3, 2.4, 2.5):
            current, = match(matcher, "entry", [FIRST], timestamp=timestamp, identifiers=[13])
            self.assertNotIn(current["global_id"], {person["global_id"] for person in first})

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
