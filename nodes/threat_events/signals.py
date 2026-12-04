"""Configurable alert policy for independently produced detector signals."""

from dataclasses import replace

from server.types.components import BaseAlertPolicy
from server.types.workflow import FrameAnalysis

from .events import ThreatEvents


def assess_threat(analysis: FrameAnalysis, policy: BaseAlertPolicy, events: ThreatEvents) -> FrameAnalysis:
    """Evaluate current signals once and project their source-local edge events."""
    result = analysis.result
    violent = {person["id"] for person in result.persons if person.get("violence")}
    level = policy.evaluate(result.weapon_detected, bool(violent))
    if (not result.weapon_detected and not violent and result.action is not None
            and (result.action.get("state") != "ready"
                 or any(person.get("violence") is None for person in result.persons))):
        level = "unknown"
    observed = events.evaluate(result.persons, result.objects, violent, analysis.frame.timestamp, level)
    return FrameAnalysis(analysis.frame, replace(result, alert_level=level, events=observed))


class SignalAlertPolicy(BaseAlertPolicy):
    """Use externally configured names for no, single and combined signals."""

    def __init__(self, levels: dict[str, str]):
        if set(levels) != {"none", "single", "combined"} or not all(
                isinstance(value, str) and value for value in levels.values()):
            raise ValueError("invalid_alert_policy_levels")
        self.levels = dict(levels)

    def evaluate(self, weapon: bool, violence: bool) -> str:
        if weapon and violence:
            return self.levels["combined"]
        return self.levels["single"] if weapon or violence else self.levels["none"]
