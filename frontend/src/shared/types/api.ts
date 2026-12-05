export type AlertLevel = "normal" | "alert" | "extreme";
export type RunState = "starting" | "running" | "stopping" | "stopped" | "completed" | "failed";

export interface Source {
  id: string;
  name: string;
  kind: "video" | "camera";
  size_bytes?: number;
  fps: number | null;
  total_frames: number | null;
  duration_seconds: number | null;
  width: number | null;
  height: number | null;
}

export interface CameraSourceRequest {
  name: string;
  device: number | string;
}

export interface ServiceStatus {
  service: string;
  pipeline_error?: { code: string; detail: string } | null;
  model: { name: string; available: boolean; classes: string[] };
  capabilities: {
    person_detection: boolean;
    tracking: boolean;
    holder_association: boolean;
    reid: boolean;
    multicamera_tracking?: boolean;
    action_detection: boolean;
  };
  limitations: string[];
  max_upload_mb: number;
  video_extensions: string[];
  providers?: Record<string, string>;
  defaults?: { confidence: number };
  action?: ActionStatus | null;
}

export interface ActionStatus {
  state: "unconfigured" | "warming_up" | "ready" | "failed";
  buffered_frames: number;
  required_frames: number;
}

export interface Person {
  id: number;
  global_id?: number | null;
  identity_scope?: "group";
  identity_status?: "new" | "candidate" | "unavailable";
  identity_similarity?: number | null;
  bbox: number[];
  confidence: number;
  holder: boolean;
  marked: boolean;
  action_label?: string | null;
  action_score?: number | null;
  violence?: boolean | null;
}

export interface DetectedObject {
  label: string;
  bbox: number[];
  confidence: number;
  holder_id: number | null;
  holder_global_id?: number | null;
}

export interface AnalysisEvent {
  id: string | number;
  video_seconds: number;
  track_id: number | null;
  global_id?: number | null;
  kind: "weapon_detected" | "holder_marked" | "violence_detected";
  label: string;
  level: string;
}

export interface Run {
  id: string;
  source_id: string;
  tracking_group_id?: string | null;
  state: RunState;
  playback_ready?: boolean;
  playback_cancelled?: boolean;
  playback_pacing?: "native" | "adaptive";
  playback_rate?: number;
  created_at: string;
  processed_frames: number;
  total_frames: number | null;
  video_seconds: number;
  processing_fps: number;
  model_metrics?: { detector_fps?: number; detector_ms?: number | null };
  queue_depth?: number;
  camera_storage?: {
    retained_bytes: number;
    free_bytes: number | null;
    reserve_reached: boolean;
    backlog_seconds: number;
  };
  queue_capacity?: number;
  analysis_timestamp?: number | null;
  analysis_size?: { width: number; height: number } | null;
  input?: {
    kind: "video" | "camera";
    fps: number | null;
    width: number | null;
    height: number | null;
  };
  alert_level: string | null;
  persons: Person[];
  objects: DetectedObject[];
  events: AnalysisEvent[];
  action?: ActionStatus | null;
  error: { code: string; detail?: string } | null;
}

export interface AnalysisBatch {
  id: string;
  runs: Run[];
}

export interface WorkbenchSnapshot {
  type: "snapshot";
  request_id?: string;
  status: ServiceStatus;
  sources: Source[];
  batch: AnalysisBatch | null;
  pipeline_revision: string | null;
}

export interface WorkbenchUpdate {
  type: "update";
  status?: ServiceStatus;
  sources?: Source[];
  batch?: AnalysisBatch | null;
  runs?: Run[];
  pipeline_revision?: string | null;
}

export type WorkbenchMessage = WorkbenchSnapshot | WorkbenchUpdate;
