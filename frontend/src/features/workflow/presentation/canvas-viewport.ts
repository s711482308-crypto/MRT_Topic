import type { I18n } from "../../../shared/localization/i18n";
import type { PipelinePosition } from "../domain/types";
import { clampCanvasZoom, wheelDeltaPixels, zoomViewportAt } from "../domain/viewport";

interface ViewportCallbacks {
  blocked(): boolean;
  resetClick(): void;
  suppressClick(value: boolean): void;
  selectBackground(): void;
  beforeZoom(): void;
  changed(): void;
}

/** Own viewport coordinates and pointer capture, independently of graph edits. */
export class CanvasViewport {
  private zoom = 0.8;
  private offset: PipelinePosition = { x: 0, y: 0 };
  private top = 0;
  private pan: { id: number; start: PipelinePosition; last: PipelinePosition; moved: boolean } | null = null;
  width = 900;
  height = 550;

  constructor(private readonly viewport: HTMLElement, private readonly world: HTMLElement,
    private readonly zoomLevel: HTMLElement, private readonly i18n: I18n, private readonly callbacks: ViewportCallbacks) {
    viewport.addEventListener("wheel", this.wheel, { passive: false });
    viewport.addEventListener("pointerdown", this.pointerDown);
    viewport.addEventListener("pointermove", this.pointerMove);
    viewport.addEventListener("pointerup", this.pointerUp);
    viewport.addEventListener("pointercancel", this.pointerCancel);
    viewport.addEventListener("lostpointercapture", this.pointerCancel);
    this.refresh();
  }

  get scale(): number { return this.zoom; }
  get panning(): boolean { return this.pan !== null; }

  private readonly pointerDown = (event: PointerEvent): void => {
    this.callbacks.resetClick();
    if (this.callbacks.blocked() || this.pan || event.isPrimary === false || event.button !== 0
        || !(event.target instanceof Element) || event.target.closest(".pipeline-node,[role='button'],button,input,textarea,select,a")) return;
    const rectangle = this.viewport.getBoundingClientRect(), left = rectangle.left + this.viewport.clientLeft, top = rectangle.top + this.viewport.clientTop;
    if (event.clientX < left || event.clientY < top || event.clientX >= left + this.viewport.clientWidth || event.clientY >= top + this.viewport.clientHeight) return;
    const point = { x: event.clientX, y: event.clientY };
    this.pan = { id: event.pointerId, start: point, last: point, moved: false };
    try { this.viewport.setPointerCapture(event.pointerId); } catch { this.pan = null; return; }
    event.preventDefault(); this.viewport.focus({ preventScroll: true });
  };
  private readonly pointerMove = (event: PointerEvent): void => {
    const pan = this.pan; if (!pan || pan.id !== event.pointerId) return;
    if (!(event.buttons & 1)) { this.finishPan(); return; }
    if (!pan.moved && Math.hypot(event.clientX - pan.start.x, event.clientY - pan.start.y) <= 4) return;
    pan.moved = true; this.viewport.classList.add("panning");
    this.offset = { x: this.offset.x + event.clientX - pan.last.x, y: this.offset.y + event.clientY - pan.last.y };
    pan.last = { x: event.clientX, y: event.clientY };
    event.preventDefault(); this.refresh();
  };
  private readonly pointerUp = (event: PointerEvent): void => {
    const pan = this.pan; if (!pan || pan.id !== event.pointerId) return;
    this.callbacks.suppressClick(pan.moved); this.finishPan(); event.preventDefault();
    if (!pan.moved && !this.callbacks.blocked()) this.callbacks.selectBackground();
  };
  private readonly pointerCancel = (event: PointerEvent): void => { if (this.pan?.id === event.pointerId) this.finishPan(); };
  private readonly wheel = (event: WheelEvent): void => {
    if (event.target instanceof Element
        && event.target.closest("input,textarea,select,[contenteditable]:not([contenteditable='false'])")) return;
    const lineHeight = Number.parseFloat(getComputedStyle(this.viewport).lineHeight) || 16;
    const delta = wheelDeltaPixels(event.deltaY, event.deltaMode, this.viewport.clientHeight, lineHeight);
    if (!delta) return;
    event.preventDefault(); event.stopPropagation();
    const rectangle = this.viewport.getBoundingClientRect();
    const anchor = {
      x: Math.max(0, Math.min(this.viewport.clientWidth, event.clientX - rectangle.left - this.viewport.clientLeft)),
      y: Math.max(0, Math.min(this.viewport.clientHeight, event.clientY - rectangle.top - this.viewport.clientTop)),
    };
    this.setZoom(this.zoom * Math.exp(-delta * 0.002), anchor);
  };

  zoomBy(direction: number): void { this.setZoom(this.zoom * 1.2 ** direction); }
  fit(): void {
    const width = this.viewport.clientWidth, height = this.viewport.clientHeight;
    if (!width || !height) return;
    this.callbacks.beforeZoom();
    const contentHeight = this.height - this.top;
    this.zoom = clampCanvasZoom(Math.min(1, Math.max(1, width - 24) / this.width, Math.max(1, height - 24) / contentHeight));
    this.offset = { x: (width - this.width * this.zoom) / 2, y: (height - contentHeight * this.zoom) / 2 - this.top * this.zoom };
    this.refresh(); this.callbacks.changed();
  }
  private setZoom(zoom: number, anchor = { x: this.viewport.clientWidth / 2, y: this.viewport.clientHeight / 2 }): void {
    this.callbacks.beforeZoom();
    const next = zoomViewportAt({ zoom: this.zoom, offset: this.offset }, zoom, anchor);
    this.zoom = next.zoom; this.offset = next.offset; this.refresh(); this.callbacks.changed();
  }
  refresh(): void {
    this.zoomLevel.textContent = `${Math.round(this.zoom * 100)}%`;
    this.zoomLevel.setAttribute("aria-label", this.i18n.t("pipelineZoomPercent", { percent: Math.round(this.zoom * 100) }));
    this.world.style.width = `${this.width}px`; this.world.style.height = `${this.height}px`;
    this.world.style.transform = `translate(${this.offset.x}px, ${this.offset.y}px) scale(${this.zoom})`;
  }
  setBounds(width: number, height: number, top = 0): void { this.width = width; this.height = height; this.top = top; this.refresh(); }
  insertionPosition(): PipelinePosition {
    return { x: Math.max(12, (this.viewport.clientWidth / 2 - this.offset.x) / this.zoom - 112), y: (this.viewport.clientHeight / 2 - this.offset.y) / this.zoom - 70 };
  }
  worldPosition(clientX: number, clientY: number): PipelinePosition {
    const rectangle = this.viewport.getBoundingClientRect();
    return { x: (clientX - rectangle.left - this.viewport.clientLeft - this.offset.x) / this.zoom,
      y: (clientY - rectangle.top - this.viewport.clientTop - this.offset.y) / this.zoom };
  }
  finishPan(): void {
    const pan = this.pan; this.pan = null; this.viewport.classList.remove("panning");
    if (pan && this.viewport.hasPointerCapture(pan.id)) this.viewport.releasePointerCapture(pan.id);
  }
  dispose(): void {
    this.finishPan();
    this.viewport.removeEventListener("wheel", this.wheel);
    this.viewport.removeEventListener("pointerdown", this.pointerDown); this.viewport.removeEventListener("pointermove", this.pointerMove);
    this.viewport.removeEventListener("pointerup", this.pointerUp); this.viewport.removeEventListener("pointercancel", this.pointerCancel);
    this.viewport.removeEventListener("lostpointercapture", this.pointerCancel);
  }
}
