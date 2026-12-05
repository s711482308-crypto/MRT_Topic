import { api } from "../../../shared/http/api";
import type { FrameMetadata, MediaAnswer, MediaConnectionState, RunMediaCallbacks } from "../domain/types";
import { FrameClock } from "../domain/frame-clock";
import { PlaybackCompletion } from "./playback-completion";
import { VideoPresentation } from "./video-presentation";

const PEER_DISCONNECTED_GRACE_MS = 3000;
const RETRY_DELAY_MS = 3000;
const MAX_ATTEMPTS = 3;

export function isMediaActive(state: MediaConnectionState): boolean {
  return state === "connecting" || state === "connected" || state === "buffering";
}

export class RunMediaClient {
  private peer: RTCPeerConnection | null = null;
  private controller: AbortController | null = null;
  private terminalRequested = false;
  private generation = 0;
  private clockChannel: RTCDataChannel | null = null;
  private firstFrameAcknowledged = false;
  private clockUnavailable = false;
  private readonly clock = new FrameClock();
  private readonly presentation: VideoPresentation;
  private runId: string | null = null;
  private connectionState: MediaConnectionState = "idle";
  private playbackBuffering = false;
  private disconnectTimer: number | null = null;
  private retryTimer: number | null = null;
  private failures = 0;
  private readonly completion = new PlaybackCompletion(() => {
    this.release(true);
    this.emit("closed");
  });

  constructor(private readonly video: HTMLVideoElement, private readonly callbacks: RunMediaCallbacks) {
    this.presentation = new VideoPresentation(video, {
      measureFps: () => !this.playbackBuffering && !this.terminalRequested,
      fps: (value) => this.callbacks.onPlaybackFps?.(value),
    });
  }

  async connect(runId: string): Promise<void> {
    this.failures = 0;
    await this.open(runId);
  }

  private async open(runId: string): Promise<void> {
    this.release(false);
    this.runId = runId;
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    this.emit("connecting");
    if (!this.isCurrent(generation)) return;
    if (typeof RTCPeerConnection !== "function" || typeof MediaStream !== "function") {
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
        let frame = null;
        try {
          const payload = JSON.parse(event.data);
          if (payload?.type === "playback-ended" && payload.run_id === runId) {
            if (this.completion.request(payload, runId, clock) && this.isCurrent(generation)) {
              this.terminalRequested = true;
              this.presentation.clearFps();
              this.clearRetryTimer();
              this.clearDisconnectTimer();
            }
            return;
          }
          if (payload?.run_id === runId && ["playback-buffering", "playback-playing"].includes(payload.type)) {
            this.playbackBuffering = payload.type === "playback-buffering";
            this.emit(this.connectedState());
            return;
          }
          frame = this.clock.accept(payload, runId);
        } catch {}
        if (frame) this.deliverFrame(frame);
      };
      peer.ontrack = (event) => {
        if (!this.isCurrent(generation) || event.track.kind !== "video") return;
        this.video.srcObject = event.streams[0] ?? new MediaStream([event.track]);
        // Clear old frame metadata before this track's first presentation callback.
        this.presentFrame(null);
        if (!this.isCurrent(generation)) return;
        const framesCurrent = this.presentation.start((timestamp) => {
          if (!this.isCurrent(generation)) return;
          const pts = this.presentationPts(timestamp, generation);
          if (this.isCurrent(generation)) this.presentFrame(pts);
        });
        void this.video.play().catch(() => {
          if (framesCurrent()) this.fail("peer_failed", generation);
        });
      };
      peer.onconnectionstatechange = () => {
        if (!this.isCurrent(generation) || this.terminalRequested) return;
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
      this.clock.setOrigin(answer.media_time_origin);
      if (this.clock.hasRtp) {
        this.presentFrame(this.clock.elapsed);
        this.acknowledgeFirstFrame(generation);
      }
      await peer.setRemoteDescription({ sdp: answer.sdp, type: answer.type });
    } catch {
      if (this.isCurrent(generation) && !controller.signal.aborted) this.fail("offer_failed", generation);
    }
  }

  close(): void {
    this.release(false);
    this.emit("closed");
  }

  private isCurrent(generation: number): boolean { return generation === this.generation; }

  private acknowledgeFirstFrame(generation: number): void {
    if (!this.isCurrent(generation) || this.firstFrameAcknowledged || !this.clock.ready
        || this.clockChannel?.readyState !== "open") return;
    try { this.clockChannel.send(JSON.stringify({ type: "first-frame-presented" })); }
    catch { this.fail("clock_unavailable", generation); return; }
    this.firstFrameAcknowledged = true;
  }

  private presentationPts(timestamp: number | undefined, generation: number): number | null {
    const reading = this.clock.observe(timestamp);
    if (reading.state === "unavailable") {
      this.clockUnavailable = true;
      this.emit("clock_unavailable");
      return null;
    }
    if (reading.state === "stale") return null;
    this.clockUnavailable = false;
    this.acknowledgeFirstFrame(generation);
    if (this.connectionState === "clock_unavailable" && !this.terminalRequested) {
      this.emit(this.peer?.connectionState === "connected" ? this.connectedState() : "connecting");
    }
    return reading.pts;
  }

  private presentFrame(pts: number | null): void {
    this.deliverFrame(this.clock.frameAt(pts));
  }

  private deliverFrame(frame: FrameMetadata | null): void {
    const generation = this.generation;
    this.callbacks.onFrame(frame);
    if (frame && this.isCurrent(generation)) this.completion.observe(frame, this.clockChannel);
  }

  private emit(state: MediaConnectionState): void {
    if (state === "buffering") this.presentation.clearFps();
    if (state === this.connectionState) return;
    this.connectionState = state;
    this.callbacks.onState(state);
  }

  private connectedState(): MediaConnectionState {
    return this.playbackBuffering ? "buffering" : "connected";
  }

  private fail(state: MediaConnectionState, generation: number): void {
    if (!this.isCurrent(generation)) return;
    const runId = this.runId;
    this.failures++;
    this.release(true);
    const retryGeneration = this.generation;
    if (this.runId !== runId) return;
    this.emit(state);
    if (!runId || !this.isCurrent(retryGeneration) || this.runId !== runId
        || !["offer_failed", "peer_failed"].includes(state) || this.failures >= MAX_ATTEMPTS) return;
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null;
      if (this.isCurrent(retryGeneration) && this.runId === runId && !this.terminalRequested) void this.open(runId);
    }, RETRY_DELAY_MS);
  }

  private clearRetryTimer(): void {
    if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
    this.retryTimer = null;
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

  private release(preserveFrame: boolean): void {
    this.generation++;
    this.presentation.clearFps();
    this.controller?.abort();
    this.controller = null;
    this.completion.cancel();
    this.terminalRequested = false;
    this.presentation.stop();
    this.clearRetryTimer();
    this.clearDisconnectTimer();
    const clock = this.clockChannel;
    this.clockChannel = null;
    if (clock) { clock.onopen = null; clock.onmessage = null; clock.close(); }
    this.firstFrameAcknowledged = false;
    this.playbackBuffering = false;
    this.clockUnavailable = false;
    this.clock.clear();
    const peer = this.peer;
    this.peer = null;
    this.video.pause();
    if (peer) { peer.ontrack = null; peer.onconnectionstatechange = null; peer.close(); }
    if (!preserveFrame) { this.video.srcObject = null; this.runId = null; }
  }
}
