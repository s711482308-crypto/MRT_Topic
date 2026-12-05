import type { I18n } from "../../../shared/localization/i18n";
import type { MonitorContext, PlaybackPosition } from "../domain/types";
import { isRunActive } from "../../../shared/status";
import { buttonMarkup } from "../../../shared/presentation/controls";
import { count, videoTime } from "../../../shared/format";
import { elementsById, setAttribute, setHidden, setText } from "../../../shared/dom";
import { fpsSummary } from "./fps-summary";

export const monitorPanelMarkup = String.raw`<main class="monitor-panel">
        <div class="monitor-heading"><div><h1 data-i18n="monitorTitle"></h1></div><span id="run-state" class="state-badge" data-state="idle"></span></div>
        <div id="notification" class="notification" role="alert" hidden></div>
        <section class="video-card" data-i18n-aria="videoMonitor">
          <div class="video-toolbar"><span id="active-source" class="active-source"></span></div>
          <div id="monitor-fps" class="monitor-fps"></div>
          <div id="group-monitor" class="group-monitor" hidden></div><details id="group-identity-note" class="group-identity-note" hidden><summary data-i18n="identityCandidate"></summary><p data-i18n="groupIdentityNote"></p></details>
          <div class="video-stage" id="video-stage"><div class="video-placeholder"><span class="frame-icon" aria-hidden="true"></span><strong id="placeholder-title"></strong><p id="placeholder-detail"></p></div></div>
          <div class="timeline" id="timeline"><progress id="video-progress" value="0" max="1" data-i18n-aria="videoProgress"></progress><div><span id="video-time">00:00 / 00:00</span><span id="frame-progress"></span></div></div>
          <div class="transport"><div class="transport-actions">${buttonMarkup({ id: "start", labelKey: "startAnalysis", icon: "▶", primary: true })}${buttonMarkup({ id: "stop", labelKey: "stopAllAnalysis", icon: "■", disabled: true })}</div><span id="processing-info"></span></div>
        </section>
      </main>`;


export function createMonitorPanel(root: HTMLElement, i18n: I18n, onStart: () => void, onStop: () => void) {
  const element = elementsById(root);
  const text = (id: string, value: string | number): void => {
    setText(element(id), String(value));
  };
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  const playbackProgress = element<HTMLProgressElement>("video-progress");
  const playbackTime = element("video-time");
  const playbackFrames = element("frame-progress");
  let latest: MonitorContext | null = null;

  function setPlaybackPosition(position: PlaybackPosition | null): void {
    const current = latest?.run;
    const source = latest?.source;
    const total = current?.total_frames ?? source?.total_frames;
    const knownTotal = typeof total === "number" && total > 0 ? total : null;
    const duration = source?.duration_seconds;
    const time = videoTime(position?.time ?? 0);
    const timeText = duration == null ? time : `${time} / ${videoTime(duration)}`;
    setText(playbackTime, timeText);
    setHidden(playbackProgress, knownTotal === null);
    if (playbackProgress.max !== (knownTotal ?? 1)) playbackProgress.max = knownTotal ?? 1;
    if (playbackProgress.value !== (position?.sequence ?? 0)) playbackProgress.value = position?.sequence ?? 0;
    const frameText = current ? t(knownTotal === null ? "playedFrames" : "frameProgress", {
      current: count(position?.sequence ?? 0, i18n.locale), total: count(knownTotal ?? 0, i18n.locale),
    }) : "";
    setText(playbackFrames, frameText);
  }

  function setPlaybackFps(value: number | null): void {
    text("monitor-fps", fpsSummary(value, latest?.run?.processing_fps, i18n, latest?.run));
  }

  function update(context: MonitorContext): void {
    latest = context;
    setPlaybackFps(context.playbackFps);
    setHidden(element("video-stage"), context.hasBatch);
    setHidden(element("group-monitor"), !context.hasBatch);
    setHidden(element("group-identity-note"), !context.hasBatch || !context.status?.capabilities.reid);
    const { run: current, source: selected, busy, pending: actionPending, connected, status } = context;
    const state = current?.state ?? "idle";
    text("active-source", selected?.name ?? t("noSelectedSource"));
    text("run-state", t(`state_${state}`));
    setAttribute(element("run-state"), "data-state", state);
    const start = element<HTMLButtonElement>("start"), stop = element<HTMLButtonElement>("stop");
    const startDisabled = !context.checkedSourceCount || busy || actionPending || context.sourceBusy || !connected || !status?.model.available;
    if (start.disabled !== startDisabled) start.disabled = startDisabled;
    setAttribute(start, "title", context.checkedSourceCount === 0 ? t("sourceSelectionHelp") : busy && !isRunActive(current) ? t("anotherRunActive") : "");
    const stopDisabled = (!busy && !context.playing) || context.batchStopRequested || actionPending;
    if (stop.disabled !== stopDisabled) stop.disabled = stopDisabled;
    setHidden(element("timeline"), !selected);
    setPlaybackPosition(context.playbackPosition);
    text("processing-info", busy && !current ? t("anotherRunActive") : current ? t(current.total_frames == null ? "analysisFrameCount" : "analysisFrameProgress", {
      current: count(current.processed_frames, i18n.locale), total: count(current.total_frames ?? 0, i18n.locale),
    }) : "");
    setHidden(element("notification"), !context.notification);
    text("notification", context.notification);
    if (!context.hasBatch) {
      text("placeholder-title", t(selected ? "readyTitle" : "placeholderTitle"));
      text("placeholder-detail", t(selected?.kind === "camera" ? "cameraReadyDetail" : selected ? "readyDetail" : "placeholderDetail"));
    }
  }


  element<HTMLButtonElement>("start").addEventListener("click", onStart);
  element<HTMLButtonElement>("stop").addEventListener("click", onStop);
  return {
    batchRoot: element("group-monitor"),
    update,
    setPlaybackFps,
    setPlaybackPosition,
    dispose(): void {
      latest = null;
      setPlaybackFps(null);
      setPlaybackPosition(null);
    },
  };
}
