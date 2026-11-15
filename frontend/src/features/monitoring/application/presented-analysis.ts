import type { Run } from "../../../shared/types/api";
import type { FrameMetadata } from "../../../shared/types/media";
import type { PresentedAnalysis } from "../../../shared/types/workbench";

/** Analysis may be ahead; expose only results through the displayed frame. */
export function presentedAnalysis(run: Run | null, frame: FrameMetadata | null): PresentedAnalysis | null {
  if (!run) return null;
  const displayed = frame?.run_id === run.id ? frame : null;
  return {
    id: run.id,
    frameReady: displayed !== null,
    persons: displayed?.persons ?? [],
    objects: displayed?.objects ?? [],
    alert_level: displayed?.alert_level ?? null,
    action: displayed?.action ?? null,
    events: displayed ? run.events.filter((event) => event.video_seconds <= displayed.source_timestamp) : [],
  };
}
