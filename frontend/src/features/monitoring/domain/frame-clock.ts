import type { FrameClockReading, FrameMetadata } from "./types";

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

/** One media stream owns its RTP clock and bounded exact-frame metadata buffer. */
export class FrameClock {
  private origin: number | null = null;
  private lastRtp: number | null = null;
  private elapsedRtpTicks = 0;
  private displayedPts: number | null = null;
  private readonly frames = new Map<number, FrameMetadata>();

  get ready(): boolean { return this.lastRtp !== null && this.origin !== null; }
  get hasRtp(): boolean { return this.lastRtp !== null; }
  get elapsed(): number { return this.elapsedRtpTicks; }

  setOrigin(origin: number): void { this.origin = origin; }

  observe(timestamp: number | undefined): FrameClockReading {
    if (typeof timestamp !== "number" || !Number.isInteger(timestamp) || timestamp < 0 || timestamp > 0xffff_ffff) {
      return { state: "unavailable", pts: null };
    }
    if (this.lastRtp === null) this.lastRtp = timestamp;
    else {
      const delta = (timestamp - this.lastRtp) >>> 0;
      if (delta > 0x7fff_ffff) return { state: "stale", pts: null };
      this.elapsedRtpTicks += delta;
      this.lastRtp = timestamp;
    }
    return { state: this.origin === null ? "pending" : "ready", pts: this.origin === null ? null : this.elapsedRtpTicks };
  }

  accept(value: unknown, runId: string): FrameMetadata | null {
    const frame = frameMetadata(value, runId);
    if (!frame || (this.displayedPts !== null && frame.pts < this.displayedPts)) return null;
    this.frames.set(frame.pts, frame);
    while (this.frames.size > 120) this.frames.delete(this.frames.keys().next().value!);
    return frame.pts === this.displayedPts ? frame : null;
  }

  frameAt(pts: number | null): FrameMetadata | null {
    this.displayedPts = pts;
    if (pts === null) return null;
    for (const timestamp of this.frames.keys()) if (timestamp < pts) this.frames.delete(timestamp);
    return this.frames.get(pts) ?? null;
  }

  clear(): void {
    this.origin = this.lastRtp = this.displayedPts = null;
    this.elapsedRtpTicks = 0;
    this.frames.clear();
  }
}
