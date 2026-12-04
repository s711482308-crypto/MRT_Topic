import type { PipelinePosition, PipelineViewportState } from "./types";

export const MIN_CANVAS_ZOOM = 0.12;
export const MAX_CANVAS_ZOOM = 1.6;

export function clampCanvasZoom(value: number): number {
  return Number.isFinite(value) ? Math.max(MIN_CANVAS_ZOOM, Math.min(MAX_CANVAS_ZOOM, value)) : 0.8;
}

/** Convert WheelEvent pixel, line or page deltas to bounded CSS pixels. */
export function wheelDeltaPixels(delta: number, mode: number, pageHeight: number, lineHeight = 16): number {
  if (!Number.isFinite(delta)) return 0;
  const pixels = delta * (mode === 1 ? Math.max(1, lineHeight) : mode === 2 ? Math.max(1, pageHeight) : 1);
  return Math.max(-600, Math.min(600, pixels));
}

/** Keep the same world point under a viewport-local anchor as scale changes. */
export function zoomViewportAt(state: PipelineViewportState, requestedZoom: number, anchor: PipelinePosition): PipelineViewportState {
  const zoom = clampCanvasZoom(requestedZoom);
  return {
    zoom,
    offset: {
      x: anchor.x - (anchor.x - state.offset.x) * zoom / state.zoom,
      y: anchor.y - (anchor.y - state.offset.y) * zoom / state.zoom,
    },
  };
}
