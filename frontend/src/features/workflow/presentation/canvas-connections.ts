import type { I18n } from "../../../shared/localization/i18n";
import { connectionIssue, outputType, pipelineNodes } from "../domain/pipeline-graph";
import type { JsonObject, NodeDescriptor, OutputPortDescriptor, PipelineEdgeSelection, PipelinePosition } from "../domain/types";

export const SVG_NS = "http://www.w3.org/2000/svg";
export const portKey = (node: string | null, port: string): string => JSON.stringify([node, port]);
const edgeKey = (edge: PipelineEdgeSelection): string => JSON.stringify([edge.target, edge.input]);
export function portColor(type: string): string {
  const colors = ["brand", "success", "warning", "muted", "text"];
  const hash = [...type].reduce((value, character) => (value * 31 + character.charCodeAt(0)) >>> 0, 0);
  return `var(--${colors[hash % colors.length]})`;
}

interface ConnectionView {
  configuration: JsonObject;
  catalog: readonly NodeDescriptor[];
  roots: readonly OutputPortDescriptor[];
  selected: string | null;
  selectedEdge: PipelineEdgeSelection | null;
  disabled: boolean;
  width: number;
  height: number;
  scale: number;
  inputPorts: ReadonlyMap<string, HTMLElement>;
  outputPorts: ReadonlyMap<string, HTMLElement>;
  drag: { node: string | null; port: string; direction: "input" | "output"; point: PipelinePosition; moved: boolean } | null;
}

/** Own SVG hit targets and focus; graph selection remains in the editor. */
export class CanvasConnections {
  private readonly controls = new Map<string, SVGPathElement>();
  private disabled = false;
  constructor(private readonly svg: SVGSVGElement, private readonly world: HTMLElement,
    private readonly i18n: I18n, private readonly select: (edge: PipelineEdgeSelection) => void,
    private readonly selection: () => PipelineEdgeSelection | null) {}

  setDisabled(disabled: boolean): void { this.disabled = disabled; for (const control of this.controls.values()) control.setAttribute("tabindex", disabled ? "-1" : "0"); }
  focus(edge: PipelineEdgeSelection): void { this.controls.get(edgeKey(edge))?.focus({ preventScroll: true }); }

  render(view: ConnectionView): void {
    this.disabled = view.disabled;
    const focused = this.svg.contains(document.activeElement) ? view.selectedEdge : null;
    this.controls.clear();
    this.svg.replaceChildren(); this.svg.setAttribute("viewBox", `0 0 ${view.width} ${view.height}`);
    this.svg.setAttribute("width", String(view.width)); this.svg.setAttribute("height", String(view.height));
    this.svg.setAttribute("aria-label", this.i18n.t("pipelineConnections"));
    const world = this.world.getBoundingClientRect();
    const anchor = (element: HTMLElement, output: boolean): PipelinePosition => {
      const dot = element.querySelector<HTMLElement>(".pipeline-port-dot"), rect = (dot ?? element).getBoundingClientRect();
      return { x: ((dot ? rect.left + rect.width / 2 : output ? rect.right : rect.left) - world.left) / view.scale, y: (rect.top + rect.height / 2 - world.top) / view.scale };
    };
    const curve = (first: PipelinePosition, second: PipelinePosition): string => {
      const bend = Math.max(40, Math.abs(second.x - first.x) * 0.45);
      return `M${first.x},${first.y} C${first.x + bend},${first.y} ${second.x - bend},${second.y} ${second.x},${second.y}`;
    };
    for (const node of pipelineNodes(view.configuration)) for (const [input, edge] of Object.entries(node.connections)) {
      const from = view.outputPorts.get(portKey(edge.node_id, edge.port)), to = view.inputPorts.get(portKey(node.id, input)); if (!from || !to) continue;
      const selection: PipelineEdgeSelection = { target: node.id, input };
      const picked = !!view.selectedEdge && edgeKey(selection) === edgeKey(view.selectedEdge);
      const group = document.createElementNS(SVG_NS, "g"); group.classList.add("pipeline-edge"); group.classList.toggle("selected", picked);
      group.classList.toggle("related", node.id === view.selected || edge.node_id === view.selected);
      group.classList.toggle("invalid", !!connectionIssue(view.configuration, view.catalog, view.roots, edge, node.id, input));
      group.style.setProperty("--pipeline-port-color", portColor(outputType(view.configuration, view.catalog, view.roots, edge) ?? ""));
      const path = document.createElementNS(SVG_NS, "path"); path.classList.add("pipeline-edge-line"); path.setAttribute("d", curve(anchor(from, true), anchor(to, false)));
      path.setAttribute("aria-hidden", "true"); path.classList.toggle("selected", picked); group.append(path);
      const hit = document.createElementNS(SVG_NS, "path"); hit.classList.add("pipeline-edge-hit"); hit.setAttribute("d", path.getAttribute("d")!);
      hit.style.stroke = "transparent"; hit.style.strokeWidth = "14px"; hit.style.fill = "none"; hit.style.pointerEvents = "stroke";
      hit.setAttribute("tabindex", view.disabled ? "-1" : "0"); hit.setAttribute("role", "button"); hit.setAttribute("aria-pressed", String(picked));
      hit.setAttribute("aria-label", this.i18n.t("pipelineSelectConnection", { source: `${edge.node_id ?? this.i18n.t("pipelineFrameSource")}.${edge.port}`, target: node.id, input }));
      const select = (): void => { if (!this.disabled) this.select(selection); };
      hit.addEventListener("click", (event) => { event.stopPropagation(); select(); });
      hit.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); select(); } });
      hit.addEventListener("focus", () => { const current = this.selection(); if (!current || edgeKey(current) !== edgeKey(selection)) select(); });
      this.controls.set(edgeKey(selection), hit); group.append(hit); this.svg.append(group);
    }
    const drag = view.drag;
    if (drag?.moved) {
      const origin = (drag.direction === "output" ? view.outputPorts : view.inputPorts).get(portKey(drag.node, drag.port));
      if (origin) {
        const point = anchor(origin, drag.direction === "output"), preview = document.createElementNS(SVG_NS, "path");
        preview.classList.add("pipeline-edge-preview"); preview.setAttribute("aria-hidden", "true");
        preview.style.setProperty("--pipeline-port-color", origin.style.getPropertyValue("--pipeline-port-color"));
        preview.setAttribute("d", curve(drag.direction === "output" ? point : drag.point, drag.direction === "output" ? drag.point : point)); this.svg.append(preview);
      }
    }
    if (focused) this.focus(focused);
  }
}
