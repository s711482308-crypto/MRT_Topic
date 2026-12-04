import type { PipelinePosition } from "../domain/types";

export interface CanvasPort { node: string | null; port: string; direction: "input" | "output" }
interface PortDrag extends CanvasPort {
  id: number;
  control: HTMLButtonElement;
  start: PipelinePosition;
  point: PipelinePosition;
  moved: boolean;
}

interface PortDragCallbacks {
  blocked(): boolean;
  worldPosition(clientX: number, clientY: number): PipelinePosition;
  resetClick(): void;
  moved(drag: PortDrag, clientX: number, clientY: number): void;
  finished(moved: boolean): void;
  dropped(drag: PortDrag, clientX: number, clientY: number): void;
}

/** Own a port pointer gesture; the canvas retains graph validation and edits. */
export class CanvasPortDrag {
  private active: PortDrag | null = null;

  constructor(private readonly callbacks: PortDragCallbacks) {}

  get state(): PortDrag | null { return this.active; }
  get dragging(): boolean { return this.active !== null; }

  bind(control: HTMLButtonElement, port: CanvasPort): void {
    control.addEventListener("pointerdown", (event) => {
      if (this.active || this.callbacks.blocked() || event.isPrimary === false || event.button !== 0) return;
      this.callbacks.resetClick();
      this.active = { ...port, id: event.pointerId, control, start: { x: event.clientX, y: event.clientY },
        point: this.callbacks.worldPosition(event.clientX, event.clientY), moved: false };
      try { control.setPointerCapture(event.pointerId); } catch { this.active = null; }
    });
    control.addEventListener("pointermove", (event) => {
      const drag = this.current(control, event);
      if (!drag || this.callbacks.blocked()) return;
      if (!(event.buttons & 1)) { this.finish(); return; }
      if (!drag.moved && Math.hypot(event.clientX - drag.start.x, event.clientY - drag.start.y) <= 4) return;
      drag.moved = true;
      drag.point = this.callbacks.worldPosition(event.clientX, event.clientY);
      this.callbacks.moved(drag, event.clientX, event.clientY);
      event.preventDefault();
    });
    control.addEventListener("pointerup", (event) => {
      const drag = this.current(control, event);
      if (!drag) return;
      this.finish();
      if (drag.moved) {
        event.preventDefault();
        this.callbacks.dropped(drag, event.clientX, event.clientY);
      }
    });
    const cancel = (event: PointerEvent): void => { if (this.current(control, event)) this.finish(); };
    control.addEventListener("pointercancel", cancel);
    control.addEventListener("lostpointercapture", cancel);
  }

  private current(control: HTMLButtonElement, event: PointerEvent): PortDrag | null {
    return this.active?.control === control && this.active.id === event.pointerId ? this.active : null;
  }

  finish(): void {
    const drag = this.active;
    if (!drag) return;
    this.active = null;
    if (drag.control.hasPointerCapture(drag.id)) drag.control.releasePointerCapture(drag.id);
    this.callbacks.finished(drag.moved);
  }
}
