"""Serialize exact-frame metadata and bound its independent data channel."""

import json

METADATA_BUFFER_LIMIT_BYTES = 256 * 1024
METADATA_MESSAGE_LIMIT_BYTES = 64 * 1024


class FrameMetadataChannel:
    def __init__(self, run, logger):
        self.run = run
        self.logger = logger
        self.channel = None
        self.pending = None

    def set_channel(self, channel):
        if self.channel is not None:
            self.channel.remove_listener("open", self.flush)
        self.channel = channel
        channel.on("open", self.flush)
        self.flush()

    def publish(self, frame, sequence, timestamp, metadata, pts):
        payload = dict(
            type="frame", run_id=self.run.data["id"], sequence=sequence, pts=pts,
            source_id=self.run.data.get("source_id"), tracking_group_id=self.run.data.get("tracking_group_id"),
            source_timestamp=timestamp, width=frame.shape[1], height=frame.shape[0],
            persons=[], objects=[], alert_level=None, action=None, analysis_timestamp=None)
        if (isinstance(metadata, dict) and metadata.get("run_id") == payload["run_id"]
                and metadata.get("source_id", payload["source_id"]) == payload["source_id"]
                and metadata.get("tracking_group_id", payload["tracking_group_id"]) == payload["tracking_group_id"]
                and metadata.get("sequence") == sequence and metadata.get("source_timestamp") == timestamp
                and metadata.get("width") == payload["width"] and metadata.get("height") == payload["height"]):
            for key in ("source_id", "tracking_group_id", "persons", "objects", "alert_level", "action",
                        "analysis_timestamp"):
                if key in metadata:
                    payload[key] = metadata[key]
        try:
            message = json.dumps(payload, separators=(",", ":"), allow_nan=False)
            if len(message.encode("utf-8")) > METADATA_MESSAGE_LIMIT_BYTES:
                self.pending = None
                return
        except (TypeError, ValueError):
            self.logger.warning("Skipping invalid frame presentation metadata", exc_info=True)
            self.pending = None
            return
        # Before SCTP opens, only the pinned first frame can be outstanding.
        # Afterwards each new message replaces any unsent message, never video.
        self.pending = message
        self.flush()

    def flush(self):
        channel = self.channel
        if self.pending is None or channel is None or channel.readyState != "open":
            return
        message, self.pending = self.pending, None
        if channel.bufferedAmount + len(message.encode("utf-8")) > METADATA_BUFFER_LIMIT_BYTES:
            return
        try:
            channel.send(message)
        except Exception:
            # The video path remains useful even if one overlay cannot be sent.
            self.logger.warning("Skipping unavailable frame metadata channel", exc_info=True)

    def send_control(self, state, **values):
        channel = self.channel
        if channel is not None and channel.readyState == "open":
            try:
                channel.send(json.dumps(dict(type=state, run_id=self.run.data["id"], **values)))
            except Exception:
                self.logger.warning("Skipping unavailable playback control channel", exc_info=True)

    def close(self):
        self.pending = None
        if self.channel is not None:
            self.channel.remove_listener("open", self.flush)
            self.channel = None
