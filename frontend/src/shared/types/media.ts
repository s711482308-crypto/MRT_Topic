import type { ActionStatus, DetectedObject, Person, Run } from "./api";

export type MediaConnectionState = "idle" | "connecting" | "connected" | "buffering" | "closed"
  | "unsupported" | "offer_failed" | "peer_failed" | "updates_disconnected" | "clock_unavailable";

export interface RunMediaCallbacks {
  onUpdate: (run: Run) => void;
  onState: (state: MediaConnectionState) => void;
  onFrame: (frame: FrameMetadata | null) => void;
  onFps?: (fps: number | null) => void;
}

export interface MediaAnswer {
  sdp: string;
  type: RTCSdpType;
  media_time_origin: number;
}

export interface FrameMetadata {
  type: "frame";
  run_id: string;
  sequence: number;
  pts: number;
  source_timestamp: number;
  width: number;
  height: number;
  persons: Person[];
  objects: DetectedObject[];
  alert_level: string | null;
  action: ActionStatus | null;
  analysis_timestamp: number | null;
}
