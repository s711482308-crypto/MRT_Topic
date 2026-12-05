import type { ActionStatus, DetectedObject, Person, Run, ServiceStatus, Source } from "../../../shared/types/api";

export type MediaConnectionState = "idle" | "connecting" | "connected" | "buffering" | "closed"
  | "unsupported" | "offer_failed" | "peer_failed" | "clock_unavailable";

export interface RunMediaCallbacks {
  onState: (state: MediaConnectionState) => void;
  onFrame: (frame: FrameMetadata | null) => void;
  onPlaybackFps?: (fps: number | null) => void;
}

export interface MediaAnswer {
  sdp: string;
  type: RTCSdpType;
  media_time_origin: number;
}

export interface FrameMetadata {
  type: "frame";
  run_id: string;
  source_id?: string;
  tracking_group_id?: string | null;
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

export interface PlaybackPosition {
  time: number;
  sequence: number;
}

export interface BatchMonitorCallbacks {
  select: (sourceId: string) => void;
  position: (runId: string, position: PlaybackPosition | null) => void;
  state: () => void;
  fps: (runId: string, fps: number | null) => void;
}

export interface MonitorContext {
  run: Run | null;
  source: Source | null;
  status: ServiceStatus | null;
  busy: boolean;
  pending: boolean;
  sourceBusy: boolean;
  connected: boolean;
  notification: string;
  hasBatch: boolean;
  batchStopRequested: boolean;
  playing: boolean;
  playbackFps: number | null;
  playbackPosition: PlaybackPosition | null;
  checkedSourceCount: number;
}

export interface OverlayStyle {
  normal: string;
  alert: string;
  extreme: string;
  unknown: string;
  background: string;
  font: string;
  fontSize: number;
  lineWidth: number;
}

export type OverlayTranslate = (key: string, values?: Record<string, string | number>) => string;

export interface FrameClockReading {
  state: "ready" | "pending" | "stale" | "unavailable";
  pts: number | null;
}
