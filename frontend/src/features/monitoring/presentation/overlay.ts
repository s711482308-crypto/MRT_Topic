import { canonicalAlertLevel } from "../../../shared/status";
import { setAttribute, setHidden, setText } from "../../../shared/dom";
import type { FrameMetadata, OverlayStyle, OverlayTranslate } from "../domain/types";

export function showFrameAlert(badge: HTMLElement, value: unknown, t: OverlayTranslate): void {
  const level = canonicalAlertLevel(value);
  const key = level === "extreme" ? "levelExtreme" : level === "alert" ? "levelAlert" : null;
  setHidden(badge, !key);
  setAttribute(badge, "data-level", key ? level : null);
  setText(badge, key ? t(key) : "");
}

export class AnalysisOverlay {
  private lastFrame: FrameMetadata | null = null;
  private themeKey = "";
  private style: OverlayStyle | null = null;

  constructor(private canvas: HTMLCanvasElement, private video: HTMLVideoElement,
    private root: HTMLElement, private t: OverlayTranslate) {}

  draw(frame: FrameMetadata | null): void {
    this.lastFrame = frame;
    const context = this.canvas.getContext("2d");
    if (!context) return;
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const ratio = window.devicePixelRatio || 1;
    const pixelWidth = Math.round(rect.width * ratio);
    const pixelHeight = Math.round(rect.height * ratio);
    if (this.canvas.width !== pixelWidth || this.canvas.height !== pixelHeight) {
      this.canvas.width = pixelWidth;
      this.canvas.height = pixelHeight;
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, rect.width, rect.height);
    if (!frame) return;
    const style = this.colors();
    const level = canonicalAlertLevel(frame.alert_level);
    const color = level ? style[level] : style.unknown;
    const videoWidth = this.video.videoWidth || frame.width;
    const videoHeight = this.video.videoHeight || frame.height;
    const contain = Math.min(rect.width / videoWidth, rect.height / videoHeight);
    const scaleX = videoWidth * contain / frame.width;
    const scaleY = videoHeight * contain / frame.height;
    const offsetX = (rect.width - videoWidth * contain) / 2;
    const offsetY = (rect.height - videoHeight * contain) / 2;
    context.lineWidth = style.lineWidth;
    context.font = `${style.fontSize}px ${style.font}`;
    context.textBaseline = "top";

    const box = (bbox: number[], lines: string[]): void => {
      if (bbox.length !== 4 || !bbox.every(Number.isFinite) || bbox[2] <= bbox[0] || bbox[3] <= bbox[1]) return;
      const x = offsetX + bbox[0] * scaleX;
      const y = offsetY + bbox[1] * scaleY;
      const width = (bbox[2] - bbox[0]) * scaleX;
      const height = (bbox[3] - bbox[1]) * scaleY;
      context.strokeStyle = color;
      context.strokeRect(x, y, width, height);
      const labelWidth = Math.min(rect.width, Math.max(...lines.map((line) => context.measureText(line).width)) + 8);
      const labelHeight = lines.length * (style.fontSize + 3) + 6;
      const labelX = Math.max(0, Math.min(x, rect.width - labelWidth));
      const labelY = Math.max(0, y - labelHeight);
      context.globalAlpha = 0.92;
      context.fillStyle = style.background;
      context.fillRect(labelX, labelY, labelWidth, labelHeight);
      context.globalAlpha = 1;
      context.fillStyle = color;
      lines.forEach((line, index) => context.fillText(line, labelX + 4, labelY + 3 + index * (style.fontSize + 3), labelWidth - 8));
    };
    for (const person of frame.persons) {
      const first = [this.t("personId", { id: person.id }), `${Math.round(person.confidence * 100)}%`];
      if (person.global_id != null) first.unshift(this.t("groupPersonId", { id: person.global_id }));
      if (person.holder) first.push(this.t("holder"));
      else if (person.marked) first.push(this.t("marked"));
      const lines = [first.join(" · ")];
      if (person.action_label) lines.push(`${person.action_label}${person.action_score == null ? "" : ` ${Math.round(person.action_score * 100)}%`}`);
      box(person.bbox, lines);
    }
    for (const object of frame.objects) {
      const key = `label_${object.label}`;
      const translated = this.t(key);
      box(object.bbox, [`${translated === key ? object.label : translated} ${Math.round(object.confidence * 100)}%`]);
    }
  }

  redraw(): void { this.draw(this.lastFrame); }

  private colors(): OverlayStyle {
    const key = this.root.dataset.theme ?? "";
    if (this.style && this.themeKey === key) return this.style;
    const css = getComputedStyle(this.root);
    this.themeKey = key;
    return this.style = {
      normal: css.getPropertyValue("--success").trim(), alert: css.getPropertyValue("--warning").trim(),
      extreme: css.getPropertyValue("--danger").trim(), unknown: css.getPropertyValue("--muted").trim(),
      background: css.getPropertyValue("--surface").trim(), font: css.getPropertyValue("--font-family").trim() || css.fontFamily,
      fontSize: parseFloat(css.getPropertyValue("--overlay-font-size")),
      lineWidth: parseFloat(css.getPropertyValue("--overlay-line-width")),
    };
  }
}
