import type { I18n } from "../../../shared/localization/i18n";
import type { Run } from "../../../shared/types/api";

export function fpsSummary(playback: number | null, analysis: number | undefined, i18n: I18n,
  run?: Pick<Run, "playback_pacing" | "playback_rate" | "playback_cancelled" | "state"> | null): string {
  const format = (value: number | null | undefined): string => typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value.toLocaleString(i18n.locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : "—";
  const fps = i18n.t("monitorFps", { playback: format(playback), analysis: format(analysis) });
  const rate = run?.playback_rate;
  if (playback === null || run?.playback_pacing !== "adaptive" || run.playback_cancelled || run.state === "stopped" || run.state === "failed"
      || typeof rate !== "number" || !Number.isFinite(rate) || rate <= 0 || rate > 1) return fps;
  const speed = rate.toLocaleString(i18n.locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${fps} · ${i18n.t(rate < 0.995 ? "playbackAdaptiveSlow" : "playbackAdaptive", { speed })}`;
}
