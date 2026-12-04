import { I18n, savedLocale } from "../shared/localization/i18n";
import { isPlaybackReady, isRunActive } from "../shared/status";
import type { Run } from "../shared/types/api";
import type { Locale } from "../shared/types/ui";
import { createSourcePanel } from "../features/sources/presentation/source-panel";
import { createSourceController } from "../features/sources/application/source-controller";
import { createMonitorPanel } from "../features/monitoring/presentation/monitor-panel";
import { createGroupMonitor } from "../features/monitoring/presentation/group-monitor";
import { ThemeManager } from "../shared/theming/theme";
import { textElement } from "../shared/dom";
import { RunMediaClient } from "../features/monitoring/application/media-client";
import type { FrameMetadata } from "../features/monitoring/domain/types";
import { createPipelineEditor } from "../features/workflow/application/pipeline-editor";
import { workbenchMarkup } from "./shell";
import { createAnalysisController } from "./analysis-controller";



export async function createWorkbench(mount: HTMLElement): Promise<void> {
  mount.innerHTML = workbenchMarkup;
  const root = mount.querySelector<HTMLElement>("#mrt-app")!;
  const i18n = new I18n();
  const theme = new ThemeManager();
  const themeReady = theme.initialize(root);
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string): void => { element(id).textContent = value; };
  let mediaRunId = "";
  let mediaPlaybackActive = false;
  let currentDisplayedFrame: FrameMetadata | null = null;
  let workflowVisible = false;

  const sourceController = createSourceController({
    changed: render,
    clearError: () => analysis.clearError(),
    error: (error) => analysis.showError(error),
    removed: (id) => analysis.removed(id),
    resync: () => analysis.resync(),
  });
  const analysis = createAnalysisController(sourceController, {
    changed: render,
    pipelineChanged: (revision) => pipelineEditor.observeRevision(revision),
  });
  const sourcePanel = createSourcePanel(root.querySelector<HTMLElement>(".source-panel")!, i18n, sourceController);
  const monitor = createMonitorPanel(root.querySelector<HTMLElement>(".monitor-panel")!, i18n, () => void analysis.start(), () => void analysis.stop());
  const groupMonitor = createGroupMonitor(monitor.groupRoot, i18n, {
    select: (id) => sourceController.select(id),
    frame(runId, frame): void {
      if (analysis.state.suspended || viewedRun()?.id !== runId) return;
      currentDisplayedFrame = frame;
      monitor.drawFrame(frame);
      renderPresentation();
    },
    fps(runId, value) { if (viewedRun()?.id === runId) monitor.setPlaybackFps(value); },
    state() { renderSources(); renderPresentation(); },
  });
  const media = new RunMediaClient(monitor.video, {
    onPlaybackFps: (value) => monitor.setPlaybackFps(value),
    onState(state): void {
      if (state === "connecting") currentDisplayedFrame = null;
      monitor.setMediaState(state);
      mediaPlaybackActive = !!viewedRun() && ["connecting", "connected", "buffering"].includes(state);
      renderSources();
    },
    onFrame(frame): void {
      if (analysis.state.suspended || analysis.state.batch || !viewedRun()) return;
      currentDisplayedFrame = frame?.run_id === analysis.state.run?.id ? frame : null;
      monitor.drawFrame(currentDisplayedFrame);
      renderPresentation();
    },
  });
  const pipelineEditor = createPipelineEditor(element("pipeline-editor"), i18n, () => analysis.resync());

  function viewedRun(): Run | null {
    const { batch, run } = analysis.state;
    return batch ? batch.runs.find((entry) => entry.source_id === sourceController.selectedId) ?? null
      : run?.source_id === sourceController.selectedId ? run : null;
  }
  function runsActive(): boolean { return analysis.state.active; }
  function errorMessage(code: string): string {
    const aliases: Record<string, string> = { upload_too_large: "file_too_large", run_already_active: "active_run", model_not_found: "model_missing", unsupported_video: "unsupported_format", invalid_source: "invalid_video" };
    const normalized = code.toLowerCase();
    const key = `error_${aliases[normalized] ?? normalized}`;
    return i18n.t(i18n.has(key) ? key : "error_request", { max: code === "invalid_tracking_sources" ? analysis.state.status?.max_tracking_sources ?? 4 : analysis.state.status?.max_upload_mb ?? 1024 });
  }
  function render(): void {
    if (analysis.state.suspended) return;
    const { batch: group, connected } = analysis.state;
    const current = viewedRun();
    if (group) currentDisplayedFrame = current ? groupMonitor.frame(current.id) : null;
    if (currentDisplayedFrame?.run_id !== current?.id) currentDisplayedFrame = null;
    element("connection").className = `connection ${connected ? "online" : "offline"}`;
    text("connection", i18n.t(connected ? "online" : "offline"));
    renderSources();
    renderPresentation();
    groupMonitor.update(group, sourceController.state.sources, sourceController.selectedId, analysis.state.batchStopRequested);
    syncMedia(current);
  }
  function renderPresentation(): void {
    const { batch: group, status, connected, pending: actionPending, notification: notificationCode, batchStopRequested } = analysis.state;
    const current = viewedRun();
    const errorCode = notificationCode || current?.error?.code || "";
    monitor.update({ run: current, source: sourceController.selected, status, busy: runsActive(), pending: actionPending, sourceBusy: sourceController.busy, connected, notification: errorCode ? errorMessage(errorCode) : "", groupMode: !!group, batchStopRequested, playing: !!group && (groupMonitor.playingSourceIds(group).length > 0 || group.runs.some(isPlaybackReady)), checkedSourceCount: sourceController.state.checkedSourceIds.length });
    if (group) monitor.setPlaybackFps(current ? groupMonitor.playbackFps(current.id) : null);
  }
  function renderSources(): void {
    const { run, batch: group, status, pending } = analysis.state;
    sourcePanel.update({
      activeSourceId: run?.source_id ?? null, runActive: runsActive(), playing: mediaPlaybackActive,
      activeSourceIds: group ? group.runs.filter(isRunActive).map((entry) => entry.source_id) : undefined,
      playingSourceIds: group ? groupMonitor.playingSourceIds(group) : undefined,
      selectionLocked: runsActive() || pending,
      maxUploadMb: status?.max_upload_mb ?? 1024,
    });
    renderView();
  }
  function renderView(): void {
    const group = analysis.state.batch;
    const cameraFeedback = sourceController.state.addingCamera || !!sourceController.state.cameraError;
    root.classList.toggle("workflow-open", workflowVisible);
    root.classList.toggle("camera-feedback-open", cameraFeedback);
    element("pipeline-editor").hidden = !workflowVisible;
    const playing = group ? groupMonitor.playingSourceIds(group).length > 0 : mediaPlaybackActive;
    element("monitor-workbench").hidden = workflowVisible && !runsActive() && !playing && !cameraFeedback;
    for (const [id, selected] of [["monitor-tab", !workflowVisible], ["pipeline-tab", workflowVisible]] as const) {
      element(id).setAttribute("aria-selected", String(selected));
      element(id).tabIndex = selected ? 0 : -1;
    }
    pipelineEditor.update(runsActive(), workflowVisible);
  }
  function syncMedia(current: Run | null): void {
    if (analysis.state.batch) {
      if (mediaRunId) media.close();
      mediaRunId = "";
      return;
    }
    if (!current || current.playback_cancelled) {
      if (mediaRunId) media.close();
      mediaRunId = "";
      return;
    }
    if (mediaRunId && current.id !== mediaRunId) {
      media.close();
      mediaRunId = "";
    }
    if (current.id !== mediaRunId) {
      if (!isPlaybackReady(current)) return;
      mediaRunId = current.id;
      void media.connect(current.id);
    }
  }
  element<HTMLSelectElement>("locale").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await i18n.load(select.value as Locale); i18n.apply(root); render(); monitor.redraw(); groupMonitor.redraw(); pipelineEditor.localeChanged(); }
    finally { select.disabled = false; }
  });
  element<HTMLSelectElement>("theme").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await theme.apply(root, select.value); select.value = theme.current; monitor.redraw(); groupMonitor.redraw(); }
    finally { select.disabled = false; }
  });
  const appearance = element<HTMLDetailsElement>("appearance-settings");
  document.addEventListener("pointerdown", (event) => { if (event.target instanceof Node && !appearance.contains(event.target)) appearance.open = false; });
  appearance.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); appearance.open = false; appearance.querySelector<HTMLElement>("summary")?.focus(); } });
  element("monitor-tab").addEventListener("click", () => { workflowVisible = false; render(); });
  element("pipeline-tab").addEventListener("click", () => { workflowVisible = true; render(); pipelineEditor.open(); });
  root.querySelector<HTMLElement>(".view-tabs")!.addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" ? "monitor-tab" : event.key === "End" ? "pipeline-tab" : workflowVisible ? "monitor-tab" : "pipeline-tab";
    element(next).click(); element(next).focus();
  });
  window.addEventListener("pagehide", () => {
    analysis.suspend();
    media.close();
    groupMonitor.close();
    pipelineEditor.suspend();
    currentDisplayedFrame = null;
    mediaRunId = "";
    monitor.dispose();
  });
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted || !analysis.state.suspended) return;
    analysis.resume();
    render();
    if (workflowVisible) pipelineEditor.open();
  });
  await Promise.all([i18n.load(savedLocale()), themeReady]);
  element<HTMLSelectElement>("theme").replaceChildren(...theme.themes.map((entry) => {
    const option = textElement("option", "");
    option.value = entry.id;
    option.dataset.i18n = entry.labelKey;
    return option;
  }));
  element<HTMLSelectElement>("theme").value = theme.current;
  element<HTMLSelectElement>("locale").value = i18n.locale;
  i18n.apply(root);
  render();
  analysis.connect();
}
