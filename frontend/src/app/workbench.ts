import { api, ApiError } from "../shared/http/api";
import { I18n, savedLocale } from "../shared/localization/i18n";
import { isPlaybackReady, isRunActive } from "../shared/status";
import type { Run, ServiceStatus } from "../shared/types/api";
import type { Locale } from "../shared/types/ui";
import { createSourcePanel, sourcePanelMarkup } from "../features/sources/presentation/source-panel";
import { createSourceController } from "../features/sources/application/source-controller";
import { createMonitorPanel, monitorPanelMarkup } from "../features/monitoring/presentation/monitor-panel";
import { createInspector, inspectorMarkup } from "../features/monitoring/presentation/inspector";
import { ThemeManager } from "../shared/theming/theme";
import { textElement } from "../shared/dom";
import { preferenceSelectMarkup } from "../shared/presentation/controls";
import { RunMediaClient } from "../features/monitoring/application/media-client";
import { presentedAnalysis } from "../features/monitoring/application/presented-analysis";
import type { FrameMetadata } from "../shared/types/media";

const markup = String.raw`<div id="mrt-app">
    <header class="topbar">
      <a class="brand" href="/" data-i18n-aria="brandName"><span class="brand-icon" aria-hidden="true" data-i18n="brandSymbol"></span><strong><span data-i18n="brandPrimary"></span> <span class="brand-secondary" data-i18n="brandSecondary"></span></strong></a>
      <div class="topbar-actions"><span id="connection" class="connection" role="status"></span>${preferenceSelectMarkup("theme", "themeControl")}${preferenceSelectMarkup("locale", "language", [{ value: "zh-TW", labelKey: "languageZhTW" }, { value: "en", labelKey: "languageEn" }])}</div>
    </header>

    <div class="workbench">
      ${sourcePanelMarkup}

      ${monitorPanelMarkup}

      ${inspectorMarkup}
    </div>
  </div>`;

export async function createWorkbench(mount: HTMLElement): Promise<void> {
  mount.innerHTML = markup;
  const root = mount.querySelector<HTMLElement>("#mrt-app")!;
  const i18n = new I18n();
  const theme = new ThemeManager();
  const themeReady = theme.initialize(root);
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string): void => { element(id).textContent = value; };
  let run: Run | null = null;
  let status: ServiceStatus | null = null;
  let connected = false;
  let actionPending = false;
  let notificationCode = "";
  let lastStatusRead = 0;
  let suspended = false;
  let pollTimer: number | undefined;
  let pollController: AbortController | null = null;
  let pollGeneration = 0;
  let runRevision = 0;
  let initialSelectionPending = true;
  let mediaRunId = "";
  let mediaRetryAt = 0;
  let mediaFailures = 0;
  let mediaPlaybackActive = false;
  let currentDisplayedFrame: FrameMetadata | null = null;

  const sourceController = createSourceController({
    changed: render,
    clearError: () => { notificationCode = ""; },
    error: showError,
    removed: (id) => { if (run?.source_id === id) { runRevision++; run = null; } },
    succeeded: () => { connected = true; },
  });
  const sourcePanel = createSourcePanel(root.querySelector<HTMLElement>(".source-panel")!, i18n, sourceController);
  const monitor = createMonitorPanel(root.querySelector<HTMLElement>(".monitor-panel")!, i18n, () => void startRun(), () => void stopRun());
  const inspector = createInspector(root.querySelector<HTMLElement>(".inspector-panel")!, i18n);
  const media = new RunMediaClient(monitor.video, {
    onUpdate(next): void {
      if (suspended || actionPending || next.id !== run?.id) return;
      runRevision++;
      run = next;
      render();
    },
    onState(state): void {
      if (state === "connecting") currentDisplayedFrame = null;
      monitor.setMediaState(state);
      mediaPlaybackActive = !!viewedRun() && ["connecting", "connected", "buffering", "updates_disconnected"].includes(state);
      renderSources();
      if (["offer_failed", "peer_failed"].includes(state)) {
        mediaFailures++;
        mediaRetryAt = Date.now() + 3000;
      }
    },
    onFrame(frame): void {
      if (suspended || !viewedRun()) return;
      currentDisplayedFrame = frame?.run_id === run?.id ? frame : null;
      monitor.drawFrame(currentDisplayedFrame);
    },
    onFps: monitor.setDisplayFps,
  });

  function viewedRun(): Run | null { return run?.source_id === sourceController.selectedId ? run : null; }
  function showError(error: unknown): void {
    notificationCode = error instanceof ApiError ? error.code : "request";
    if (notificationCode === "connection") connected = false;
    render();
  }
  function errorMessage(code: string): string {
    const aliases: Record<string, string> = { upload_too_large: "file_too_large", run_already_active: "active_run", model_not_found: "model_missing", unsupported_video: "unsupported_format", invalid_source: "invalid_video" };
    const normalized = code.toLowerCase();
    const key = `error_${aliases[normalized] ?? normalized}`;
    return i18n.t(i18n.has(key) ? key : "error_request", { max: status?.max_upload_mb ?? 1024 });
  }
  function render(): void {
    if (suspended) return;
    const current = viewedRun();
    if (currentDisplayedFrame?.run_id !== current?.id) currentDisplayedFrame = null;
    const presentation = presentedAnalysis(current, currentDisplayedFrame);
    const errorCode = notificationCode || current?.error?.code || "";
    element("connection").className = `connection ${connected ? "online" : "offline"}`;
    text("connection", i18n.t(connected ? "online" : "offline"));
    renderSources();
    monitor.update({ run: current, presentation, source: sourceController.selected, status, busy: isRunActive(run), pending: actionPending, sourceBusy: sourceController.busy, connected, notification: errorCode ? errorMessage(errorCode) : "" });
    inspector.update(presentation);
    syncMedia(current);
  }
  function renderSources(): void {
    sourcePanel.update({ activeSourceId: run?.source_id ?? null, runActive: isRunActive(run), playing: mediaPlaybackActive, maxUploadMb: status?.max_upload_mb ?? 1024 });
  }
  function syncMedia(current: Run | null): void {
    if (!current) {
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
      mediaFailures = 0;
      mediaRetryAt = 0;
      void media.connect(current.id);
    } else if (isPlaybackReady(current) && mediaRetryAt && Date.now() >= mediaRetryAt && mediaFailures < 3) {
      mediaRetryAt = 0;
      void media.connect(current.id);
    }
  }
  async function startRun(): Promise<void> {
    if (!sourceController.selectedId || isRunActive(run) || actionPending || sourceController.busy) return;
    actionPending = true;
    runRevision++;
    notificationCode = "";
    render();
    try {
      run = await api<Run>("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_id: sourceController.selectedId, ...monitor.settings() }),
      });
      connected = true;
    } catch (error) { showError(error); }
    finally { actionPending = false; render(); }
  }
  async function stopRun(): Promise<void> {
    const current = viewedRun();
    if (!current || !isRunActive(current) || actionPending) return;
    actionPending = true;
    runRevision++;
    notificationCode = "";
    render();
    try { run = await api<Run>(`/api/runs/${encodeURIComponent(current.id)}/stop`, { method: "POST" }); }
    catch (error) { showError(error); }
    finally { actionPending = false; render(); }
  }
  async function poll(): Promise<void> {
    if (suspended) return;
    const generation = pollGeneration;
    const controller = new AbortController();
    pollController = controller;
    const isCurrent = (): boolean => !suspended && generation === pollGeneration;
    try {
      if (!status || Date.now() - lastStatusRead > 10_000) {
        const nextStatus = await api<ServiceStatus>("/api/status", { signal: controller.signal });
        if (!isCurrent()) return;
        await sourceController.refresh(controller.signal);
        if (!isCurrent()) return;
        status = nextStatus;
        lastStatusRead = Date.now();
      }
      const revision = runRevision;
      if (!actionPending && !media.updatesConnected) {
        const nextRun = await api<Run | null>("/api/runs/current", { signal: controller.signal });
        if (!isCurrent()) return;
        // An older GET must not overwrite a newer start/stop response.
        if (revision === runRevision && !actionPending) {
          run = nextRun;
          if (initialSelectionPending) {
            if (run) sourceController.select(run.source_id, false);
            initialSelectionPending = false;
          }
        }
      }
      connected = true;
      if (notificationCode === "connection") notificationCode = "";
    } catch {
      if (!isCurrent() || controller.signal.aborted) return;
      connected = false;
      if (!notificationCode) notificationCode = "connection";
    } finally {
      if (pollController === controller) pollController = null;
      if (isCurrent()) {
        render();
        pollTimer = window.setTimeout(() => void poll(), connected && !media.updatesConnected ? 700 : 2500);
      }
    }
  }

  element<HTMLSelectElement>("locale").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await i18n.load(select.value as Locale); i18n.apply(root); render(); monitor.redraw(); }
    finally { select.disabled = false; }
  });
  element<HTMLSelectElement>("theme").addEventListener("change", async (event) => {
    const select = event.target as HTMLSelectElement;
    select.disabled = true;
    try { await theme.apply(root, select.value); select.value = theme.current; monitor.redraw(); }
    finally { select.disabled = false; }
  });
  window.addEventListener("pagehide", () => {
    suspended = true;
    pollGeneration++;
    window.clearTimeout(pollTimer);
    pollController?.abort();
    media.close();
    currentDisplayedFrame = null;
    mediaRunId = "";
    monitor.dispose();
  });
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted || !suspended) return;
    suspended = false;
    lastStatusRead = 0;
    render();
    void poll();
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
  void poll();
}
