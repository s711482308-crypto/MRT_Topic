import type { AnalysisBatch, Run, Source } from "../../../shared/types/api";
import type { BatchMonitorCallbacks, FrameMetadata, MediaConnectionState, PlaybackPosition } from "../domain/types";
import type { I18n } from "../../../shared/localization/i18n";
import { setAttribute, setHidden, setText, textElement } from "../../../shared/dom";
import { isPlaybackReady, isRunActive } from "../../../shared/status";
import { videoTime } from "../../../shared/format";
import { isMediaActive, RunMediaClient } from "../application/media-client";
import { AnalysisOverlay, showFrameAlert } from "./overlay";
import { runErrorMessage } from "./run-error";
import { fpsSummary } from "./fps-summary";

/** Keep every batch source mounted and playing when the selected source changes. */
export function createBatchMonitor(root: HTMLElement, i18n: I18n, callbacks: BatchMonitorCallbacks) {
  const tiles = new Map<string, ReturnType<typeof createTile>>();
  const themeRoot = root.closest<HTMLElement>("#mrt-app") ?? root;

  function createTile(initial: Run) {
    let run = initial;
    let source: Source | undefined;
    let frame: FrameMetadata | null = null;
    let state: MediaConnectionState = "idle";
    let connectedRun = false;
    let disposed = false;
    let playbackStopped = false;
    let playbackFps: number | null = null;
    let playbackPosition: PlaybackPosition | null = null;
    let framePresented = false;
    const tile = textElement("section", "group-tile");
    const select = textElement("button", "group-tile-heading");
    select.type = "button";
    const name = textElement("strong", "");
    const badge = textElement("span", "state-badge");
    select.append(name, badge);
    select.addEventListener("click", () => callbacks.select(run.source_id));
    const stage = textElement("div", "video-stage");
    const video = document.createElement("video");
    video.autoplay = true;
    video.muted = true;
    video.playsInline = true;
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    const placeholder = textElement("span", "group-tile-placeholder");
    const alert = textElement("span", "video-alert");
    alert.hidden = true;
    alert.setAttribute("role", "status");
    const footer = textElement("div", "group-tile-footer");
    const position = textElement("span", "");
    const mediaMessage = textElement("span", "");
    const fps = textElement("div", "monitor-fps group-tile-fps");
    footer.append(position, mediaMessage);
    stage.append(video, canvas, placeholder, alert);
    tile.append(select, stage, footer, fps);
    root.append(tile);
    const translate = i18n.t.bind(i18n);
    const overlay = new AnalysisOverlay(canvas, video, themeRoot, translate);

    function render(): void {
      const sourceName = source?.name ?? run.source_id;
      const error = runErrorMessage(run, i18n);
      const displayState = error ? "failed" : playbackStopped && isRunActive(run) ? "stopping" : run.state;
      setText(name, sourceName);
      setAttribute(tile, "aria-label", sourceName);
      const label = i18n.t("selectTrackingMonitor", { name: sourceName });
      setAttribute(select, "aria-label", label);
      setAttribute(video, "aria-label", label);
      setText(badge, i18n.t(`state_${displayState}`));
      setAttribute(badge, "data-state", displayState);
      setAttribute(tile, "data-state", displayState);
      setHidden(placeholder, framePresented && !error);
      setAttribute(placeholder, "data-error", String(!!error));
      const message = error ? i18n.t("sourceError", { name: sourceName, error })
        : i18n.t(playbackStopped ? `state_${displayState}` : run.state === "failed" ? "failedTitle" : isRunActive(run) ? "analyzingBeforePlayback" : `state_${run.state}`);
      setText(placeholder, message);
      setAttribute(placeholder, "role", error ? "alert" : null);
      const key = `media_${state}`;
      setText(mediaMessage, error || (i18n.has(key) ? i18n.t(key) : ""));
      setText(fps, fpsSummary(playbackFps, run.processing_fps, i18n, run));
    }
    function renderFrame(): void {
      showFrameAlert(alert, frame?.alert_level, translate);
      setText(position, videoTime(playbackPosition?.time ?? 0));
    }
    function clearFrame(): void {
      frame = null;
      framePresented = false;
      playbackPosition = null;
      overlay.draw(null);
      renderFrame();
      callbacks.position(run.id, null);
    }
    const client = new RunMediaClient(video, {
      onFrame(next) {
        if (disposed || playbackStopped) return;
        const firstPresentation = !framePresented;
        framePresented = true;
        frame = next?.run_id === run.id ? next : null;
        if (frame) playbackPosition = { time: frame.source_timestamp, sequence: frame.sequence };
        overlay.draw(frame);
        renderFrame();
        if (firstPresentation) render();
        if (frame) callbacks.position(run.id, playbackPosition);
      },
      onPlaybackFps(value) {
        if (disposed || playbackStopped) return;
        playbackFps = value;
        setText(fps, fpsSummary(playbackFps, run.processing_fps, i18n, run));
        callbacks.fps(run.id, value);
      },
      onState(next) {
        if (disposed || (playbackStopped && next !== "closed")) return;
        state = next;
        if (next === "connecting") clearFrame();
        render();
        callbacks.state();
      },
    });
    return {
      get playbackFps() { return playbackFps; },
      get playbackPosition() { return playbackPosition; },
      get playing() { return isMediaActive(state); },
      update(next: Run, nextSource: Source | undefined, selected: boolean, stopPlayback: boolean): void {
        run = next;
        source = nextSource;
        const shouldStop = stopPlayback || run.playback_cancelled === true;
        if (playbackStopped !== shouldStop) {
          playbackStopped = shouldStop;
          connectedRun = false;
          if (shouldStop) {
            playbackFps = null;
            callbacks.fps(run.id, null);
            client.close();
            clearFrame();
          }
        }
        setAttribute(select, "aria-pressed", String(selected));
        if (tile.classList.contains("selected") !== selected) tile.classList.toggle("selected", selected);
        render();
        if (!playbackStopped && !connectedRun && isPlaybackReady(run)) {
          connectedRun = true;
          void client.connect(run.id);
        }
      },
      redraw() { overlay.redraw(); renderFrame(); render(); },
      close() { disposed = true; client.close(); overlay.draw(null); tile.remove(); },
    };
  }

  return {
    update(batch: AnalysisBatch | null, sources: readonly Source[], selectedId: string, stopPlayback: boolean): void {
      const runs = batch?.runs ?? [];
      const runIds = new Set(runs.map((run) => run.id));
      const sourcesById = new Map<string, Source>();
      for (const source of sources) if (!sourcesById.has(source.id)) sourcesById.set(source.id, source);
      for (const [id, tile] of tiles) {
        if (!runIds.has(id)) { tile.close(); tiles.delete(id); }
      }
      for (const run of runs) {
        let tile = tiles.get(run.id);
        if (!tile) { tile = createTile(run); tiles.set(run.id, tile); }
        tile.update(run, sourcesById.get(run.source_id), run.source_id === selectedId, stopPlayback);
      }
    },
    playbackFps(runId: string): number | null { return tiles.get(runId)?.playbackFps ?? null; },
    playbackPosition(runId: string): PlaybackPosition | null { return tiles.get(runId)?.playbackPosition ?? null; },
    playingSourceIds(batch: AnalysisBatch | null): string[] {
      return (batch?.runs ?? []).filter((run) => tiles.get(run.id)?.playing).map((run) => run.source_id);
    },
    redraw(): void { for (const tile of tiles.values()) tile.redraw(); },
    close(): void { for (const tile of tiles.values()) tile.close(); tiles.clear(); },
  };
}
