import type { ActionStatus, Run, Source, ServiceStatus } from "./api";

export interface PresentedAnalysis extends Pick<Run, "id" | "persons" | "objects" | "alert_level" | "events"> {
  frameReady: boolean;
  action: ActionStatus | null;
}

export interface MonitorContext {
  run: Run | null;
  presentation: PresentedAnalysis | null;
  source: Source | null;
  status: ServiceStatus | null;
  busy: boolean;
  pending: boolean;
  sourceBusy: boolean;
  connected: boolean;
  notification: string;
}
