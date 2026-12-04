import type { FrameMetadata } from "../domain/types";

interface FinalFrame {
  sequence: number;
  pts: number;
}

const PRESENTATION_TIMEOUT_MS = 10_000;
const LEGACY_GRACE_MS = 1000;

/** Finish only after the compositor and exact metadata agree on the final frame. */
export class PlaybackCompletion {
  private target: FinalFrame | null = null;
  private presented: FinalFrame | null = null;
  private legacy = false;
  private acknowledged = false;
  private timeout: number | null = null;
  private drainTimer: number | null = null;
  private drainChannel: RTCDataChannel | null = null;
  private drained: (() => void) | null = null;
  private generation = 0;

  constructor(private readonly closed: () => void) {}

  request(value: unknown, runId: string, channel: RTCDataChannel, firstFramePresented: boolean): boolean {
    if (!value || typeof value !== "object") return false;
    const end = value as Record<string, unknown>;
    if (end.type !== "playback-ended" || end.run_id !== runId) return false;
    if (!("sequence" in end) && !("pts" in end)) {
      this.requestLegacy(firstFramePresented);
      return true;
    }
    if (!Number.isSafeInteger(end.sequence) || (end.sequence as number) < 1
        || !Number.isSafeInteger(end.pts) || (end.pts as number) < 0) return false;
    const target = { sequence: end.sequence as number, pts: end.pts as number };
    if (this.target) return this.target.sequence === target.sequence && this.target.pts === target.pts;
    this.target = target;
    this.legacy = false;
    this.clearTimeout();
    this.armTimeout(PRESENTATION_TIMEOUT_MS);
    this.acknowledge(channel);
    return true;
  }

  private requestLegacy(firstFramePresented: boolean): void {
    if (this.target) return;
    this.legacy = true;
    if (firstFramePresented && this.timeout === null) this.armTimeout(LEGACY_GRACE_MS);
  }

  firstFramePresented(): void {
    if (this.legacy && this.timeout === null) this.armTimeout(LEGACY_GRACE_MS);
  }

  observe(frame: FrameMetadata, channel: RTCDataChannel | null): void {
    this.presented = { sequence: frame.sequence, pts: frame.pts };
    if (channel) this.acknowledge(channel);
  }

  private acknowledge(channel: RTCDataChannel): void {
    if (this.acknowledged || !this.target || !this.presented || channel.readyState !== "open"
        || this.target.sequence !== this.presented.sequence || this.target.pts !== this.presented.pts) return;
    try { channel.send(JSON.stringify({ type: "final-frame-presented", ...this.target })); }
    catch { return; }
    this.acknowledged = true;
    const generation = this.generation;
    this.drainChannel = channel;
    this.drained = () => {
      if (generation !== this.generation || channel.bufferedAmount !== 0 || this.drainTimer !== null) return;
      // Give the queued ACK a transport turn before closing its DataChannel.
      this.drainTimer = window.setTimeout(() => this.finish(generation), 0);
    };
    channel.bufferedAmountLowThreshold = 0;
    channel.addEventListener("bufferedamountlow", this.drained);
    this.drained();
  }

  private armTimeout(delay: number): void {
    const generation = this.generation;
    this.timeout = window.setTimeout(() => this.finish(generation), delay);
  }

  private clearTimeout(): void {
    if (this.timeout !== null) window.clearTimeout(this.timeout);
    this.timeout = null;
  }

  private finish(generation: number): void {
    if (generation !== this.generation) return;
    this.cancel();
    this.closed();
  }

  cancel(): void {
    this.generation++;
    this.clearTimeout();
    if (this.drainTimer !== null) window.clearTimeout(this.drainTimer);
    this.drainTimer = null;
    if (this.drainChannel && this.drained) this.drainChannel.removeEventListener("bufferedamountlow", this.drained);
    this.drainChannel = null;
    this.drained = null;
    this.target = this.presented = null;
    this.legacy = this.acknowledged = false;
  }
}
