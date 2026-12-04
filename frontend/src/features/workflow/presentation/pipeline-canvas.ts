import type { JsonObject, NodeDescriptor, OutputPortDescriptor, PipelineCanvasCallbacks, PipelineEdgeSelection, PipelineLayout, PipelinePosition, PortConnection } from "../domain/types";
import { NODE_DRAG_TYPE } from "../domain/types";
import type { I18n } from "../../../shared/localization/i18n";
import { textElement } from "../../../shared/dom";
import { connectionIssue, pipelineNodes } from "../domain/pipeline-graph";
import { CanvasViewport } from "./canvas-viewport";
import { CanvasConnections, SVG_NS, portColor, portKey } from "./canvas-connections";
import { CanvasNodeDrag } from "./canvas-node-drag";
import { CanvasPortDrag } from "./canvas-port-drag";
import type { CanvasPort } from "./canvas-port-drag";
import { nodeTitle } from "./node-labels";

const ROOT = "@frame-source";

/** Render actual typed data ports. All positions and selection stay in memory. */
export class PipelineCanvas {
  private readonly viewport = textElement("div", "pipeline-viewport");
  private readonly size = textElement("div", "pipeline-canvas-size");
  private readonly world = textElement("div", "pipeline-canvas-world");
  private readonly cards = textElement("div", "pipeline-cards");
  private readonly edges = document.createElementNS(SVG_NS, "svg");
  private readonly hint = textElement("p", "pipeline-canvas-hint");
  private readonly zoomLevel = textElement("output", "pipeline-zoom-level");
  private readonly positions = new Map<string, PipelinePosition>();
  private readonly inputPorts = new Map<string, HTMLElement>();
  private readonly outputPorts = new Map<string, HTMLElement>();
  private readonly view: CanvasViewport;
  private readonly connections: CanvasConnections;
  private readonly nodeDrag: CanvasNodeDrag;
  private readonly portDrag: CanvasPortDrag;
  private configuration: JsonObject = {};
  private catalog: readonly NodeDescriptor[] = [];
  private roots: readonly OutputPortDescriptor[] = [];
  private selected: string | null = null;
  private selectedEdge: PipelineEdgeSelection | null = null;
  private disabled = false;
  private pending: PortConnection | null = null;
  private frame = 0;
  private readonly resize: ResizeObserver;
  private readonly viewWindow: Window | null;
  private disposed = false;
  private suppressClick = false;
  private readonly blur = (): void => { this.view.finishPan(); this.nodeDrag.finish(false); this.portDrag.finish(); };
  private readonly click = (event: MouseEvent): void => {
    if (!this.suppressClick || event.detail === 0) return;
    this.suppressClick = false; event.preventDefault(); event.stopImmediatePropagation();
  };
  private readonly dragOver = (event: DragEvent): void => {
    if (this.disabled || this.disposed || !this.callbacks.add || !event.dataTransfer?.types.includes(NODE_DRAG_TYPE)) return;
    event.preventDefault(); event.dataTransfer.dropEffect = "copy"; this.viewport.classList.add("drop-target");
  };
  private readonly dragLeave = (event: DragEvent): void => {
    if (!(event.relatedTarget instanceof Node) || !this.viewport.contains(event.relatedTarget)) this.viewport.classList.remove("drop-target");
  };
  private readonly drop = (event: DragEvent): void => {
    this.viewport.classList.remove("drop-target");
    const kind = event.dataTransfer?.getData(NODE_DRAG_TYPE);
    if (this.disabled || this.disposed || !this.callbacks.add || !kind || !this.catalog.some((descriptor) => descriptor.kind === kind)) return;
    event.preventDefault(); this.callbacks.add(kind, this.view.worldPosition(event.clientX, event.clientY));
  };

  constructor(root: HTMLElement, private readonly i18n: I18n, private readonly callbacks: PipelineCanvasCallbacks) {
    const tools = textElement("div", "pipeline-canvas-tools");
    const button = (label: string, click: () => void): void => {
      const control = textElement("button", "button", this.i18n.t(label)); control.type = "button";
      control.dataset.i18n = label; control.addEventListener("click", click); tools.append(control);
    };
    button("pipelineZoomOut", () => this.zoomBy(-1));
    button("pipelineZoomIn", () => this.zoomBy(1));
    tools.append(this.zoomLevel);
    button("pipelineFit", () => this.fit());
    this.edges.classList.add("pipeline-edges"); this.edges.setAttribute("role", "group");
    this.world.append(this.edges, this.cards); this.size.append(this.world); this.viewport.append(this.size);
    this.viewport.setAttribute("role", "region"); this.viewport.tabIndex = 0;
    root.append(tools, this.viewport, this.hint);
    this.viewport.addEventListener("click", this.click, true);
    this.viewport.addEventListener("dragover", this.dragOver);
    this.viewport.addEventListener("dragleave", this.dragLeave);
    this.viewport.addEventListener("drop", this.drop);
    this.viewWindow = root.ownerDocument.defaultView; this.viewWindow?.addEventListener("blur", this.blur);
    this.view = new CanvasViewport(this.viewport, this.world, this.zoomLevel, this.i18n, {
      blocked: () => this.disposed || this.disabled || this.nodeDrag.dragging || this.portDrag.dragging,
      resetClick: () => { this.suppressClick = false; },
      suppressClick: (value) => { this.suppressClick = value; },
      selectBackground: () => { this.pending = null; this.callbacks.select(null); this.focusViewport(); },
      beforeZoom: () => { this.portDrag.finish(); this.nodeDrag.finish(true); },
      changed: () => this.queueEdges(),
    });
    this.nodeDrag = new CanvasNodeDrag({
      blocked: () => this.disabled || this.disposed || this.view.panning || this.portDrag.dragging,
      scale: () => this.view.scale,
      layout: () => this.layout(),
      resetClick: () => { this.suppressClick = false; },
      suppressClick: (value) => { this.suppressClick = value; },
      changed: () => { this.updateBounds(); this.queueEdges(); },
      committed: (id, before) => { this.callbacks.select(id === ROOT ? null : id); this.callbacks.layoutChanged?.(before); this.focusNode(id); },
    });
    this.portDrag = new CanvasPortDrag({
      blocked: () => this.disabled || this.disposed || this.view.panning || this.nodeDrag.dragging,
      worldPosition: (x, y) => this.view.worldPosition(x, y),
      resetClick: () => { this.suppressClick = false; },
      moved: (drag, x, y) => {
        this.pending = drag.direction === "output" ? { node_id: drag.node, port: drag.port } : null;
        this.updatePortStates();
        const hovered = this.portAt(x, y);
        if (hovered?.classList.contains("compatible")) hovered.classList.add("drop-target");
        this.queueEdges();
      },
      finished: (moved) => {
        if (moved) { this.pending = null; this.suppressClick = true; }
        this.updatePortStates(); this.queueEdges();
      },
      dropped: (drag, x, y) => {
        const hovered = this.portAt(x, y), pair = this.connectionPair(drag, hovered ? this.portData(hovered) : null);
        if (pair) {
          this.callbacks.connect(pair.source, pair.target, pair.input);
          this.inputPorts.get(portKey(pair.target, pair.input))?.focus({ preventScroll: true });
        } else this.focusViewport();
      },
    });
    this.connections = new CanvasConnections(this.edges, this.world, this.i18n, (edge) => {
      if (this.disabled) return;
      this.pending = null; this.callbacks.selectEdge?.(edge); this.focusEdge(edge);
    }, () => this.selectedEdge);
    this.resize = new ResizeObserver(() => { this.view.refresh(); this.queueEdges(); }); this.resize.observe(root);
  }

  update(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[], selected: string | null, edge: PipelineEdgeSelection | null = null): void {
    this.configuration = configuration; this.catalog = catalog; this.roots = roots; this.selected = selected; this.selectedEdge = edge; this.render();
  }
  setDisabled(disabled: boolean): void {
    if (disabled) { this.view.finishPan(); this.nodeDrag.finish(false); this.portDrag.finish(); this.viewport.classList.remove("drop-target"); }
    this.disabled = disabled; for (const control of this.world.querySelectorAll<HTMLButtonElement>("button")) control.disabled = disabled;
    this.connections.setDisabled(disabled);
  }
  layout(): PipelineLayout { return Object.fromEntries([...this.positions].map(([id, point]) => [id, { ...point }])); }
  restoreLayout(layout: PipelineLayout): void { this.positions.clear(); for (const [id, point] of Object.entries(layout)) this.positions.set(id, { ...point }); }
  positionOf(id: string): PipelinePosition | null { const point = this.positions.get(id); return point ? { ...point } : null; }
  insertionPosition(): PipelinePosition { return this.view.insertionPosition(); }
  placeNode(id: string, point: PipelinePosition): void { this.positions.set(id, { x: Math.max(12, point.x), y: point.y }); }
  moveNode(id: string, dx: number, dy: number): boolean {
    if (this.disabled || !pipelineNodes(this.configuration).some((node) => node.id === id)) return false;
    const point = this.positions.get(id); if (!point) return false;
    const next = { x: Math.max(12, point.x + dx), y: point.y + dy };
    if (next.x === point.x && next.y === point.y) return false;
    Object.assign(point, next);
    for (const item of this.cards.children) if ((item as HTMLElement).dataset.nodeId === id) { (item as HTMLElement).style.left = `${point.x}px`; (item as HTMLElement).style.top = `${point.y}px`; }
    this.updateBounds(); this.queueEdges(); return true;
  }
  cancelConnection(render = true): void { this.pending = null; this.portDrag.finish(); if (render) this.render(); }
  disconnectSelection(): void { if (!this.disabled && this.selectedEdge) this.callbacks.disconnect?.(this.selectedEdge); }
  arrange(): void {
    if (this.disabled || this.disposed) return;
    this.view.finishPan(); this.nodeDrag.finish(true); const before = this.layout(); this.positions.clear(); this.render(); this.callbacks.layoutChanged?.(before);
  }
  zoomBy(direction: number): void { this.view.zoomBy(direction); }
  fit(): void { this.view.fit(); }
  renamePosition(id: string, renamed: string): void { const position = this.positions.get(id); if (position) { this.positions.set(renamed, position); this.positions.delete(id); } }
  private portData(control: HTMLElement): CanvasPort | null {
    const { pipelinePortNode: node, pipelinePort: port, pipelinePortDirection: direction } = control.dataset;
    return node && port && (direction === "input" || direction === "output") ? { node: node === ROOT ? null : node, port, direction } : null;
  }
  private portAt(clientX: number, clientY: number): HTMLElement | null {
    const control = this.viewport.ownerDocument.elementFromPoint(clientX, clientY)?.closest<HTMLElement>(".pipeline-port");
    return control && this.viewport.contains(control) ? control : null;
  }
  private connectionPair(first: CanvasPort, second: CanvasPort | null): { source: PortConnection; target: string; input: string } | null {
    if (!second || first.direction === second.direction) return null;
    const output = first.direction === "output" ? first : second, input = first.direction === "input" ? first : second;
    return input.node === null ? null : { source: { node_id: output.node, port: output.port }, target: input.node, input: input.port };
  }
  private updatePortStates(): void {
    const current = this.portDrag.state;
    const inputDrag = current?.moved && current.direction === "input" ? current : null;
    this.viewport.classList.toggle("connecting", !!this.pending || !!inputDrag);
    for (const control of [...this.inputPorts.values(), ...this.outputPorts.values()]) {
      const port = this.portData(control); if (!port) continue;
      const pair = inputDrag ? this.connectionPair(inputDrag, port) : this.pending ? this.connectionPair({ node: this.pending.node_id, port: this.pending.port, direction: "output" }, port) : null;
      const issue = pair ? connectionIssue(this.configuration, this.catalog, this.roots, pair.source, pair.target, pair.input) : null;
      control.classList.toggle("compatible", !!pair && !issue);
      control.classList.toggle("incompatible", !!pair && !!issue);
      control.classList.toggle("pending", inputDrag ? port.direction === "input" && port.node === inputDrag.node && port.port === inputDrag.port
        : !!this.pending && port.direction === "output" && port.node === this.pending.node_id && port.port === this.pending.port);
      control.classList.remove("drop-target");
    }
    this.hint.textContent = this.pending ? this.i18n.t("pipelineTypedConnectPending", { node: this.pending.node_id ?? this.i18n.t("pipelineFrameSource"), port: this.pending.port })
      : this.i18n.t("pipelineGraphHelp");
  }
  private bindPort(control: HTMLButtonElement, port: CanvasPort): void {
    control.dataset.pipelinePortNode = port.node ?? ROOT; control.dataset.pipelinePort = port.port; control.dataset.pipelinePortDirection = port.direction;
    this.portDrag.bind(control, port);
  }
  private output(node: string | null, port: OutputPortDescriptor): HTMLButtonElement {
    const control = textElement("button", "pipeline-port output");
    control.type = "button";
    const dot = textElement("span", "pipeline-port-dot"); dot.setAttribute("aria-hidden", "true");
    control.style.setProperty("--pipeline-port-color", portColor(port.type));
    control.append(textElement("span", "pipeline-port-label", port.name), textElement("small", "pipeline-port-type", port.type), dot);
    control.setAttribute("aria-label", this.i18n.t("pipelineTypedOutputPort", { node: node ?? this.i18n.t("pipelineFrameSource"), port: port.name, type: port.type }));
    control.title = port.type;
    control.addEventListener("click", () => {
      if (this.disabled) return;
      this.pending = this.pending?.node_id === node && this.pending.port === port.name ? null : { node_id: node, port: port.name };
      this.callbacks.select(node); this.outputPorts.get(portKey(node, port.name))?.focus({ preventScroll: true });
    });
    this.bindPort(control, { node, port: port.name, direction: "output" });
    this.outputPorts.set(portKey(node, port.name), control); return control;
  }
  private card(id: string, title: string, subtitle: string, layer: number, row: number, selected: boolean): HTMLElement {
    if (!this.positions.has(id)) this.positions.set(id, { x: 24 + layer * 285, y: 24 + row * 260 });
    const card = textElement("article", `pipeline-node${selected ? " selected" : ""}`); card.dataset.nodeId = id;
    const heading = textElement("button", "pipeline-node-heading"); heading.type = "button";
    heading.append(textElement("strong", "", title), textElement("small", "", subtitle));
    heading.setAttribute("aria-label", this.i18n.t("pipelineSelectNode", { role: title })); heading.setAttribute("aria-pressed", String(selected));
    heading.addEventListener("click", () => { if (!this.disabled) { this.callbacks.select(id === ROOT ? null : id); this.focusNode(id); } });
    this.nodeDrag.bind(heading, card, this.positions.get(id)!); card.append(heading); this.cards.append(card); return card;
  }
  private render(): void {
    this.portDrag.finish();
    const nodes = pipelineNodes(this.configuration), byId = new Map(nodes.map((node) => [node.id, node]));
    const rows = new Map<number, number>();
    const depth = (id: string, trail = new Set<string>()): number => {
      if (trail.has(id)) return 1;
      const sources = Object.values(byId.get(id)?.connections ?? {});
      return sources.length ? Math.min(12, 1 + Math.max(...sources.map((edge) => edge.node_id === null ? 0 : depth(edge.node_id, new Set([...trail, id]))))) : 1;
    };
    this.inputPorts.clear(); this.outputPorts.clear(); this.cards.replaceChildren();
    if (this.pending) {
      const pending = this.pending;
      const ports = pending.node_id === null ? this.roots : this.catalog.find((entry) => entry.kind === byId.get(pending.node_id!)?.kind)?.output_ports ?? [];
      if (!ports.some((port) => port.name === pending.port)) this.pending = null;
    }
    this.viewport.setAttribute("aria-label", this.i18n.t("pipelineGraph"));
    this.edges.setAttribute("aria-label", this.i18n.t("pipelineConnections"));
    const root = this.card(ROOT, this.i18n.t("pipelineFrameSource"), "FrameInput", 0, 0, false); root.classList.add("entry-node");
    for (const port of this.roots) root.append(this.output(null, port));
    for (const node of nodes) {
      const descriptor = this.catalog.find((entry) => entry.kind === node.kind), layer = depth(node.id), row = rows.get(layer) ?? 0; rows.set(layer, row + 1);
      const card = this.card(node.id, nodeTitle(descriptor, this.i18n, node.kind), this.i18n.t(descriptor?.scope === "group" ? "pipelineGroupScope" : "pipelineSourceScope"), layer, row, node.id === this.selected);
      card.dataset.scope = descriptor?.scope ?? "source";
      const identifier = textElement("p", "pipeline-node-provider", node.id); identifier.title = `${node.id}\n${node.kind}`; card.append(identifier);
      const missing = descriptor?.input_ports.filter((port) => port.required && !node.connections[port.name]) ?? [];
      card.classList.toggle("missing-kind", !descriptor); card.classList.toggle("missing-input", !!missing.length);
      const inputs = textElement("div", "pipeline-node-inputs");
      for (const port of descriptor?.input_ports ?? []) {
        const edge = node.connections[port.name];
        const control = textElement("button", `pipeline-port input${edge ? " connected" : ""}${port.required && !edge ? " required-missing" : ""}`); control.type = "button";
        const dot = textElement("span", "pipeline-port-dot"); dot.setAttribute("aria-hidden", "true");
        control.style.setProperty("--pipeline-port-color", portColor(port.type));
        control.append(dot, textElement("span", "pipeline-port-label", `${port.name}${port.required ? " *" : ""}`), textElement("small", "pipeline-port-type", port.type));
        control.setAttribute("aria-label", this.i18n.t("pipelineTypedInputPort", { node: node.id, port: port.name, type: port.type }));
        const accepted = (port.accepted_types ?? [port.type]).join(" / ");
        control.title = edge ? `${edge.node_id ?? this.i18n.t("pipelineFrameSource")}.${edge.port}\n${accepted}` : `${this.i18n.t("pipelineDisconnected")}\n${accepted}`;
        control.addEventListener("click", () => {
          if (this.disabled) return;
          if (this.pending) { const edge = this.pending; this.pending = null; this.callbacks.connect(edge, node.id, port.name); this.inputPorts.get(portKey(node.id, port.name))?.focus({ preventScroll: true }); }
          else { this.callbacks.select(node.id); this.inputPorts.get(portKey(node.id, port.name))?.focus({ preventScroll: true }); }
        });
        this.bindPort(control, { node: node.id, port: port.name, direction: "input" });
        inputs.append(control); this.inputPorts.set(portKey(node.id, port.name), control);
      }
      card.append(inputs);
      for (const port of descriptor?.output_ports ?? []) card.append(this.output(node.id, port));
      if (!descriptor || missing.length) {
        const warning = textElement("p", "pipeline-node-warning", this.i18n.t(!descriptor ? "pipelineMissingNodeType" : "pipelineRequiredConnections", { count: missing.length }));
        warning.title = !descriptor ? node.kind : missing.map((port) => port.name).join(", "); card.append(warning);
      }
    }
    this.updatePortStates(); this.setDisabled(this.disabled); this.updateBounds(); this.queueEdges();
  }
  private updateBounds(): void {
    let width = 800, height = 420, top = 0;
    for (const item of this.cards.children) {
      const card = item as HTMLElement;
      width = Math.max(width, card.offsetLeft + card.offsetWidth + 32);
      height = Math.max(height, card.offsetTop + card.offsetHeight + 40);
      top = Math.min(top, card.offsetTop - 24);
    }
    this.view.setBounds(width, height, top);
  }
  private queueEdges(): void { if (!this.disposed && !this.frame) this.frame = requestAnimationFrame(() => { this.frame = 0; this.drawEdges(); }); }
  private drawEdges(): void {
    this.connections.render({
      configuration: this.configuration, catalog: this.catalog, roots: this.roots,
      selected: this.selected, selectedEdge: this.selectedEdge, disabled: this.disabled,
      width: this.view.width, height: this.view.height, scale: this.view.scale,
      inputPorts: this.inputPorts, outputPorts: this.outputPorts, drag: this.portDrag.state,
    });
  }
  refresh(): void { this.render(); }
  focusNode(id: string): void { for (const card of this.cards.children) if ((card as HTMLElement).dataset.nodeId === id) card.querySelector<HTMLButtonElement>(".pipeline-node-heading")?.focus({ preventScroll: true }); }
  focusEdge(edge: PipelineEdgeSelection): void { this.connections.focus(edge); }
  focusViewport(): void { this.viewport.focus({ preventScroll: true }); }
  hasFocus(): boolean { return this.viewport.contains(this.viewport.ownerDocument.activeElement); }
  dispose(): void {
    if (this.disposed) return; this.disposed = true; this.blur();
    this.viewport.removeEventListener("dragover", this.dragOver); this.viewport.removeEventListener("dragleave", this.dragLeave); this.viewport.removeEventListener("drop", this.drop);
    this.viewport.removeEventListener("click", this.click, true); this.view.dispose();
    this.viewWindow?.removeEventListener("blur", this.blur); this.resize.disconnect(); if (this.frame) cancelAnimationFrame(this.frame);
  }
}
