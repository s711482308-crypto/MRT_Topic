import type { I18n } from "../../../shared/localization/i18n";
import type { Run } from "../../../shared/types/api";

export function fpsSummary(playback: number | null, analysis: number | undefined, i18n: I18n,
  run?: Pick<Run, "playback_pacing" | "playback_rate" | "playback_cancelled" | "state" | "camera_storage"> | null): string {
  const format = (value: number | null | undefined): string => typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value.toLocaleString(i18n.locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : "—";
  const parts = [i18n.t("monitorFps", { playback: format(playback), analysis: format(analysis) })];
  const rate = run?.playback_rate;
  if (playback !== null && run?.playback_pacing === "adaptive" && !run.playback_cancelled && run.state !== "stopped" && run.state !== "failed"
      && typeof rate === "number" && Number.isFinite(rate) && rate > 0 && rate <= 1) {
    const speed = rate.toLocaleString(i18n.locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    parts.push(i18n.t(rate < 0.995 ? "playbackAdaptiveSlow" : "playbackAdaptive", { speed }));
  }
  const storage = run?.camera_storage;
  if (storage && storage.free_bytes !== null) {
    parts.push(i18n.t("cameraStorage", {
      seconds: format(storage.backlog_seconds), retained: format(storage.retained_bytes / (1024 ** 2)),
      free: format(storage.free_bytes / (1024 ** 3)),
    }));
    if (storage.reserve_reached) parts.push(i18n.t("error_spool_low_space"));
  }
  return parts.join(" · ");
}
