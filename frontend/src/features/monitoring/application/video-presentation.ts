import { PlaybackFps } from "../domain/playback-fps";

interface PresentationCallbacks {
  measureFps(): boolean;
  fps(value: number | null): void;
}

/** Own compositor callbacks and FPS measurement, without opening media peers. */
export class VideoPresentation {
  private frameCallback: number | null = null;
  private animationFrame: number | null = null;
  private generation = 0;
  private readonly rate = new PlaybackFps();
  private fps: number | null = null;

  constructor(private readonly video: HTMLVideoElement, private readonly callbacks: PresentationCallbacks) {}

  start(frame: (rtpTimestamp: number | undefined) => void): () => boolean {
    this.stop();
    const generation = this.generation;
    const isCurrent = (): boolean => generation === this.generation;
    if (typeof this.video.requestVideoFrameCallback === "function") {
      const next = (_now: number, metadata: VideoFrameCallbackMetadata): void => {
        if (!isCurrent()) return;
        // Re-arm before overlay/DOM callbacks, which may stop or replace playback.
        this.frameCallback = this.video.requestVideoFrameCallback(next);
        if (this.callbacks.measureFps()) this.setFps(this.rate.observe(metadata.presentedFrames, metadata.expectedDisplayTime));
        if (isCurrent()) frame(metadata.rtpTimestamp);
      };
      this.frameCallback = this.video.requestVideoFrameCallback(next);
    } else {
      const next = (): void => {
        if (!isCurrent()) return;
        this.animationFrame = null;
        // Without an RTP compositor clock, the owner must clear exact overlays.
        if (this.video.readyState >= 2) frame(undefined);
        if (isCurrent()) this.animationFrame = window.requestAnimationFrame(next);
      };
      this.animationFrame = window.requestAnimationFrame(next);
    }
    return isCurrent;
  }

  stop(): void {
    this.generation++;
    if (this.frameCallback !== null) this.video.cancelVideoFrameCallback(this.frameCallback);
    if (this.animationFrame !== null) window.cancelAnimationFrame(this.animationFrame);
    this.frameCallback = this.animationFrame = null;
  }

  clearFps(): void {
    this.rate.clear();
    this.setFps(null);
  }

  private setFps(value: number | null): void {
    if (value === this.fps) return;
    this.fps = value;
    this.callbacks.fps(value);
  }
}
