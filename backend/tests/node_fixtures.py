"""Compose actual node implementations with deterministic models in API tests."""

from dataclasses import replace
from math import isfinite

from server.nodes import DetectionBatch, FrameAnalysis, FrameInput
from server.types.components import BaseFrameAnalyzer

from nodes.holder_association.config import AssociationConfig
from nodes.holder_association.node import HolderAssociationNode
from nodes.iou_tracking.config import TrackingConfig
from nodes.iou_tracking.node import IoUTrackingNode
from nodes.threat_events.config import ThreatConfig
from nodes.threat_events.node import ThreatEventsNode


class NodeAnalyzer(BaseFrameAnalyzer):
    """Test adapter; production graphs are assembled by ComponentManager."""

    def __init__(self, detector, tracker, associator, alert_policy, action_recognizer,
                 person_labels, threat_labels, threat_memory_seconds):
        self.detector, self.actions = detector, action_recognizer
        self.tracking = IoUTrackingNode(TrackingConfig(person_labels=person_labels, object_labels=threat_labels), None)
        self.tracking.tracker = tracker
        self.association = HolderAssociationNode(AssociationConfig(threat_memory_seconds=threat_memory_seconds), None)
        self.association.algorithm.associator = associator
        self.policy = ThreatEventsNode(ThreatConfig(), None)
        self.policy.policy = alert_policy

    def prepare(self):
        self.detector.prepare()
        self.actions.prepare()

    def close(self):
        try:
            self.detector.close()
        finally:
            self.actions.close()
            self.association.close()

    def metrics(self):
        return self.detector.metrics()

    def action_status(self):
        return self.actions.status()

    def analyze(self, frame, timestamp):
        if not isfinite(timestamp) or timestamp < 0:
            raise ValueError("Video timestamp must be finite and non-negative")
        source = FrameInput(frame, timestamp, "fixture")
        tracks = self.tracking.execute({"detections": DetectionBatch(source, self.detector.detect_at(frame, timestamp))})
        analysis = self.association.execute(tracks)["analysis"]
        persons, action = self.actions.process(frame, analysis.result.persons, timestamp)
        enriched = FrameAnalysis(source, replace(analysis.result, persons=persons, action=action))
        return self.policy.execute({"analysis": enriched})["analysis"].result
