import type { AnalysisBatch, Run, ServiceStatus, Source, WorkbenchMessage } from "../shared/types/api";

const RETRY_MAX_MS = 30_000;
const SYNC_TIMEOUT_MS = 15_000;
const RUN_STATES = ["starting", "running", "stopping", "stopped", "completed", "failed"];
const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const run = (value: unknown): value is Run => object(value) && typeof value.id === "string" && typeof value.source_id === "string"
  && typeof value.state === "string" && RUN_STATES.includes(value.state) && typeof value.processed_frames === "number"
  && Array.isArray(value.persons) && Array.isArray(value.objects) && Array.isArray(value.events);
const batch = (value: unknown): value is AnalysisBatch => object(value) && typeof value.id === "string"
  && Array.isArray(value.runs) && value.runs.every(run);
const status = (value: unknown): value is ServiceStatus => object(value) && object(value.model)
  && typeof value.model.available === "boolean" && object(value.capabilities)
  && Array.isArray(value.video_extensions) && value.video_extensions.every((entry) => typeof entry === "string");
const sources = (value: unknown): value is Source[] => Array.isArray(value) && value.every((item) => object(item)
  && typeof item.id === "string" && typeof item.name === "string" && typeof item.kind === "string" && ["video", "camera"].includes(item.kind));

function message(value: unknown): WorkbenchMessage | null {
  if (!object(value) || (value.type !== "snapshot" && value.type !== "update")) return null;
  const full = value.type === "snapshot";
  if ((full || "status" in value) && !status(value.status)) return null;
  if ((full || "sources" in value) && !sources(value.sources)) return null;
  if ((full || "batch" in value) && value.batch !== null && !batch(value.batch)) return null;
  if ((full || "pipeline_revision" in value) && value.pipeline_revision !== null && typeof value.pipeline_revision !== "string") return null;
  if ("runs" in value && (!Array.isArray(value.runs) || !value.runs.every(run))) return null;
  if ("request_id" in value && typeof value.request_id !== "string") return null;
  return value as unknown as WorkbenchMessage;
}

interface UpdateCallbacks {
  message(value: WorkbenchMessage): void;
  disconnected(): void;
}

/** One control connection; reconnect snapshots replace HTTP polling and media status sockets. */
export class WorkbenchUpdates {
  private socket: WebSocket | null = null;
  private retryTimer: number | null = null;
  private syncTimer: number | null = null;
  private retryDelay = 1000;
  private generation = 0;
  private sequence = 0;
  private started = false;
  private pendingSync: string | null = null;
  private sentSync: string | null = null;
  private syncQueued = false;

  constructor(private readonly callbacks: UpdateCallbacks) {}

  connect(): void {
    if (this.started) { this.ensureConnected(); return; }
    this.started = true;
    window.addEventListener("online", this.ensureConnected);
    window.addEventListener("focus", this.ensureConnected);
    this.open();
  }

  requestSync(): string {
    if (!this.syncQueued) this.pendingSync = String(++this.sequence);
    const identifier = this.pendingSync!;
    if (!this.syncQueued) {
      this.syncQueued = true;
      const generation = this.generation;
      queueMicrotask(() => {
        if (generation !== this.generation) return;
        this.syncQueued = false;
        this.sendSync();
      });
    }
    this.ensureConnected();
    return identifier;
  }

  private readonly ensureConnected = (): void => {
    if (!this.started || (this.socket && this.socket.readyState <= 1)) return;
    if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
    this.retryTimer = null;
    this.closeSocket();
    this.open();
  };

  private open(): void {
    if (!this.started || this.socket) return;
    const generation = this.generation;
    try {
      const url = new URL("/api/updates", window.location.href);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(url);
      this.socket = socket;
      let receivedSnapshot = false;
      socket.onopen = () => {
        if (!this.current(socket, generation)) return;
        this.armTimeout(socket, generation);
        this.sendSync();
      };
      socket.onmessage = (event) => {
        if (!this.current(socket, generation)) return;
        let next: WorkbenchMessage | null = null;
        try { next = message(JSON.parse(String(event.data))); } catch {}
        if (!next || (!receivedSnapshot && next.type !== "snapshot")) { this.disconnect(socket, generation); return; }
        if (next.type === "snapshot") {
          receivedSnapshot = true;
          this.retryDelay = 1000;
          if (next.request_id === this.pendingSync) { this.pendingSync = null; this.sentSync = null; }
          if (!this.pendingSync) this.clearSyncTimer();
        }
        this.callbacks.message(next);
      };
      socket.onerror = () => this.disconnect(socket, generation);
      socket.onclose = () => this.disconnect(socket, generation);
    } catch { this.disconnect(null, generation); }
  }

  private current(socket: WebSocket | null, generation: number): boolean {
    return this.started && generation === this.generation && this.socket === socket;
  }

  private sendSync(): void {
    const socket = this.socket;
    if (!socket || socket.readyState !== 1 || !this.pendingSync || this.sentSync === this.pendingSync) return;
    try {
      socket.send(JSON.stringify({ type: "resync", request_id: this.pendingSync }));
      this.sentSync = this.pendingSync;
      this.armTimeout(socket, this.generation);
    } catch { this.disconnect(socket, this.generation); }
  }

  private armTimeout(socket: WebSocket, generation: number): void {
    this.clearSyncTimer();
    this.syncTimer = window.setTimeout(() => this.disconnect(socket, generation), SYNC_TIMEOUT_MS);
  }

  private clearSyncTimer(): void {
    if (this.syncTimer !== null) window.clearTimeout(this.syncTimer);
    this.syncTimer = null;
  }

  private disconnect(socket: WebSocket | null, generation: number): void {
    if (!this.current(socket, generation)) return;
    this.generation++;
    this.syncQueued = false;
    this.closeSocket();
    this.callbacks.disconnected();
    if (!this.started) return;
    const observed = this.generation, delay = this.retryDelay;
    this.retryDelay = Math.min(RETRY_MAX_MS, delay * 2);
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null;
      if (this.started && observed === this.generation) this.open();
    }, delay);
  }

  private closeSocket(): void {
    this.clearSyncTimer();
    const socket = this.socket; this.socket = null; this.sentSync = null;
    if (!socket) return;
    socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null;
    socket.close();
  }

  suspend(): void {
    this.started = false; this.generation++;
    window.removeEventListener("online", this.ensureConnected);
    window.removeEventListener("focus", this.ensureConnected);
    if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
    this.retryTimer = null; this.pendingSync = null; this.syncQueued = false;
    this.closeSocket();
  }
}
