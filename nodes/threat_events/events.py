"""Source-local signal edge events owned by the threat policy node."""


class ThreatEvents:
    def __init__(self):
        self._holders, self._objects, self._violence = set(), set(), set()
        self._number = 0

    def evaluate(self, persons, objects, violent_ids, timestamp, level):
        holders = {person["id"] for person in persons if person.get("holder")}
        object_keys = {(item["label"], item.get("holder_id")) for item in objects}
        events = []

        def emit(kind, label, track_id):
            self._number += 1
            events.append(dict(id=self._number, video_seconds=round(timestamp, 3),
                               track_id=track_id, kind=kind, label=label, level=level))

        for label, holder_id in sorted(object_keys - self._objects, key=lambda item: (item[0], item[1] or -1)):
            emit("weapon_detected", label, holder_id)
        for identifier in sorted(holders - self._holders):
            person = next(item for item in persons if item["id"] == identifier)
            emit("holder_marked", person.get("label", ""), identifier)
        for identifier in sorted(violent_ids - self._violence):
            person = next(item for item in persons if item["id"] == identifier)
            emit("violence_detected", person.get("action_label") or "", identifier)
        self._holders, self._objects, self._violence = holders, object_keys, violent_ids
        return events
