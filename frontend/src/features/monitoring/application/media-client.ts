import { api } from "../../../shared/http/api";
import { isRunActive } from "../../../shared/status";
import type { Run } from "../../../shared/types/api";
import type { FrameMetadata, MediaAnswer, MediaConnectionState, RunMediaCallbacks } from "../../../shared/types/media";

const PEER_DISCONNECTED_GRACE_MS = 3000;
const UPDATES_RETRY_MAX_MS = 8000;

function runSnapshot(value: unknown, runId: string): Run | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<Run>;
  return candidate.id === runId && typeof candidate.state === "string"
    && typeof candidate.video_seconds === "number" && Array.isArray(candidate.persons)
    && Array.isArray(candidate.objects) && Array.isArray(candidate.events) ? candidate as Run : null;
}

function frameMetadata(value: unknown, runId: string): FrameMetadata | null {
  if (!value || typeof value !== "object") return null;
  const frame = value as Partial<FrameMetadata>;
  const box = (item: unknown): boolean => {
    if (!item || typeof item !== "object") return false;
    const entry = item as { bbox?: unknown; confidence?: unknown };
    return Array.isArray(entry.bbox) && entry.bbox.length === 4 && entry.bbox.every(Number.isFinite)
      && typeof entry.confidence === "number" && Number.isFinite(entry.confidence);
  };
  if (frame.type !== "frame" || frame.run_id !== runId
      || !Number.isSafeInteger(frame.pts) || frame.pts! < 0 || !Number.isSafeInteger(frame.sequence) || frame.sequence! < 0
      || typeof frame.source_timestamp !== "number" || !Number.isFinite(frame.source_timestamp)
      || !Number.isInteger(frame.width) || frame.width! <= 0 || !Number.isInteger(frame.height) || frame.height! <= 0
      || !Array.isArray(frame.persons) || !frame.persons.every((person) => box(person) && Number.isFinite(person.id))
      || !Array.isArray(frame.objects) || !frame.objects.every((object) => box(object) && typeof object.label === "string")
      || (frame.alert_level !== null && typeof frame.alert_level !== "string")) return null;
  return frame as FrameMetadata;
}

export class RunMediaClient {
  private peer: RTCPeerConnection | null = null;
  private socket: WebSocket | null = null;
  private controller: AbortController | null = null;
  private frameCallback: number | null = null;
  private animationFrame: number | null = null;
  private frameGeneration = 0;
  private terminalTimer: number | null = null;
  private terminalRequested = false;
  private generation = 0;
  private origin: number | null = null;
  private clockChannel: RTCDataChannel | null = null;
  private lastRtp: number | null = null;
  private elapsedRtpTicks = 0;
  private firstFrameAcknowledged = false;
  private clockUnavailable = false;
  private displayedPts: number | null = null;
  private frameMetadata = new Map<number, FrameMetadata>();
  private runId: string | null = null;
  private updatesActive = false;
  private connectionState: MediaConnectionState = "idle";
  private fpsTime: number | null = null;
  private fpsFrames: number | null = null;
  private playbackBuffering = false;
  private disconnectTimer: number | null = null;
  private updatesRetryTimer: number | null = null;
  private updatesRetryDelay = 1000;
  private updatesFinished = false;

  constructor(private readonly video: HTMLVideoElement, private readonly callbacks: RunMediaCallbacks) {}

  get updatesConnected(): boolean { return this.updatesActive; }

  async connect(runId: string): Promise<void> {
    this.release(false);
    this.runId = runId;
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    this.emit("connecting");
    if (!this.isCurrent(generation)) return;
    if (typeof RTCPeerConnection !== "function" || typeof WebSocket !== "function" || typeof MediaStream !== "function") {
      this.fail("unsupported", generation);
      return;
    }

    try {
      const peer = new RTCPeerConnection({ iceServers: [] });
      this.peer = peer;
      this.video.muted = true;
      this.video.playsInline = true;
      peer.addTransceiver("video", { direction: "recvonly" });
      const clock = peer.createDataChannel("mrt-clock");
      this.clockChannel = clock;
      clock.onopen = () => {
        if (this.isCurrent(generation) && this.clockChannel === clock) this.acknowledgeFirstFrame(generation);
      };
      clock.onmessage = (event) => {
        if (!this.isCurrent(generation) || this.clockChannel !== clock || typeof event.data !== "string") return;
        let frame: FrameMetadata | null = null;
        try {
          const payload = JSON.parse(event.data);
          if (payload?.type === "playback-ended" && payload.run_id === runId) {
            this.close(true);
            return;
          }
          if (payload?.run_id === runId && ["playback-buffering", "playback-playing"].includes(payload.type)) {
            this.playbackBuffering = payload.type === "playback-buffering";
            if (this.playbackBuffering) this.resetFps();
            this.emit(this.connectedState());
            return;
          }
          frame = frameMetadata(payload, runId);
        } catch {}
        if (!frame || (this.displayedPts !== null && frame.pts < this.displayedPts)) return;
        this.frameMetadata.set(frame.pts, frame);
        while (this.frameMetadata.size > 120) this.frameMetadata.delete(this.frameMetadata.keys().next().value!);
        if (frame.pts === this.displayedPts) this.callbacks.onFrame(frame);
      };
      peer.ontrack = (event) => {
        if (!this.isCurrent(generation) || event.track.kind !== "video") return;
        this.video.srcObject = event.streams[0] ?? new MediaStream([event.track]);
        // A hidden video can suppress the only primed frame's presentation callback.
        this.presentFrame(null);
        if (!this.isCurrent(generation)) return;
        this.startFrames(generation);
        const frameGeneration = this.frameGeneration;
        void this.video.play().catch(() => {
          if (frameGeneration === this.frameGeneration) this.fail("peer_failed", generation);
        });
      };
      peer.onconnectionstatechange = () => {
        if (!this.isCurrent(generation) || this.terminalTimer !== null) return;
        if (peer.connectionState === "connected") {
          this.clearDisconnectTimer();
          if (!this.terminalRequested && !this.clockUnavailable) this.emit(this.connectedState());
        } else if (peer.connectionState === "disconnected") {
          if (this.disconnectTimer !== null) return;
          this.disconnectTimer = window.setTimeout(() => {
            this.disconnectTimer = null;
            if (this.isCurrent(generation) && this.peer === peer && peer.connectionState === "disconnected") {
              this.fail(this.clockUnavailable ? "clock_unavailable" : "peer_failed", generation);
            }
          }, PEER_DISCONNECTED_GRACE_MS);
        } else if (["failed", "closed"].includes(peer.connectionState)) {
          this.fail(this.clockUnavailable ? "clock_unavailable" : "peer_failed", generation);
        }
      };
      this.openUpdates(runId, generation);
      const offer = await peer.createOffer();
      if (!this.isCurrent(generation)) return;
      await peer.setLocalDescription(offer);
      if (!this.isCurrent(generation)) return;
      await this.waitForIce(peer, controller.signal);
      if (!this.isCurrent(generation)) return;
      const description = peer.localDescription;
      if (!description?.sdp) throw new Error("missing_local_description");
      const answer = await api<MediaAnswer>(`/api/runs/${encodeURIComponent(runId)}/offer`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sdp: description.sdp, type: description.type }),
        signal: controller.signal, timeoutMs: 35_000,
      });
      if (!this.isCurrent(generation)) return;
      if (answer.type !== "answer" || typeof answer.sdp !== "string" || !Number.isFinite(answer.media_time_origin)) {
        throw new Error("invalid_media_answer");
      }
      this.origin = answer.media_time_origin;
      if (this.lastRtp !== null) {
        this.presentFrame(this.elapsedRtpTicks);
        this.acknowledgeFirstFrame(generation);
      }
      await peer.setRemoteDescription({ sdp: answer.sdp, type: answer.type });
    } catch {
      if (this.isCurrent(generation) && !controller.signal.aborted) this.fail("offer_failed", generation);
    }
  }

  close(preserveFrame = false): void {
    if (preserveFrame) {
      if (this.terminalTimer !== null || !this.runId) return;
      if (!this.peer && !this.socket && !this.controller) { this.emit("closed"); return; }
      this.terminalRequested = true;
      this.clearDisconnectTimer();
      this.closeUpdates();
      this.resetFps();
      if (this.firstFrameAcknowledged) this.finishAfterFinalFrame();
      return;
    }
    this.release(false);
    this.emit("closed");
  }

  private isCurrent(generation: number): boolean { return generation === this.generation; }

  private finishAfterFinalFrame(): void {
    if (this.terminalTimer !== null) return;
    const generation = this.generation;
    // Start the final-frame grace only after the primed first frame was presented.
    this.terminalTimer = window.setTimeout(() => {
      if (!this.isCurrent(generation)) return;
      this.release(true);
      this.emit("closed");
    }, 1000);
  }

  private acknowledgeFirstFrame(generation: number): void {
    if (!this.isCurrent(generation) || this.firstFrameAcknowledged || this.lastRtp === null
        || this.origin === null || this.clockChannel?.readyState !== "open") return;
    try { this.clockChannel.send(JSON.stringify({ type: "first-frame-presented" })); }
    catch { this.fail("clock_unavailable", generation); return; }
    this.firstFrameAcknowledged = true;
    if (this.terminalRequested) this.finishAfterFinalFrame();
  }

  private presentationPts(timestamp: number | undefined, generation: number): number | null {
    if (typeof timestamp !== "number" || !Number.isInteger(timestamp) || timestamp < 0 || timestamp > 0xffff_ffff) {
      this.clockUnavailable = true;
      this.emit("clock_unavailable");
      return null;
    }
    if (this.lastRtp === null) {
      this.lastRtp = timestamp;
    } else {
      const delta = (timestamp - this.lastRtp) >>> 0;
      if (delta > 0x7fff_ffff) return null;
      this.elapsedRtpTicks += delta;
      this.lastRtp = timestamp;
    }
    this.clockUnavailable = false;
    this.acknowledgeFirstFrame(generation);
    if (this.connectionState === "clock_unavailable" && !this.terminalRequested) {
      this.emit(this.peer?.connectionState === "connected" ? this.connectedState() : "connecting");
    }
    if (this.origin === null) return null;
    return this.elapsedRtpTicks;
  }

  private presentFrame(pts: number | null): void {
    this.displayedPts = pts;
    this.callbacks.onFrame(pts === null ? null : this.frameMetadata.get(pts) ?? null);
  }

  private emit(state: MediaConnectionState): void {
    if (state === this.connectionState) return;
    this.connectionState = state;
    this.callbacks.onState(state);
  }

  private connectedState(): MediaConnectionState {
    return this.playbackBuffering ? "buffering" : this.updatesActive || this.updatesFinished ? "connected" : "updates_disconnected";
  }

  private fail(state: MediaConnectionState, generation: number): void {
    if (!this.isCurrent(generation)) return;
    this.release(true);
    this.emit(state);
  }

  private openUpdates(runId: string, generation: number): void {
    if (!this.isCurrent(generation) || this.terminalRequested || this.updatesFinished) return;
    try {
      const url = new URL(`/api/runs/${encodeURIComponent(runId)}/updates`, window.location.href);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(url);
      this.socket = socket;
      socket.onopen = () => {
        if (!this.isCurrent(generation) || this.socket !== socket) return;
        this.updatesActive = true;
        this.updatesRetryDelay = 1000;
        if (this.peer?.connectionState === "connected") this.emit(this.connectedState());
      };
      socket.onmessage = (event) => {
        if (!this.isCurrent(generation) || this.socket !== socket) return;
        let update: Run | null = null;
        try { update = runSnapshot(JSON.parse(String(event.data)), runId); } catch {}
        if (!update) { this.disconnectUpdates(generation); return; }
        this.callbacks.onUpdate(update);
        if (!this.isCurrent(generation)) return;
        if (!isRunActive(update)) {
          this.updatesFinished = true;
          this.closeUpdates();
        }
      };
      socket.onerror = () => { if (this.socket === socket) this.disconnectUpdates(generation); };
      socket.onclose = () => { if (this.socket === socket) this.disconnectUpdates(generation); };
    } catch {
      this.disconnectUpdates(generation);
    }
  }

  private disconnectUpdates(generation: number): void {
    if (!this.isCurrent(generation) || this.terminalRequested || this.updatesFinished) return;
    this.closeUpdates();
    this.emit("updates_disconnected");
    const runId = this.runId;
    if (!runId || !this.isCurrent(generation)) return;
    const delay = this.updatesRetryDelay;
    this.updatesRetryDelay = Math.min(UPDATES_RETRY_MAX_MS, delay * 2);
    this.updatesRetryTimer = window.setTimeout(() => {
      this.updatesRetryTimer = null;
      this.openUpdates(runId, generation);
    }, delay);
  }

  private closeUpdates(): void {
    if (this.updatesRetryTimer !== null) window.clearTimeout(this.updatesRetryTimer);
    this.updatesRetryTimer = null;
    const socket = this.socket;
    this.socket = null;
    this.updatesActive = false;
    if (!socket) return;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
    socket.close();
  }

  private clearDisconnectTimer(): void {
    if (this.disconnectTimer !== null) window.clearTimeout(this.disconnectTimer);
    this.disconnectTimer = null;
  }

  private waitForIce(peer: RTCPeerConnection, signal: AbortSignal): Promise<void> {
    if (peer.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve, reject) => {
      const cleanup = (): void => {
        window.clearTimeout(timer);
        peer.removeEventListener("icegatheringstatechange", changed);
        signal.removeEventListener("abort", aborted);
      };
      const changed = (): void => {
        if (peer.iceGatheringState !== "complete") return;
        cleanup();
        resolve();
      };
      const aborted = (): void => { cleanup(); reject(new DOMException("aborted", "AbortError")); };
      const timer = window.setTimeout(() => { cleanup(); reject(new Error("ice_timeout")); }, 10_000);
      peer.addEventListener("icegatheringstatechange", changed);
      signal.addEventListener("abort", aborted, { once: true });
      if (signal.aborted) aborted();
      else changed();
    });
  }

  private startFrames(generation: number): void {
    this.cancelFrames();
    this.resetFps();
    const frameGeneration = this.frameGeneration;
    const isCurrent = (): boolean => this.isCurrent(generation) && frameGeneration === this.frameGeneration;
    if (typeof this.video.requestVideoFrameCallback === "function") {
      const next = (now: number, metadata: VideoFrameCallbackMetadata): void => {
        if (!isCurrent()) return;
        this.frameCallback = null;
        this.presentFrame(this.presentationPts(metadata.rtpTimestamp, generation));
        if (!isCurrent()) return;
        this.measureFps(now, metadata.presentedFrames);
        if (isCurrent()) this.frameCallback = this.video.requestVideoFrameCallback(next);
      };
      this.frameCallback = this.video.requestVideoFrameCallback(next);
    } else {
      const next = (now: number): void => {
        if (!isCurrent()) return;
        this.animationFrame = null;
        if (this.video.readyState >= 2) {
          this.clockUnavailable = true;
          this.emit("clock_unavailable");
          this.presentFrame(null);
          if (!isCurrent()) return;
          this.measureFps(now, this.playbackFrameCount());
        }
        if (isCurrent()) this.animationFrame = window.requestAnimationFrame(next);
      };
      this.animationFrame = window.requestAnimationFrame(next);
    }
  }

  private cancelFrames(): void {
    this.frameGeneration++;
    if (this.frameCallback !== null) this.video.cancelVideoFrameCallback(this.frameCallback);
    if (this.animationFrame !== null) window.cancelAnimationFrame(this.animationFrame);
    this.frameCallback = null;
    this.animationFrame = null;
  }

  private playbackFrameCount(): number | undefined {
    if (typeof this.video.getVideoPlaybackQuality !== "function") return undefined;
    try {
      const quality = this.video.getVideoPlaybackQuality();
      const displayed = quality.totalVideoFrames - quality.droppedVideoFrames;
      return Number.isFinite(displayed) ? Math.max(0, displayed) : undefined;
    } catch { return undefined; }
  }

  private measureFps(now: number, frames: number | undefined): void {
    if (this.terminalTimer !== null || !Number.isFinite(now) || typeof frames !== "number" || !Number.isFinite(frames)) return;
    if (this.fpsTime === null || this.fpsFrames === null || frames < this.fpsFrames || now <= this.fpsTime) {
      this.fpsTime = now;
      this.fpsFrames = frames;
      return;
    }
    const elapsed = now - this.fpsTime;
    if (elapsed < 1000) return;
    this.callbacks.onFps?.((frames - this.fpsFrames) * 1000 / elapsed);
    this.fpsTime = now;
    this.fpsFrames = frames;
  }

  private resetFps(): void {
    this.fpsTime = null;
    this.fpsFrames = null;
    this.callbacks.onFps?.(null);
  }

  private release(preserveFrame: boolean): void {
    this.generation++;
    this.controller?.abort();
    this.controller = null;
    if (this.terminalTimer !== null) window.clearTimeout(this.terminalTimer);
    this.terminalTimer = null;
    this.terminalRequested = false;
    this.cancelFrames();
    this.clearDisconnectTimer();
    this.closeUpdates();
    this.updatesRetryDelay = 1000;
    this.updatesFinished = false;
    const clock = this.clockChannel;
    this.clockChannel = null;
    if (clock) { clock.onopen = null; clock.onmessage = null; clock.close(); }
    this.origin = null;
    this.lastRtp = null;
    this.elapsedRtpTicks = 0;
    this.firstFrameAcknowledged = false;
    this.playbackBuffering = false;
    this.clockUnavailable = false;
    this.displayedPts = null;
    this.frameMetadata.clear();
    const peer = this.peer;
    this.peer = null;
    this.video.pause();
    if (peer) { peer.ontrack = null; peer.onconnectionstatechange = null; peer.close(); }
    if (!preserveFrame) { this.video.srcObject = null; this.runId = null; }
    this.resetFps();
  }
}
