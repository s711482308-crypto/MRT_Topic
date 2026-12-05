import { api, ApiError } from "../shared/http/api";
import { isPlaybackReady, isRunActive } from "../shared/status";
import type { AnalysisBatch, ServiceStatus, WorkbenchMessage } from "../shared/types/api";
import type { SourceController } from "../features/sources/domain/types";
import { WorkbenchUpdates } from "./workbench-updates";

interface AnalysisCallbacks {
  changed(): void;
  pipelineChanged(revision: string | null): void;
}

/** Own commands and authoritative pushed state; media has an independent lifetime. */
export function createAnalysisController(sources: SourceController, callbacks: AnalysisCallbacks) {
  let batch: AnalysisBatch | null = null;
  let status: ServiceStatus | null = null;
  let connected = false, pending = false, suspended = false;
  let stoppingBatchId: string | null = null;
  let notification = "", generation = 0;
  let initialSelection = true;
  let syncRequest: string | null = null;
  const active = (): boolean => batch?.runs.some(isRunActive) ?? false;
  const batchStopRequested = (): boolean => !!batch && (stoppingBatchId === batch.id
    || batch.runs.some((entry) => entry.playback_cancelled === true));
  const changed = (): void => { if (!suspended) callbacks.changed(); };
  const updates = new WorkbenchUpdates({
    message: receive,
    disconnected() { connected = false; if (!notification) notification = "connection"; changed(); },
  });

  function receive(message: WorkbenchMessage): void {
    if (suspended || pending) return;
    if (syncRequest && (message.type !== "snapshot" || message.request_id !== syncRequest)) return;
    if (message.type === "snapshot") { syncRequest = null; stoppingBatchId = null; }
    if ("sources" in message && message.sources) sources.applySources(message.sources);
    if ("status" in message && message.status) status = message.status;
    if ("batch" in message) batch = message.batch ?? null;
    if (message.type === "update" && message.runs && batch) {
      const next = new Map(message.runs.map((entry) => [entry.id, entry]));
      batch = { ...batch, runs: batch.runs.map((entry) => next.get(entry.id) ?? entry) };
    }
    if (initialSelection) {
      const restored = batch?.runs.map((entry) => entry.source_id) ?? [];
      if (restored.length) { sources.select(restored[0], false); sources.setCheckedSources(restored); }
      initialSelection = false;
    }
    connected = true;
    if (notification === "connection") notification = "";
    if ("pipeline_revision" in message) callbacks.pipelineChanged(message.pipeline_revision ?? null);
    changed();
  }

  function synchronize(): void { if (!suspended) syncRequest = updates.requestSync(); }
  function showError(error: unknown): void {
    notification = error instanceof ApiError ? error.code : "request";
    changed();
  }
  async function start(): Promise<void> {
    if (!sources.state.checkedSourceIds.length || active() || pending || sources.busy) return;
    pending = true; notification = ""; changed();
    const observed = generation;
    try {
      const next = await api<AnalysisBatch>("/api/runs/batch", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_ids: sources.state.checkedSourceIds }),
      });
      if (suspended || observed !== generation) return;
      batch = next; stoppingBatchId = null;
      if (!next.runs.some((entry) => entry.source_id === sources.selectedId)) sources.select(next.runs[0].source_id, false);
    } catch (error) { if (!suspended && observed === generation) showError(error); }
    finally {
      if (!suspended && observed === generation) { pending = false; synchronize(); changed(); }
    }
  }
  async function stop(): Promise<void> {
    if (!batch || (!active() && !batch.runs.some(isPlaybackReady)) || pending) return;
    pending = true; stoppingBatchId = batch.id; notification = ""; changed();
    const observed = generation;
    try {
      const next = await api<AnalysisBatch>("/api/runs/batch/stop", { method: "POST" });
      if (!suspended && observed === generation) batch = next;
    } catch (error) { if (!suspended && observed === generation) showError(error); }
    finally {
      if (!suspended && observed === generation) { pending = false; synchronize(); changed(); }
    }
  }
  function suspend(): void {
    suspended = true; generation++; pending = false; syncRequest = null; connected = false; updates.suspend();
  }
  return {
    start, stop, showError, suspend,
    connect(): void { if (!suspended) updates.connect(); },
    get state() { return { batch, status, connected, pending, suspended, notification, active: active(), batchStopRequested: batchStopRequested() }; },
    clearError(): void { notification = ""; },
    resync: synchronize,
    resume(): void { if (suspended) { suspended = false; generation++; updates.connect(); } },
  };
}
