import { textElement } from "../../../shared/dom";
import type { I18n } from "../../../shared/localization/i18n";
import { connectionIssue, pipelineNodes } from "../domain/pipeline-graph";
import type { PipelineInspectorActions, PipelineInspectorState, PortConnection } from "../domain/types";
import { schemaFields } from "./schema-fields";
import { nodeTitle } from "./node-labels";

const endpointValue = (edge: PortConnection): string => JSON.stringify({ node_id: edge.node_id, port: edge.port });

/** Render selections and own asset requests; all draft changes return to the editor. */
export function createPipelineInspector(root: HTMLElement, i18n: I18n, actions: PipelineInspectorActions) {
  const create = <K extends keyof HTMLElementTagNameMap>(tag: K): HTMLElementTagNameMap[K] => root.ownerDocument.createElement(tag);
  let generation = 0;
  let disposed = false;
  let identity = "";
  let disposers: Array<() => void> = [];
  const button = (key: string, action: () => void): HTMLButtonElement => {
    const control = textElement("button", "button", i18n.t(key));
    control.type = "button"; control.addEventListener("click", action); return control;
  };
  const field = (key: string, control: HTMLElement): HTMLLabelElement => {
    const wrapper = textElement("label", "pipeline-field"); wrapper.append(textElement("span", "", i18n.t(key)), control); return wrapper;
  };
  function pause(): number {
    generation++;
    for (const dispose of disposers) dispose();
    disposers = [];
    return generation;
  }
  function setLoading(loading: boolean): void {
    for (const control of root.querySelectorAll<HTMLInputElement | HTMLButtonElement | HTMLTextAreaElement | HTMLSelectElement>("input,button,textarea,select")) {
      if (loading) { if (control.dataset.loadingDisabled === undefined) control.dataset.loadingDisabled = String(control.disabled); control.disabled = true; }
      else if (control.dataset.loadingDisabled !== undefined) { control.disabled = control.dataset.loadingDisabled === "true"; delete control.dataset.loadingDisabled; }
    }
  }
  function render(state: PipelineInspectorState): void {
    const nodes = pipelineNodes(state.configuration);
    const node = nodes.find((item) => item.id === state.selected);
    const nextIdentity = node ? JSON.stringify([node.id, node.kind]) : "";
    const disclosureKey = (item: HTMLDetailsElement): string => item.dataset.schemaPath ?? item.className;
    const disclosures = nextIdentity && nextIdentity === identity
      ? new Map([...root.querySelectorAll<HTMLDetailsElement>("details")].map((item) => [disclosureKey(item), item.open])) : new Map<string, boolean>();
    const scrollTop = nextIdentity === identity ? root.scrollTop : 0;
    identity = nextIdentity;
    const requestGeneration = pause();
    root.replaceChildren();
    if (!node) {
      if (state.edge) {
        const edge = nodes.find((entry) => entry.id === state.edge!.target)?.connections[state.edge.input];
        const heading = textElement("header", "pipeline-inspector-heading"); heading.append(textElement("h2", "", i18n.t("pipelineConnectionProperties"))); root.append(heading);
        if (edge) root.append(textElement("p", "pipeline-selected-edge", `${edge.node_id ?? i18n.t("pipelineFrameSource")}.${edge.port} → ${state.edge.target}.${state.edge.input}`));
        root.append(button("pipelineRemoveConnection", actions.removeEdge));
      } else {
        const empty = textElement("div", "pipeline-inspector-empty");
        empty.append(textElement("span", "pipeline-empty-glyph", "◇"), textElement("h2", "", i18n.t("pipelineSelectNodeTitle")), textElement("p", "pipeline-muted", i18n.t("pipelineSelectHint"))); root.append(empty);
      }
      return;
    }
    const isCurrent = (): boolean => !disposed && state.visible && requestGeneration === generation
      && actions.currentNode()?.id === node.id && actions.currentNode()?.kind === node.kind;
    const descriptor = state.catalog.find((item) => item.kind === node.kind);
    const heading = textElement("header", "pipeline-inspector-heading");
    heading.append(textElement("span", "pipeline-inspector-eyebrow", i18n.t("pipelineNodeProperties")), textElement("h2", "", nodeTitle(descriptor, i18n, node.kind)), textElement("p", "pipeline-muted", `${node.id} · ${i18n.t(descriptor?.scope === "group" ? "pipelineGroupScope" : "pipelineSourceScope")}`)); root.append(heading);
    const info = create("details"); info.className = "pipeline-node-info"; info.open = !descriptor;
    info.append(textElement("summary", "", i18n.t("pipelineNodeProperties")));
    const identifier = create("input"); identifier.value = node.id; identifier.required = true;
    identifier.addEventListener("change", () => {
      try { actions.rename(node.id, identifier.value.trim()); }
      catch (error) { actions.error(error); identifier.value = node.id; }
    }); info.append(field("pipelineNodeId", identifier));
    const kind = create("select");
    for (const item of state.catalog) { const option = textElement("option", "", nodeTitle(item, i18n)); option.value = item.kind; kind.append(option); }
    if (!state.catalog.some((entry) => entry.kind === node.kind)) { const missing = textElement("option", "", node.kind); missing.value = node.kind; kind.append(missing); }
    kind.value = node.kind;
    kind.addEventListener("change", () => actions.changeKind(node.id, kind.value));
    info.append(field("pipelineNodeKind", kind));
    const connections = create("details"); connections.className = "pipeline-connection-settings";
    connections.open = !!descriptor?.input_ports.some((input) => input.required && !node.connections[input.name]) || !descriptor;
    connections.append(textElement("summary", "", i18n.t("pipelineConnections"))); if (connections.open) root.append(connections);
    const endpoints = state.roots.map((port) => ({ edge: { node_id: null as string | null, port: port.name }, label: `${i18n.t("pipelineFrameSource")}.${port.name} · ${port.type}` }));
    for (const entry of nodes) for (const port of state.catalog.find((item) => item.kind === entry.kind)?.output_ports ?? []) endpoints.push({ edge: { node_id: entry.id, port: port.name }, label: `${entry.id}.${port.name} · ${port.type}` });
    for (const input of descriptor?.input_ports ?? []) {
      const select = create("select"); select.setAttribute("aria-label", `${node.id}.${input.name}`);
      const blank = textElement("option", "", i18n.t("pipelineDisconnected")); blank.value = ""; select.append(blank);
      const edge = node.connections[input.name];
      for (const option of endpoints) {
        if (connectionIssue(state.configuration, state.catalog, state.roots, option.edge, node.id, input.name)) continue;
        const control = textElement("option", "", option.label); control.value = endpointValue(option.edge); select.append(control);
      }
      if (edge && ![...select.options].some((option) => option.value === endpointValue(edge))) { const missing = textElement("option", "", `${edge.node_id ?? i18n.t("pipelineFrameSource")}.${edge.port} · ${i18n.t("pipelineUnavailablePort")}`); missing.value = endpointValue(edge); select.append(missing); }
      select.value = edge ? endpointValue(edge) : "";
      select.addEventListener("change", () => actions.connect(node.id, input.name, select.value ? JSON.parse(select.value) as PortConnection : null));
      const label = textElement("label", "pipeline-field pipeline-port-setting"); label.append(textElement("span", "", `${input.name}${input.required ? " *" : ""} · ${input.type}`), select); connections.append(label);
    }
    for (const [input, edge] of Object.entries(node.connections)) if (!descriptor?.input_ports.some((port) => port.name === input)) {
      const row = textElement("div", "pipeline-connection-row"); row.append(textElement("span", "", `${input} ← ${edge.node_id ?? i18n.t("pipelineFrameSource")}.${edge.port}`), button("pipelineDisconnect", () => actions.connect(node.id, input, null))); connections.append(row);
    }
    if (descriptor) root.append(schemaFields(descriptor.config_schema, node.config, i18n,
      (config, refresh) => { if (isCurrent()) actions.configure(node.id, config, refresh); },
      () => isCurrent() ? actions.currentNode()?.config ?? {} : {},
      { nodeKind: node.kind, isCurrent, registerDisposer: (dispose) => disposers.push(dispose) }));
    root.append(info); if (!connections.open) root.append(connections);
    const controls = textElement("div", "pipeline-node-actions");
    const duplicate = button("pipelineDuplicateNode", actions.duplicate); duplicate.title = i18n.t("pipelineDuplicateNodeTitle");
    const remove = button("pipelineRemoveNode", () => actions.remove(node.id)); remove.dataset.tone = "danger";
    controls.append(duplicate, remove); root.append(controls);
    for (const item of root.querySelectorAll<HTMLDetailsElement>("details")) if (disclosures.has(disclosureKey(item))) item.open = disclosures.get(disclosureKey(item))!;
    root.scrollTop = scrollTop;
  }
  return { render, pause, setLoading, get generation() { return generation; }, dispose() { disposed = true; pause(); } };
}
