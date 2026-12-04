import type { PipelineLayout, PipelinePosition } from "../domain/types";

interface NodeDragCallbacks {
  blocked(): boolean;
  scale(): number;
  layout(): PipelineLayout;
  resetClick(): void;
  suppressClick(value: boolean): void;
  changed(): void;
  committed(id: string, before: PipelineLayout): void;
}

interface NodeDrag {
  id: number;
  heading: HTMLButtonElement;
  card: HTMLElement;
  position: PipelinePosition;
  start: PipelinePosition;
  initial: PipelinePosition;
  layout: PipelineLayout;
  moved: boolean;
}

function place(card: HTMLElement, position: PipelinePosition): void {
  card.style.left = `${position.x}px`;
  card.style.top = `${position.y}px`;
}

/** Own one node-position transaction; cancellation restores its initial layout. */
export class CanvasNodeDrag {
  private active: NodeDrag | null = null;

  constructor(private readonly callbacks: NodeDragCallbacks) {}

  get dragging(): boolean { return this.active !== null; }

  bind(heading: HTMLButtonElement, card: HTMLElement, position: PipelinePosition): void {
    place(card, position);
    heading.addEventListener("pointerdown", (event) => {
      if (this.active || this.callbacks.blocked() || event.isPrimary === false || event.button !== 0) return;
      this.callbacks.resetClick();
      try { heading.setPointerCapture(event.pointerId); } catch { return; }
      this.active = { id: event.pointerId, heading, card, position, start: { x: event.clientX, y: event.clientY },
        initial: { ...position }, layout: this.callbacks.layout(), moved: false };
    });
    heading.addEventListener("pointermove", (event) => {
      const drag = this.current(heading, event);
      if (!drag || this.callbacks.blocked()) return;
      if (!(event.buttons & 1)) { this.finish(true); return; }
      const dx = event.clientX - drag.start.x, dy = event.clientY - drag.start.y;
      if (!drag.moved && Math.hypot(dx, dy) <= 4) return;
      drag.moved = true;
      position.x = Math.max(12, drag.initial.x + dx / this.callbacks.scale());
      position.y = drag.initial.y + dy / this.callbacks.scale();
      place(card, position);
      this.callbacks.changed();
    });
    heading.addEventListener("pointerup", (event) => {
      const drag = this.current(heading, event);
      if (!drag) return;
      this.callbacks.suppressClick(drag.moved);
      this.finish(true);
    });
    const cancel = (event: PointerEvent): void => { if (this.current(heading, event)) this.finish(false); };
    heading.addEventListener("pointercancel", cancel);
    heading.addEventListener("lostpointercapture", cancel);
  }

  private current(heading: HTMLButtonElement, event: PointerEvent): NodeDrag | null {
    return this.active?.heading === heading && this.active.id === event.pointerId ? this.active : null;
  }

  finish(commit: boolean): void {
    const drag = this.active;
    if (!drag) return;
    this.active = null;
    if (drag.heading.hasPointerCapture(drag.id)) drag.heading.releasePointerCapture(drag.id);
    if (!commit) {
      Object.assign(drag.position, drag.initial);
      place(drag.card, drag.position);
      this.callbacks.changed();
    } else if (drag.moved) this.callbacks.committed(drag.card.dataset.nodeId!, drag.layout);
  }
}
