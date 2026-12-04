import type { PipelineShortcut } from "./types";

/** Resolve keys without owning events; the editor owns focus, dialogs and guards. */
export function pipelineShortcut(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey" | "isComposing">, editingText: boolean): PipelineShortcut | null {
  if (event.isComposing || event.altKey) return null;
  const key = event.key.toLowerCase(), command = event.ctrlKey || event.metaKey;
  if (command && key === "s") return { kind: "apply" };
  if (editingText) return null;
  if (command) {
    if (key === "z") return { kind: event.shiftKey ? "redo" : "undo" };
    if (key === "y") return { kind: "redo" };
    const commands = { c: "copy", x: "cut", v: "paste", d: "duplicate" } as const;
    return key in commands ? { kind: commands[key as keyof typeof commands] } : null;
  }
  if (key === "delete" || key === "backspace") return { kind: "delete" };
  if (key === "escape") return { kind: "cancel" };
  if (key === "+" || key === "=") return { kind: "zoom-in" };
  if (key === "-" || key === "_") return { kind: "zoom-out" };
  if (key === "f" || key === "0") return { kind: "fit" };
  const direction = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] }[key];
  if (!direction) return null;
  const step = event.shiftKey ? 50 : 10;
  return { kind: "move", dx: direction[0] * step, dy: direction[1] * step };
}

export function isTextEntry(target: EventTarget | null): boolean {
  return target instanceof Element && !!target.closest("input,textarea,select,[contenteditable]:not([contenteditable='false']),[role='textbox']");
}
