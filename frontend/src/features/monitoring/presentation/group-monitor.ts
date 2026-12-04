import type { AnalysisBatch, Run, Source } from "../../../shared/types/api";
import type { FrameMetadata, MediaConnectionState, GroupMonitorCallbacks } from "../domain/types";
import type { I18n } from "../../../shared/localization/i18n";
import { textElement } from "../../../shared/dom";
import { isPlaybackReady, isRunActive } from "../../../shared/status";
import { videoTime } from "../../../shared/format";
import { RunMediaClient } from "../application/media-client";
import { AnalysisOverlay } from "./overlay";
import { runErrorMessage } from "./run-error";
import { setAttribute, setHidden, setText } from "./dom-state";
import { fpsSummary } from "./fps-summary";

/** Keep every group source mounted and playing when the selected source changes. */
export function createGroupMonitor(root: HTMLElement, i18n: I18n, callbacks: GroupMonitorCallbacks) {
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
    const footer = textElement("div", "group-tile-footer");
    const position = textElement("span", "");
    const mediaMessage = textElement("span", "");
    const fps = textElement("div", "monitor-fps group-tile-fps");
    footer.append(position, mediaMessage);
    stage.append(video, canvas, placeholder);
    tile.append(select, stage, footer, fps);
    root.append(tile);
    const overlay = new AnalysisOverlay(canvas, video, themeRoot, (key, values) => i18n.t(key, values));

    function render(): void {
      const sourceName = source?.name ?? run.source_id;
      const error = runErrorMessage(run, i18n);
      const displayState = error ? "failed" : playbackStopped && isRunActive(run) ? "stopping" : run.state;
      setText(name, sourceName);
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
      setText(position, videoTime(frame?.source_timestamp ?? 0));
      const key = `media_${state}`;
      setText(mediaMessage, error || (i18n.has(key) ? i18n.t(key) : ""));
      setText(fps, fpsSummary(playbackFps, run.processing_fps, i18n, run));
    }
    const client = new RunMediaClient(video, {
      onFrame(next) {
        if (disposed || playbackStopped) return;
        framePresented = true;
        frame = next?.run_id === run.id ? next : null;
        overlay.draw(frame);
        render();
        callbacks.frame(run.id, frame);
      },
      onPlaybackFps(value) {
        if (disposed || playbackStopped) return;
        playbackFps = value;
        setText(fps, fpsSummary(playbackFps, run.processing_fps, i18n, run));
        callbacks.fps?.(run.id, value);
      },
      onState(next) {
        if (disposed || (playbackStopped && next !== "closed")) return;
        state = next;
        if (next === "connecting") {
          frame = null;
          framePresented = false;
          overlay.draw(null);
          callbacks.frame(run.id, null);
        }
        render();
        callbacks.state();
      },
    });
    return {
      element: tile,
      client,
      get frame() { return frame; },
      get playbackFps() { return playbackFps; },
      get playing() { return ["connecting", "connected", "buffering"].includes(state); },
      update(next: Run, nextSource: Source | undefined, selected: boolean, stopPlayback: boolean): void {
        run = next;
        source = nextSource;
        const shouldStop = stopPlayback || run.playback_cancelled === true;
        if (playbackStopped !== shouldStop) {
          playbackStopped = shouldStop;
          connectedRun = false;
          if (shouldStop) {
            playbackFps = null;
            callbacks.fps?.(run.id, null);
            frame = null;
            framePresented = false;
            client.close();
            overlay.draw(null);
            callbacks.frame(run.id, null);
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
      redraw() { overlay.redraw(); render(); },
      close() { disposed = true; client.close(); overlay.draw(null); tile.remove(); },
    };
  }

  return {
    update(group: AnalysisBatch | null, sources: readonly Source[], selectedId: string, stopPlayback = false): void {
      const runs = group?.runs ?? [];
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
    frame(runId: string): FrameMetadata | null { return tiles.get(runId)?.frame ?? null; },
    playbackFps(runId: string): number | null { return tiles.get(runId)?.playbackFps ?? null; },
    playingSourceIds(group: AnalysisBatch | null): string[] {
      return (group?.runs ?? []).filter((run) => tiles.get(run.id)?.playing).map((run) => run.source_id);
    },
    redraw(): void { for (const tile of tiles.values()) tile.redraw(); },
    close(): void { for (const tile of tiles.values()) tile.close(); tiles.clear(); },
  };
}
