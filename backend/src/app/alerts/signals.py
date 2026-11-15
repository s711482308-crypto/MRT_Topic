"""Configurable alert policy for independently produced detector signals."""

from server.types.components import BaseAlertPolicy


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
