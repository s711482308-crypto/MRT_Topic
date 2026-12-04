import type { I18n } from "../../../shared/localization/i18n";
import type { FrameMetadata, MediaConnectionState, MonitorContext } from "../domain/types";
import { isRunActive } from "../../../shared/status";
import { canonicalAlertLevel } from "../../../shared/status";
import { AnalysisOverlay } from "./overlay";
import { buttonMarkup } from "../../../shared/presentation/controls";
import { count, videoTime } from "../../../shared/format";
import { runErrorMessage } from "./run-error";
import { setAttribute, setHidden, setText } from "./dom-state";
import { fpsSummary } from "./fps-summary";

export const monitorPanelMarkup = String.raw`<main class="monitor-panel">
        <div class="monitor-heading"><div><h1 data-i18n="monitorTitle"></h1></div><span id="run-state" class="state-badge" data-state="idle"></span></div>
        <div id="notification" class="notification" role="alert" hidden></div>
        <section class="video-card" data-i18n-aria="videoMonitor">
          <div class="video-toolbar"><span id="active-source" class="active-source"></span><span id="media-message" class="media-message"></span></div>
          <div id="monitor-fps" class="monitor-fps"></div>
          <div id="group-monitor" class="group-monitor" hidden></div><details id="group-identity-note" class="group-identity-note" hidden><summary data-i18n="identityCandidate"></summary><p data-i18n="groupIdentityNote"></p></details>
          <div class="video-stage" id="video-stage"><video id="video" autoplay muted playsinline data-i18n-aria="videoMonitor" hidden></video><canvas id="overlay" aria-hidden="true"></canvas><div id="video-placeholder" class="video-placeholder"><span class="frame-icon" aria-hidden="true"></span><strong id="placeholder-title"></strong><p id="placeholder-detail"></p></div><span id="video-alert" class="video-alert" hidden></span></div>
          <div class="timeline" id="timeline"><progress id="video-progress" value="0" max="1" data-i18n-aria="videoProgress"></progress><div><span id="video-time">00:00 / 00:00</span><span id="frame-progress"></span></div></div>
          <div class="transport"><div class="transport-actions">${buttonMarkup({ id: "start", labelKey: "startAnalysis", icon: "▶", primary: true })}${buttonMarkup({ id: "stop", labelKey: "stopAnalysis", icon: "■", disabled: true })}</div><span id="processing-info"></span></div>
        </section>
      </main>`;


export function createMonitorPanel(root: HTMLElement, i18n: I18n, onStart: () => void, onStop: () => void) {
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string | number): void => {
    setText(element(id), String(value));
  };
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  const video = element<HTMLVideoElement>("video");
  const playbackProgress = element<HTMLProgressElement>("video-progress");
  const playbackTime = element("video-time");
  const playbackFrames = element("frame-progress");
  const overlay = new AnalysisOverlay(element<HTMLCanvasElement>("overlay"), video, root.closest<HTMLElement>("#mrt-app") ?? root, t);
  let latest: MonitorContext | null = null;
  let videoReady = false;
  let playbackFps: number | null = null;
  let mediaState: MediaConnectionState = "idle";
  let playbackPosition: { time: number; sequence: number } | null = null;

  function renderVideo(): void {
    const current = latest?.run;
    const source = latest?.source;
    const runError = runErrorMessage(current ?? null, i18n);
    setHidden(video, !videoReady);
    setHidden(element("video-placeholder"), videoReady && !runError);
    setAttribute(element("video-placeholder"), "data-error", String(!!runError));
    let title = source ? "readyTitle" : "placeholderTitle";
    let detail = source?.kind === "camera" ? "cameraReadyDetail" : source ? "readyDetail" : "placeholderDetail";
    if (current?.state === "failed") { title = "failedTitle"; detail = "failedDetail"; }
    else if (current?.state === "completed") { title = "completedTitle"; detail = "completedDetail"; }
    else if (current?.state === "stopped" || current?.state === "stopping") { title = "stoppedTitle"; detail = "stoppedDetail"; }
    if (isRunActive(current ?? null)) { title = "analyzingTitle"; detail = "analyzingBeforePlayback"; }
    if (source?.kind === "camera" && current?.state === "stopping") { title = "finishingTitle"; detail = "finishingCameraDetail"; }
    const error = ["unsupported", "offer_failed", "peer_failed", "clock_unavailable"].includes(mediaState);
    text("media-message", runError || (error || mediaState === "buffering" ? t(`media_${mediaState}`) : ""));
    if (error && !videoReady) { title = "mediaErrorTitle"; detail = `media_${mediaState}`; }
    if (runError) title = "failedTitle";
    text("placeholder-title", t(title));
    text("placeholder-detail", runError || t(detail));
  }

  function renderPlaybackProgress(): void {
    const current = latest?.run;
    const source = latest?.source;
    const position = videoReady ? playbackPosition : null;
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

  function update(context: MonitorContext): void {
    if (!context.run || latest?.run?.id !== context.run.id) {
      videoReady = false;
      playbackFps = null;
      mediaState = "idle";
      playbackPosition = null;
      setHidden(element("video-alert"), true);
      overlay.draw(null);
    }
    latest = context;
    text("monitor-fps", fpsSummary(playbackFps, context.run?.processing_fps, i18n, context.run));
    setHidden(element("video-stage"), !!context.groupMode);
    setHidden(element("group-monitor"), !context.groupMode);
    setHidden(element("group-identity-note"), !context.groupMode || !context.status?.capabilities.reid);
    const { run: current, source: selected, busy, pending: actionPending, connected, status } = context;
    const state = current?.state ?? "idle";
    text("active-source", selected?.name ?? t("noSelectedSource"));
    text("run-state", t(`state_${state}`));
    setAttribute(element("run-state"), "data-state", state);
    const start = element<HTMLButtonElement>("start"), stop = element<HTMLButtonElement>("stop");
    const startDisabled = !context.checkedSourceCount || busy || actionPending || context.sourceBusy || !connected || !status?.model.available;
    if (start.disabled !== startDisabled) start.disabled = startDisabled;
    setAttribute(start, "title", context.checkedSourceCount === 0 ? t("sourceSelectionHelp") : busy && !isRunActive(current) ? t("anotherRunActive") : "");
    const stopDisabled = (context.groupMode ? (!busy && !context.playing) || !!context.batchStopRequested : !isRunActive(current) || current?.state === "stopping") || actionPending;
    if (stop.disabled !== stopDisabled) stop.disabled = stopDisabled;
    const stopLabel = element<HTMLButtonElement>("stop").querySelector<HTMLElement>("[data-i18n]")!;
    const stopLabelKey = context.groupMode ? "stopAllAnalysis" : selected?.kind === "camera" ? "finishCamera" : "stopAnalysis";
    setAttribute(stopLabel, "data-i18n", stopLabelKey);
    setText(stopLabel, t(stopLabelKey));
    setHidden(element("timeline"), !selected);
    renderPlaybackProgress();
    text("processing-info", busy && !current ? t("anotherRunActive") : current ? t(current.total_frames == null ? "analysisFrameCount" : "analysisFrameProgress", {
      current: count(current.processed_frames, i18n.locale), total: count(current.total_frames ?? 0, i18n.locale),
    }) : "");
    setHidden(element("notification"), !context.notification);
    text("notification", context.notification);
    renderVideo();
  }


  element<HTMLButtonElement>("start").addEventListener("click", onStart);
  element<HTMLButtonElement>("stop").addEventListener("click", onStop);
  return {
    video,
    groupRoot: element("group-monitor"),
    update,
    setPlaybackFps(value: number | null): void {
      playbackFps = value;
      text("monitor-fps", fpsSummary(value, latest?.run?.processing_fps, i18n, latest?.run));
    },
    drawFrame(frame: FrameMetadata | null): void {
      if (!latest?.run) return;
      videoReady = true;
      setHidden(video, false);
      setHidden(element("video-placeholder"), !runErrorMessage(latest.run, i18n));
      overlay.draw(frame);
      if (frame) {
        playbackPosition = { time: frame.source_timestamp, sequence: frame.sequence };
        renderPlaybackProgress();
      }
      const level = canonicalAlertLevel(frame?.alert_level);
      const alert = element("video-alert");
      setHidden(alert, level !== "alert" && level !== "extreme");
      if (alert.dataset.level !== (level ?? "")) {
        setAttribute(alert, "data-level", level ?? "");
        alert.className = `video-alert${level ? ` ${level}` : ""}`;
        alert.textContent = level === "extreme" ? t("levelExtreme") : level === "alert" ? t("levelAlert") : "";
      }
    },
    redraw(): void {
      overlay.redraw();
      const alert = element("video-alert"), level = alert.dataset.level;
      setText(alert, level === "extreme" ? t("levelExtreme") : level === "alert" ? t("levelAlert") : "");
    },
    setMediaState(state: MediaConnectionState): void {
      mediaState = state;
      if (state === "connecting") {
        videoReady = false;
        playbackPosition = null;
        setHidden(element("video-alert"), true);
        overlay.draw(null);
        renderPlaybackProgress();
      }
      renderVideo();
    },
    dispose(): void {
      latest = null;
      videoReady = false;
      mediaState = "idle";
      playbackPosition = null;
      playbackFps = null;
      text("monitor-fps", fpsSummary(null, undefined, i18n));
      setHidden(element("video-alert"), true);
      overlay.draw(null);
      renderPlaybackProgress();
      renderVideo();
    },
  };
}
