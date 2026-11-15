import type { I18n } from "../../../shared/localization/i18n";
import { isRunActive } from "../../../shared/status";
import { canonicalAlertLevel } from "../../../shared/status";
import { AnalysisOverlay } from "./overlay";
import type { FrameMetadata, MediaConnectionState } from "../../../shared/types/media";
import type { MonitorContext } from "../../../shared/types/workbench";
import { buttonMarkup } from "../../../shared/presentation/controls";
import { count, videoTime } from "../../../shared/format";

export const monitorPanelMarkup = String.raw`<main class="monitor-panel">
        <div class="monitor-heading"><div><h1 data-i18n="monitorTitle"></h1></div><span id="run-state" class="state-badge" data-state="idle"></span></div>
        <div id="notification" class="notification" role="alert" hidden></div>
        <section class="video-card" data-i18n-aria="videoMonitor">
          <div class="video-toolbar"><span id="active-source" class="active-source"></span><span id="media-message" class="media-message"></span></div>
          <div class="video-stage" id="video-stage"><video id="video" autoplay muted playsinline data-i18n-aria="videoMonitor" hidden></video><canvas id="overlay" aria-hidden="true"></canvas><div id="video-placeholder" class="video-placeholder"><span class="frame-icon" aria-hidden="true"></span><strong id="placeholder-title"></strong><p id="placeholder-detail"></p></div><span id="video-alert" class="video-alert" hidden></span><div class="video-metrics"><span><span data-i18n="displayFps"></span><b id="display-fps">—</b></span><span><span data-i18n="inferenceFps"></span><b id="inference-fps">—</b></span></div></div>
          <div class="timeline" id="timeline"><progress id="video-progress" value="0" max="1" data-i18n-aria="videoProgress"></progress><div><span id="video-time">00:00 / 00:00</span><span id="frame-progress"></span></div></div>
          <div class="transport"><div class="transport-actions">${buttonMarkup({ id: "start", labelKey: "startAnalysis", icon: "▶", primary: true })}${buttonMarkup({ id: "stop", labelKey: "stopAnalysis", icon: "■", disabled: true })}</div><span id="processing-info"></span></div>
        </section>

        <section class="metrics" data-i18n-aria="analysisSummary"><div><span data-i18n="peopleInFrame"></span><strong id="people-count">—</strong></div><div><span data-i18n="objectsInFrame"></span><strong id="object-count">—</strong></div><div><span data-i18n="markedPeople"></span><strong id="marked-count">—</strong></div><div><span data-i18n="currentLevel"></span><strong id="current-level" class="level-text"></strong></div></section>

        <section class="settings-card" aria-labelledby="settings-heading"><div class="section-title"><h2 id="settings-heading" data-i18n="inferenceSettings"></h2><span data-i18n="appliesNextRun"></span></div><div class="settings-fields"><label for="confidence"><span data-i18n="confidence"></span><div class="range-field"><input id="confidence" type="range" min="0.05" max="0.95" step="0.01"><output id="confidence-value" for="confidence">—</output></div></label><label for="frame-stride"><span data-i18n="frameStride"></span><select id="frame-stride"><option value="1" data-i18n="stride1"></option><option value="2" data-i18n="stride2" selected></option><option value="3" data-i18n="stride3"></option><option value="5" data-i18n="stride5"></option></select></label></div></section>

        <section class="module-card" aria-labelledby="modules-heading"><div class="section-title"><h2 id="modules-heading" data-i18n="modules"></h2><span id="model-name"></span></div><div class="module-list"><div><span data-i18n="personDetection"></span><span class="module-state" id="person-module"></span></div><div><span data-i18n="holderAssociation"></span><span class="module-state" id="holder-module"></span></div><div><span data-i18n="reidModule"></span><span class="module-state" id="reid-module"></span></div><div><span data-i18n="actionModule"></span><span class="module-state" id="action-module"></span></div></div></section>
      </main>`;


export function createMonitorPanel(root: HTMLElement, i18n: I18n, onStart: () => void, onStop: () => void) {
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string | number): void => { element(id).textContent = String(value); };
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  const video = element<HTMLVideoElement>("video");
  const playbackProgress = element<HTMLProgressElement>("video-progress");
  const playbackTime = element("video-time");
  const playbackFrames = element("frame-progress");
  const overlay = new AnalysisOverlay(element<HTMLCanvasElement>("overlay"), video, root.closest<HTMLElement>("#mrt-app") ?? root, t);
  let latest: MonitorContext | null = null;
  let videoReady = false;
  let mediaState: MediaConnectionState = "idle";
  let confidenceInitialized = false;
  let confidenceEdited = false;
  let playbackPosition: { time: number; sequence: number } | null = null;

  function renderVideo(): void {
    const current = latest?.run;
    const source = latest?.source;
    video.hidden = !videoReady;
    element("video-placeholder").hidden = videoReady;
    let title = source ? "readyTitle" : "placeholderTitle";
    let detail = source?.kind === "camera" ? "cameraReadyDetail" : source ? "readyDetail" : "placeholderDetail";
    if (current?.state === "failed") { title = "failedTitle"; detail = "failedDetail"; }
    else if (current?.state === "completed") { title = "completedTitle"; detail = "completedDetail"; }
    else if (current?.state === "stopped" || current?.state === "stopping") { title = "stoppedTitle"; detail = "stoppedDetail"; }
    if (isRunActive(current ?? null)) { title = "analyzingTitle"; detail = "analyzingBeforePlayback"; }
    if (source?.kind === "camera" && current?.state === "stopping") { title = "finishingTitle"; detail = "finishingCameraDetail"; }
    const error = ["unsupported", "offer_failed", "peer_failed", "updates_disconnected", "clock_unavailable"].includes(mediaState);
    text("media-message", error || mediaState === "buffering" ? t(`media_${mediaState}`) : "");
    if (error && !videoReady) { title = "mediaErrorTitle"; detail = `media_${mediaState}`; }
    text("placeholder-title", t(title));
    text("placeholder-detail", t(detail));
  }

  function moduleState(id: string, enabled: boolean, custom?: string): void {
    const badge = element(id);
    badge.textContent = custom ?? t(enabled ? "enabled" : "unavailable");
    badge.classList.toggle("enabled", enabled);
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
    if (playbackTime.textContent !== timeText) playbackTime.textContent = timeText;
    playbackProgress.hidden = knownTotal === null;
    playbackProgress.max = knownTotal ?? 1;
    playbackProgress.value = position?.sequence ?? 0;
    const frameText = current ? t(knownTotal === null ? "playedFrames" : "frameProgress", {
      current: count(position?.sequence ?? 0, i18n.locale), total: count(knownTotal ?? 0, i18n.locale),
    }) : "";
    if (playbackFrames.textContent !== frameText) playbackFrames.textContent = frameText;
  }

  function update(context: MonitorContext): void {
    if (!context.run || latest?.run?.id !== context.run.id) {
      videoReady = false;
      mediaState = "idle";
      playbackPosition = null;
      element("video-alert").hidden = true;
      overlay.draw(null);
    }
    latest = context;
    const { run: current, presentation, source: selected, busy, pending: actionPending, connected, status } = context;
    const confidence = status?.defaults?.confidence;
    if (!confidenceInitialized && !confidenceEdited && typeof confidence === "number" && Number.isFinite(confidence)) {
      element<HTMLInputElement>("confidence").value = String(confidence);
      text("confidence-value", Number(element<HTMLInputElement>("confidence").value).toFixed(2));
      confidenceInitialized = true;
    }
    const state = current?.state ?? "idle";
    text("active-source", selected?.name ?? t("noSelectedSource"));
    text("run-state", t(`state_${state}`));
    element("run-state").dataset.state = state;
    element<HTMLButtonElement>("start").disabled = !selected || busy || actionPending || context.sourceBusy || !connected || !status?.model.available;
    element<HTMLButtonElement>("start").title = busy && !isRunActive(current) ? t("anotherRunActive") : "";
    element<HTMLButtonElement>("stop").disabled = !isRunActive(current) || current?.state === "stopping" || actionPending || !connected;
    const stopLabel = element<HTMLButtonElement>("stop").querySelector<HTMLElement>("[data-i18n]")!;
    stopLabel.dataset.i18n = selected?.kind === "camera" ? "finishCamera" : "stopAnalysis";
    stopLabel.textContent = t(stopLabel.dataset.i18n);
    const frameReady = !!presentation?.frameReady;
    text("people-count", frameReady ? presentation!.persons.length : "—");
    text("object-count", frameReady ? presentation!.objects.length : "—");
    text("marked-count", frameReady ? presentation!.persons.filter((person) => person.marked || person.holder).length : "—");
    const level = canonicalAlertLevel(presentation?.alert_level);
    const levelKey = level === "normal" ? "levelNormal" : level === "alert" ? "levelAlert" : level === "extreme" ? "levelExtreme" : "unknownLevel";
    const levelValues = { level: presentation?.alert_level ?? t("missingLevel") };
    text("current-level", t(frameReady ? levelKey : "notAnalyzed", levelValues));
    element("current-level").className = `level-text${frameReady && level ? ` ${level}` : ""}`;
    element("timeline").hidden = !selected;
    renderPlaybackProgress();
    const inferenceFps = current?.model_metrics?.detector_fps ?? (current?.processed_frames ? current.processing_fps : null);
    text("inference-fps", inferenceFps == null ? "—" : inferenceFps.toFixed(1));
    text("processing-info", busy && !current ? t("anotherRunActive") : current ? t(current.total_frames == null ? "analysisFrameCount" : "analysisFrameProgress", {
      current: count(current.processed_frames, i18n.locale), total: count(current.total_frames ?? 0, i18n.locale),
    }) : "");
    element("notification").hidden = !context.notification;
    text("notification", context.notification);
    const modelName = status?.model.name ?? t("modelPending");
    text("model-name", modelName);
    moduleState("person-module", !!status?.model.available && !!status.capabilities.person_detection);
    moduleState("holder-module", !!status?.model.available && !!status.capabilities.holder_association);
    moduleState("reid-module", !!status?.capabilities.reid);
    const action = presentation?.action ?? status?.action;
    let actionText = status?.capabilities.action_detection ? t("actionEnabled") : t("actionUnconfigured");
    if (action?.state === "warming_up") actionText = t("actionWarming", { current: action.buffered_frames, total: action.required_frames });
    else if (action?.state === "failed") actionText = t("actionFailed");
    moduleState("action-module", !!status?.capabilities.action_detection && action?.state !== "failed", actionText);
    renderVideo();
  }


  element<HTMLButtonElement>("start").addEventListener("click", onStart);
  element<HTMLButtonElement>("stop").addEventListener("click", onStop);
  element<HTMLInputElement>("confidence").addEventListener("input", (event) => {
    confidenceEdited = true;
    text("confidence-value", Number((event.target as HTMLInputElement).value).toFixed(2));
  });
  return {
    video,
    update,
    drawFrame(frame: FrameMetadata | null): void {
      if (!latest?.run) return;
      videoReady = true;
      video.hidden = false;
      element("video-placeholder").hidden = true;
      overlay.draw(frame);
      if (frame) {
        playbackPosition = { time: frame.source_timestamp, sequence: frame.sequence };
        renderPlaybackProgress();
      }
      const level = canonicalAlertLevel(frame?.alert_level);
      const alert = element("video-alert");
      alert.hidden = level !== "alert" && level !== "extreme";
      if (alert.dataset.level !== level) {
        alert.dataset.level = level ?? "";
        alert.className = `video-alert${level ? ` ${level}` : ""}`;
        alert.textContent = level === "extreme" ? t("levelExtreme") : level === "alert" ? t("levelAlert") : "";
      }
    },
    redraw: () => overlay.redraw(),
    setMediaState(state: MediaConnectionState): void {
      mediaState = state;
      if (state === "connecting") {
        videoReady = false;
        playbackPosition = null;
        element("video-alert").hidden = true;
        overlay.draw(null);
        renderPlaybackProgress();
      }
      renderVideo();
    },
    setDisplayFps(fps: number | null): void { text("display-fps", fps == null ? "—" : fps.toFixed(1)); },
    settings: () => ({ confidence: Number(element<HTMLInputElement>("confidence").value), frame_stride: Number(element<HTMLSelectElement>("frame-stride").value) }),
    dispose(): void {
      latest = null;
      videoReady = false;
      mediaState = "idle";
      playbackPosition = null;
      element("video-alert").hidden = true;
      overlay.draw(null);
      text("display-fps", "—");
      renderPlaybackProgress();
      renderVideo();
    },
  };
}
