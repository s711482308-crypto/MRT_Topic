const WINDOW_MS = 1000;
const MAX_WINDOW_MS = 1500;

/** Measure presented frames, including frames coalesced into one compositor callback. */
export class PlaybackFps {
  private first: { frames: number; time: number } | null = null;
  private last: { frames: number; time: number } | null = null;
  private value: number | null = null;

  observe(frames: number, time: number): number | null {
    if (!Number.isSafeInteger(frames) || frames < 0 || !Number.isFinite(time) || time < 0) {
      this.clear();
      return null;
    }
    if (this.last && (frames < this.last.frames || time < this.last.time)) this.clear();
    this.last = { frames, time };
    if (!this.first) { this.first = this.last; return this.value; }
    const elapsed = time - this.first.time;
    if (elapsed > MAX_WINDOW_MS) {
      this.first = this.last;
      this.value = null;
    } else if (elapsed >= WINDOW_MS) {
      this.value = Math.round((frames - this.first.frames) * 1000 / elapsed * 10) / 10;
      this.first = this.last;
    }
    return this.value;
  }

  clear(): void { this.first = this.last = null; this.value = null; }
}
