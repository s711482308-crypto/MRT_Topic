import { I18n, savedLocale } from "../shared/localization/i18n";
import { isPlaybackReady, isRunActive } from "../shared/status";
import type { Run } from "../shared/types/api";
import type { Locale } from "../shared/types/ui";
import { createSourcePanel } from "../features/sources/presentation/source-panel";
import { createSourceController } from "../features/sources/application/source-controller";
import { createMonitorPanel } from "../features/monitoring/presentation/monitor-panel";
import { createBatchMonitor } from "../features/monitoring/presentation/group-monitor";
import { ThemeManager } from "../shared/theming/theme";
import { elementsById, setHidden, setText, textElement } from "../shared/dom";
import { createPipelineEditor } from "../features/workflow/application/pipeline-editor";
import { workbenchMarkup } from "./shell";
import { createAnalysisController } from "./analysis-controller";



export async function createWorkbench(mount: HTMLElement): Promise<void> {
  mount.innerHTML = workbenchMarkup;
  const root = mount.querySelector<HTMLElement>("#mrt-app")!;
  const i18n = new I18n();
  const theme = new ThemeManager();
  const themeReady = theme.initialize(root);
  const element = elementsById(root);
  let workflowVisible = false;

  const sourceController = createSourceController({
    changed: render,
    clearError: () => analysis.clearError(),
    error: (error) => analysis.showError(error),
    resync: () => analysis.resync(),
  });
  const analysis = createAnalysisController(sourceController, {
    changed: render,
    pipelineChanged: (revision) => pipelineEditor.observeRevision(revision),
  });
  const sourcePanel = createSourcePanel(root.querySelector<HTMLElement>(".source-panel")!, i18n, sourceController);
  const monitor = createMonitorPanel(root.querySelector<HTMLElement>(".monitor-panel")!, i18n, () => void analysis.start(), () => void analysis.stop());
  const batchMonitor = createBatchMonitor(monitor.batchRoot, i18n, {
    select: (id) => sourceController.select(id),
    position(runId, position): void {
      if (!analysis.state.suspended && viewedRun()?.id === runId) monitor.setPlaybackPosition(position);
    },
    fps(runId, value): void {
      if (!analysis.state.suspended && viewedRun()?.id === runId) monitor.setPlaybackFps(value);
    },
    state() { if (!analysis.state.suspended) renderMonitors(); },
  });
  const pipelineEditor = createPipelineEditor(element("pipeline-editor"), i18n, () => analysis.resync());

  function viewedRun(): Run | null {
    return analysis.state.batch?.runs.find((entry) => entry.source_id === sourceController.selectedId) ?? null;
  }
  function runsActive(): boolean { return analysis.state.active; }
  function errorMessage(code: string): string {
    const aliases: Record<string, string> = { upload_too_large: "file_too_large", run_already_active: "active_run", model_not_found: "model_missing", unsupported_video: "unsupported_format", invalid_source: "invalid_video" };
    const normalized = code.toLowerCase();
    const key = `error_${aliases[normalized] ?? normalized}`;
    return i18n.t(i18n.has(key) ? key : "error_request", { max: analysis.state.status?.max_upload_mb ?? 1024 });
  }
  function render(): void {
    if (analysis.state.suspended) return;
    const { batch, connected, batchStopRequested } = analysis.state;
    element("connection").className = `connection ${connected ? "online" : "offline"}`;
    setText(element("connection"), i18n.t(connected ? "online" : "offline"));
    const diagnostic = analysis.state.status?.pipeline_error;
    const diagnosticElement = element("pipeline-diagnostic");
    setHidden(diagnosticElement, !diagnostic);
    setText(diagnosticElement, diagnostic ? i18n.t("pipelineRepairNeeded", { detail: diagnostic.detail }) : "");
    batchMonitor.update(batch, sourceController.state.sources, sourceController.selectedId, batchStopRequested);
    renderMonitors();
  }
  function renderMonitors(): void {
    const { batch, status, connected, pending, notification, batchStopRequested } = analysis.state;
    const current = viewedRun();
    const playingSourceIds = batchMonitor.playingSourceIds(batch);
    monitor.update({
      run: current, source: sourceController.selected, status, busy: runsActive(), pending,
      sourceBusy: sourceController.busy, connected, notification: notification ? errorMessage(notification) : "",
      hasBatch: !!batch, batchStopRequested, playing: playingSourceIds.length > 0 || !!batch?.runs.some(isPlaybackReady),
      playbackFps: current ? batchMonitor.playbackFps(current.id) : null,
      playbackPosition: current ? batchMonitor.playbackPosition(current.id) : null,
      checkedSourceCount: sourceController.state.checkedSourceIds.length,
    });
    sourcePanel.update({
      activeSourceIds: batch?.runs.filter(isRunActive).map((entry) => entry.source_id) ?? [],
      playingSourceIds,
      selectionLocked: runsActive() || pending,
      maxUploadMb: status?.max_upload_mb ?? 1024,
      videoExtensions: status?.video_extensions ?? [],
    });
    renderView(playingSourceIds.length > 0);
  }
  function renderView(playing: boolean): void {
    const cameraFeedback = sourceController.state.addingCamera || !!sourceController.state.cameraError;
    root.classList.toggle("workflow-open", workflowVisible);
    root.classList.toggle("camera-feedback-open", cameraFeedback);
    element("pipeline-editor").hidden = !workflowVisible;
    element("monitor-workbench").hidden = workflowVisible && !runsActive() && !playing && !cameraFeedback;
    for (const [id, selected] of [["monitor-tab", !workflowVisible], ["pipeline-tab", workflowVisible]] as const) {
      element(id).setAttribute("aria-selected", String(selected));
      element(id).tabIndex = selected ? 0 : -1;
    }
    pipelineEditor.update(runsActive(), workflowVisible);
  }
  element<HTMLSelectElement>("locale").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await i18n.load(select.value as Locale); i18n.apply(root); render(); batchMonitor.redraw(); pipelineEditor.localeChanged(); }
    finally { select.disabled = false; }
  });
  element<HTMLSelectElement>("theme").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await theme.apply(root, select.value); select.value = theme.current; batchMonitor.redraw(); }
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
    batchMonitor.close();
    pipelineEditor.suspend();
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
