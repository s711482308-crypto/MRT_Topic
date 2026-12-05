"""Configurable alert policy for independently produced detector signals."""

from dataclasses import replace

from server.types.components import BaseAlertPolicy
from server.types.contracts import AnalysisResult
from server.types.workflow import FrameAnalysis

from .events import ThreatEvents

ACTION_FIELDS = ("action_label", "action_score", "violence", "violence_score", "action_timestamp")


def merge_actions(analysis: FrameAnalysis, actions: FrameAnalysis) -> AnalysisResult:
    if (actions.frame.identity != analysis.frame.identity
            or actions.result.timestamp != analysis.frame.timestamp
            or analysis.result.timestamp != analysis.frame.timestamp):
        raise ValueError("Threat analysis and actions must refer to the same source frame and timestamp")
    by_id = {person["id"]: person for person in actions.result.persons}
    persons = []
    for person in analysis.result.persons:
        action = by_id.get(person["id"], {})
        persons.append(dict(person, **{field: action.get(field) for field in ACTION_FIELDS}))
    return replace(analysis.result, persons=persons, action=actions.result.action)


def assess_threat(analysis: FrameAnalysis, policy: BaseAlertPolicy, events: ThreatEvents,
                  actions: FrameAnalysis | None = None) -> FrameAnalysis:
    """Evaluate current signals once and project their source-local edge events."""
    result = analysis.result if actions is None else merge_actions(analysis, actions)
    violent = {person["id"] for person in result.persons if person.get("violence")}
    weapon_signal = result.weapon_detected or any(person.get("marked") for person in result.persons)
    level = policy.evaluate(weapon_signal, bool(violent))
    if (not weapon_signal and not violent and result.action is not None
            and (result.action.get("state") != "ready"
                 or any(person.get("violence") is None for person in result.persons))):
        level = "unknown"
    observed = events.evaluate(result.persons, result.objects, violent, analysis.frame.timestamp, level)
    if observed and (any("global_id" in person for person in result.persons)
                     or any("holder_global_id" in item for item in result.objects)):
        global_ids = {person["id"]: person["global_id"] for person in result.persons
                      if type(person.get("id")) is int and person.get("global_id") is not None}
        for event in observed:
            event["global_id"] = global_ids.get(event.get("track_id"))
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
