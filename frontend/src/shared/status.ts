import type { Run, AlertLevel } from "./types/api";


/** These states reserve the server's single analysis worker. */
export function isRunActive(run: Run | null): boolean {
  return !!run && ["starting", "running", "stopping"].includes(run.state);
}

export function isPlaybackReady(run: Run | null): boolean {
  return run?.playback_ready === true;
}

/** Unknown provider output has no canonical color or severity in the workbench. */
export function canonicalAlertLevel(value: unknown): AlertLevel | null {
  return value === "normal" || value === "alert" || value === "extreme" ? value : null;
}
