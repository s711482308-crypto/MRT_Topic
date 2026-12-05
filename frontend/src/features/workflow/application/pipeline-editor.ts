import { api, ApiError } from "../../../shared/http/api";
import { elementsById, textElement } from "../../../shared/dom";
import type { I18n } from "../../../shared/localization/i18n";
import type { JsonObject, JsonValue, NodeDescriptor, PipelineClipboard, PipelineDocument, PipelineEdgeSelection, PipelineHistoryEntry, PipelinePosition, PortConnection, WorkflowNode } from "../domain/types";
import {
  analysisOutputs, cloneWorkflowNode, connectNodes, disconnectNode, isObject, normalizeAnalysisOutput,
  pipelineIssues, pipelineNodes, putNode, readWorkflowConfiguration, removeNode, renameNode,
  replaceNodeKind, setAnalysisOutput, terminalAnalysis, workflowSpec, workflowStructureIssue,
} from "../domain/pipeline-graph";
import { isTextEntry, pipelineShortcut } from "../domain/shortcuts";
import { PipelineCanvas } from "../presentation/pipeline-canvas";
import { NodePalette } from "../presentation/node-palette";
import { createPipelineInspector } from "../presentation/pipeline-inspector";



export function createPipelineEditor(root: HTMLElement, i18n: I18n, onApplied: () => void) {
  const element = elementsById(root);
  let saved: PipelineDocument | null = null;
  let draft: JsonValue | undefined;
  let invalidDraftPath: string | null = null;
  let repairSource: string | null = null;
  let selected: string | null = null;
  let selectedEdge: PipelineEdgeSelection | null = null;
  let clipboard: PipelineClipboard | null = null;
  let loading = false, active = false, visible = false, disposed = false;
  let observedRevision: string | null | undefined;
  let attemptedRevision: string | null | undefined;
  let errorCode = "", errorReason = "", statusKey = "";
  let controller: AbortController | null = null;
  let history: PipelineHistoryEntry[] = [], historyIndex = -1;
  const editor = root, inspector = element("pipeline-inspector"), serviceJson = element<HTMLTextAreaElement>("pipeline-service-json");
  const outputSelect = element<HTMLSelectElement>("pipeline-analysis-output");
  const repairJson = element<HTMLTextAreaElement>("pipeline-repair-json");
  const repairUpdate = element<HTMLButtonElement>("pipeline-repair-update");
  const palette = new NodePalette(element("pipeline-node-palette"), i18n, (kind) => addNode(kind));
  const roots = (): PipelineDocument["root_ports"] => saved?.root_ports ?? [{ name: "frame", type: "FrameInput" }];
  const descriptors = (): NodeDescriptor[] => saved?.catalog ?? [];
  const canvas = new PipelineCanvas(element("pipeline-graph"), i18n, {
    select(id) { selected = id; selectedEdge = null; renderGraph(); renderInspector(); },
    selectEdge(edge) { selected = null; selectedEdge = edge?.target === null ? null : edge; renderGraph(); renderInspector(); },
    disconnect(edge) { if (edge.target !== null) mutate(() => disconnectNode(graphConfiguration(), edge.target!, edge.input)); },
    layoutChanged(before) { if (draft === undefined || invalidDraftPath || loading || disposed) return; const previous = snapshot(); previous.layout = before; recordHistory(previous); renderStatus(); },
    connect(edge, target, input) { mutate(() => connectNodes(graphConfiguration(), descriptors(), roots(), edge, target, input)); },
    add(kind, position) { addNode(kind, position); },
  });
  const inspectorView = createPipelineInspector(inspector, i18n, {
    currentNode,
    rename(id, renamed) { if (!loading && !disposed && !invalidDraftPath) commit(renameNode(graphConfiguration(), id, renamed), true, renamed); },
    changeKind(id, kind) { const descriptor = descriptors().find((entry) => entry.kind === kind); if (descriptor) mutate(() => replaceNodeKind(graphConfiguration(), id, descriptor, descriptors(), roots())); },
    connect(id, input, source) { mutate(() => source ? connectNodes(graphConfiguration(), descriptors(), roots(), source, id, input) : disconnectNode(graphConfiguration(), id, input)); },
    configure(id, config, refresh) { if (currentNode()?.id === id) mutate(() => putNode(graphConfiguration(), { ...currentNode()!, config }), refresh); },
    duplicate() { cloneSelection(true); },
    remove(id) { mutate(() => removeNode(graphConfiguration(), id)); },
    removeEdge() { canvas.disconnectSelection(); canvas.focusViewport(); },
    error: showError,
  });
  function graphConfiguration(): JsonObject { return !invalidDraftPath && isObject(draft) ? draft : {}; }
  function repairDirty(): boolean { return repairSource !== null && repairJson.value !== repairSource; }
  function dirty(): boolean {
    return draft !== undefined && (repairDirty() || JSON.stringify(draft) !== JSON.stringify(saved?.configuration));
  }
  function changedExternally(): boolean { return !!saved && observedRevision !== undefined && observedRevision !== saved.revision; }
  function refreshChangedDocument(): void {
    if (disposed || !visible || loading || !saved || dirty() || !observedRevision
        || observedRevision === saved.revision || attemptedRevision === observedRevision) return;
    attemptedRevision = observedRevision;
    void load();
  }
  function clearError(): void { errorCode = ""; errorReason = ""; statusKey = ""; }
  function showError(error: unknown): void {
    errorCode = error instanceof ApiError ? error.code === "validation" ? "pipelineRequestValidation" : `error_${error.code}`
      : error instanceof Error ? error.message : "error_request";
    errorReason = error instanceof ApiError ? error.detail ?? "" : ""; renderStatus();
  }
  function renderStatus(): void {
    const available = draft !== undefined && !loading;
    const ready = available && !invalidDraftPath;
    const config = graphConfiguration();
    const canInferOutput = ready && !workflowSpec(config).outputs?.analysis && terminalAnalysis(config, descriptors(), roots()).length === 1;
    element<HTMLButtonElement>("pipeline-apply").disabled = !ready || active || (!dirty() && !canInferOutput);
    outputSelect.disabled = !ready;
    palette.update(descriptors(), ready);
    element<HTMLButtonElement>("pipeline-arrange").disabled = !ready;
    element<HTMLButtonElement>("pipeline-restore").disabled = !available || !dirty();
    element<HTMLButtonElement>("pipeline-reload").disabled = loading;
    element<HTMLButtonElement>("pipeline-reload-nodes").disabled = loading;
    element<HTMLButtonElement>("pipeline-undo").disabled = !available || historyIndex <= 0;
    element<HTMLButtonElement>("pipeline-redo").disabled = !available || historyIndex >= history.length - 1;
    serviceJson.disabled = !available || !isObject(draft);
    repairJson.disabled = !available;
    repairUpdate.disabled = !available || (!repairDirty() && (!isObject(draft) || draft.workflow !== undefined));
    canvas.setDisabled(!ready);
    inspectorView.setLoading(loading);
    element("pipeline-draft-state").textContent = i18n.t(dirty() ? "pipelineUnsaved" : "pipelineSaved");
    element("pipeline-draft-state").dataset.state = dirty() ? "starting" : "idle";
    element("pipeline-status").hidden = !loading && !active && !statusKey && !changedExternally();
    element<HTMLButtonElement>("pipeline-undo").title = i18n.t("pipelineUndoTitle");
    element<HTMLButtonElement>("pipeline-redo").title = i18n.t("pipelineRedoTitle");
    element("pipeline-status").textContent = i18n.t(loading ? "pipelineLoading" : changedExternally() ? "pipelineChangedExternally" : active ? "pipelineActiveLock" : statusKey || "pipelineApplyNextRun");
    const error = element("pipeline-error"); error.hidden = !errorCode;
    error.textContent = errorCode ? `${i18n.has(errorCode) ? i18n.t(errorCode) : i18n.t("error_request")}${errorReason ? ` · ${errorReason}` : ""}` : "";
    const validation = element("pipeline-validation"); validation.replaceChildren();
    if (invalidDraftPath) {
      validation.append(textElement("li", "", i18n.t("pipelineInvalidWorkflowShape", { path: invalidDraftPath })));
    } else if (isObject(draft)) {
      for (const issue of pipelineIssues(draft, descriptors(), roots()).slice(0, 20)) validation.append(textElement("li", "", i18n.t(issue.key, { node: issue.node, role: issue.node, input: issue.input ?? "", path: issue.path ? `${issue.node}.${issue.path}` : issue.node, limit: issue.limit ?? "" })));
    }
  }
  function renderGraph(): void {
    const config = graphConfiguration();
    const current = workflowSpec(config).outputs?.analysis;
    const outputs = analysisOutputs(config, descriptors(), roots());
    const inferred = !current && !invalidDraftPath ? terminalAnalysis(config, descriptors(), roots()) : [];
    const automatic = textElement("option", "", inferred.length === 1
      ? i18n.t("pipelineOutputInferred", { port: `${inferred[0].node_id}.${inferred[0].port}` })
      : i18n.t("pipelineOutputAutomatic"));
    automatic.value = "";
    outputSelect.replaceChildren(automatic);
    if (current && !outputs.some((edge) => edge.node_id === current.node_id && edge.port === current.port)) outputs.push(current);
    for (const edge of outputs) {
      const option = textElement("option", "", `${edge.node_id}.${edge.port}`);
      option.value = JSON.stringify([edge.node_id, edge.port]);
      outputSelect.append(option);
    }
    outputSelect.value = current ? JSON.stringify([current.node_id, current.port]) : "";
    canvas.update(config, descriptors(), roots(), selected, selectedEdge);
  }
  outputSelect.addEventListener("change", () => {
    let output: PortConnection | null = null;
    if (outputSelect.value) {
      const [node_id, port] = JSON.parse(outputSelect.value) as [string, string];
      output = { node_id, port };
    }
    mutate(() => setAnalysisOutput(graphConfiguration(), output));
  });
  function renderSettings(): void {
    serviceJson.value = JSON.stringify(Object.fromEntries(Object.entries(isObject(draft) ? draft : {}).filter(([key]) => key !== "workflow")), null, 2);
    serviceJson.setCustomValidity("");
  }
  function renderRepair(reset = false): void {
    const needsRepair = invalidDraftPath !== null;
    element("pipeline-repair").hidden = !needsRepair;
    element("pipeline-layout").hidden = needsRepair;
    element("pipeline-output-field").hidden = needsRepair;
    if (!needsRepair) { repairSource = null; repairJson.value = ""; return; }
    const workflow = isObject(draft) ? draft.workflow : draft;
    const source = JSON.stringify(workflow === undefined ? { nodes: [], outputs: {} } : workflow, null, 2);
    if (reset || repairSource !== source) repairJson.value = source;
    repairSource = source;
    element("pipeline-repair-title").textContent = i18n.t(isObject(draft) ? "pipelineRepairWorkflow" : "pipelineRepairConfiguration");
  }
  function setDraft(next: JsonValue, resetRepair = false): void {
    draft = next;
    invalidDraftPath = workflowStructureIssue(next);
    renderRepair(resetRepair);
  }
  repairJson.addEventListener("input", renderStatus);
  repairUpdate.addEventListener("click", () => {
    if (loading || disposed || !invalidDraftPath) return;
    let value: JsonValue;
    try { value = JSON.parse(repairJson.value) as JsonValue; }
    catch { showError(new Error("pipelineInvalidJson")); return; }
    const next = readWorkflowConfiguration(isObject(draft) ? { ...draft, workflow: value } : value);
    commit(next);
    renderSettings();
    renderRepair(true);
    renderStatus();
    if (!invalidDraftPath) focusSelection();
  });
  function snapshot(): PipelineHistoryEntry {
    return { configuration: structuredClone(draft === undefined ? {} : draft), layout: canvas.layout(), selected, edge: selectedEdge ? { ...selectedEdge } : null };
  }
  function recordHistory(previous: PipelineHistoryEntry): void {
    const next = snapshot();
    if (JSON.stringify(previous.configuration) === JSON.stringify(next.configuration) && JSON.stringify(previous.layout) === JSON.stringify(next.layout)) return;
    if (historyIndex >= 0) history[historyIndex] = previous;
    history = [...history.slice(0, historyIndex + 1), next].slice(-50); historyIndex = history.length - 1;
  }
  function normalizeSelection(): void {
    const nodes = pipelineNodes(graphConfiguration());
    if (!nodes.some((node) => node.id === selected)) selected = null;
    if (selectedEdge && (selectedEdge.target === null || !nodes.find((node) => node.id === selectedEdge!.target)?.connections[selectedEdge.input])) selectedEdge = null;
  }
  function commit(next: JsonValue, refreshInspector = true, nextSelection?: string | null, position?: PipelinePosition): void {
    if (loading || disposed) return;
    const previous = snapshot(); clearError();
    setDraft(next);
    if (nextSelection && previous.selected && !pipelineNodes(graphConfiguration()).some((node) => node.id === previous.selected)) canvas.renamePosition(previous.selected, nextSelection);
    canvas.cancelConnection(false);
    if (nextSelection !== undefined) { selected = nextSelection; selectedEdge = null; }
    if (nextSelection && position) canvas.placeNode(nextSelection, position);
    normalizeSelection(); renderGraph(); recordHistory(previous); if (refreshInspector) renderInspector(); renderStatus();
  }
  function mutate(operation: () => JsonObject, refreshInspector = true): void { if (draft === undefined || loading || disposed) return; try { commit(operation(), refreshInspector); } catch (error) { showError(error); } }
  function currentNode(): WorkflowNode | undefined { return pipelineNodes(graphConfiguration()).find((node) => node.id === selected); }
  function renderInspector(): void {
    inspectorView.render({ configuration: graphConfiguration(), catalog: descriptors(), roots: roots(), selected, edge: selectedEdge, visible: visible && !invalidDraftPath });
    renderStatus();
  }
  function renderDocument(): void { palette.localeChanged(); renderSettings(); renderRepair(); renderGraph(); renderInspector(); }
  function finishRequest(request: AbortController, inspectorGeneration: number): void {
    if (controller !== request) return;
    controller = null; loading = false;
    if (disposed) return;
    if (visible && inspectorGeneration === inspectorView.generation) renderInspector();
    else renderStatus();
    refreshChangedDocument();
  }
  async function load(reloadNodes = false): Promise<void> {
    if (loading || disposed) return;
    const preserveDraft = reloadNodes && dirty(); const generation = inspectorView.pause();
    const revisionAtRequest = observedRevision;
    attemptedRevision = observedRevision;
    loading = true; clearError(); renderStatus();
    const request = new AbortController(); controller = request;
    try {
      const next = await api<PipelineDocument>(reloadNodes ? "/api/pipeline/reload" : "/api/pipeline", reloadNodes
        ? { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", signal: request.signal } : { signal: request.signal });
      if (disposed || request.signal.aborted) return;
      i18n.setNodeCatalog(next.catalog);
      if (preserveDraft && saved) saved = { ...saved, catalog: next.catalog, root_ports: next.root_ports };
      else {
        saved = { ...next, configuration: readWorkflowConfiguration(next.configuration) };
        setDraft(structuredClone(saved.configuration), true);
        history = []; historyIndex = -1; selectedEdge = null;
        if (observedRevision === revisionAtRequest || observedRevision === next.revision) observedRevision = next.revision;
      }
      normalizeSelection(); renderDocument();
      if (!preserveDraft || historyIndex < 0) { history = [snapshot()]; historyIndex = 0; }
    } catch (error) { if (!request.signal.aborted) showError(error); }
    finally { finishRequest(request, generation); }
  }
  function addNode(kind: string, position = canvas.insertionPosition()): void {
    const descriptor = descriptors().find((entry) => entry.kind === kind); if (draft === undefined || invalidDraftPath || !descriptor || loading || disposed) return;
    const config = graphConfiguration(), nodes = pipelineNodes(config); let id = descriptor.kind;
    for (let suffix = 1; nodes.some((node) => node.id === id); suffix++) id = `${descriptor.kind}_${suffix}`;
    commit(putNode(config, { id, kind: descriptor.kind, config: structuredClone(descriptor.default_config), connections: {} }), true, id, position); canvas.focusNode(id);
  }
  const restoreHistory = (index: number): void => {
    if (loading || disposed || index < 0 || index >= history.length) return;
    historyIndex = index; const entry = history[index]; setDraft(structuredClone(entry.configuration), true);
    selected = entry.selected; selectedEdge = entry.edge ? { ...entry.edge } : null;
    canvas.cancelConnection(false); canvas.restoreLayout(entry.layout); normalizeSelection(); clearError(); renderDocument(); focusSelection();
  };
  element<HTMLButtonElement>("pipeline-undo").addEventListener("click", () => restoreHistory(historyIndex - 1));
  element<HTMLButtonElement>("pipeline-redo").addEventListener("click", () => restoreHistory(historyIndex + 1));
  element<HTMLButtonElement>("pipeline-restore").addEventListener("click", () => {
    if (!saved || loading || disposed) return;
    commit(structuredClone(saved.configuration));
    renderSettings(); renderRepair(true); renderStatus();
  });
  element<HTMLButtonElement>("pipeline-reload").addEventListener("click", () => void load());
  element<HTMLButtonElement>("pipeline-reload-nodes").addEventListener("click", () => void load(true));
  element<HTMLButtonElement>("pipeline-arrange").addEventListener("click", () => { if (!loading && !disposed && !invalidDraftPath) canvas.arrange(); });
  element<HTMLButtonElement>("pipeline-apply").addEventListener("click", async () => {
    if (!isObject(draft) || invalidDraftPath || !saved || active || loading || disposed) return;
    for (const input of editor.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input,textarea,select")) if (!input.checkValidity()) {
      let parent = input.parentElement;
      while (parent && parent !== editor) { if (parent instanceof HTMLDetailsElement) parent.open = true; parent = parent.parentElement; }
      input.reportValidity(); return;
    }
    if (pipelineIssues(draft, descriptors(), roots()).length) { errorCode = "pipelineFixValidation"; renderStatus(); return; }
    const configuration = normalizeAnalysisOutput(draft, descriptors(), roots());
    const generation = inspectorView.pause();
    loading = true; clearError(); renderStatus(); const request = new AbortController(); controller = request;
    try {
      const next = await api<PipelineDocument>("/api/pipeline", { method: "PUT", headers: { "Content-Type": "application/json" }, signal: request.signal, body: JSON.stringify({ configuration, revision: saved.revision }) });
      if (disposed || request.signal.aborted) return;
      i18n.setNodeCatalog(next.catalog);
      observedRevision = next.revision;
      attemptedRevision = next.revision;
      saved = { ...next, configuration: readWorkflowConfiguration(next.configuration) };
      setDraft(structuredClone(saved.configuration), true);
      normalizeSelection(); history = [snapshot()]; historyIndex = 0;
      statusKey = "pipelineApplied"; renderDocument(); onApplied();
    } catch (error) { if (!request.signal.aborted) showError(error); }
    finally { finishRequest(request, generation); }
  });
  const commitSettings = (report: boolean): void => {
    if (!isObject(draft)) return;
    try {
      const settings = JSON.parse(serviceJson.value) as unknown; if (!isObject(settings)) throw new Error("pipelineInvalidJson");
      if ("workflow" in settings) throw new Error("pipelineSettingsOnly");
      const workflow = draft.workflow;
      serviceJson.setCustomValidity(""); mutate(() => workflow === undefined ? settings : { ...settings, workflow }, false);
    } catch (error) { serviceJson.setCustomValidity(i18n.t("pipelineInvalidJson")); if (report) { showError(error); serviceJson.reportValidity(); } }
  };
  serviceJson.addEventListener("input", () => commitSettings(false)); serviceJson.addEventListener("change", () => commitSettings(true));
  function focusSelection(): void {
    if (invalidDraftPath) repairJson.focus();
    else if (selected) canvas.focusNode(selected);
    else if (selectedEdge) canvas.focusEdge(selectedEdge);
    else canvas.focusViewport();
  }
  function copySelection(): boolean {
    const node = currentNode(); if (!node) return false;
    clipboard = { node: structuredClone(node), position: canvas.positionOf(node.id) }; return true;
  }
  function removeSelection(): void {
    if (draft === undefined || invalidDraftPath || loading || disposed) return;
    if (selectedEdge) canvas.disconnectSelection();
    else if (currentNode()) mutate(() => removeNode(graphConfiguration(), selected!));
    focusSelection();
  }
  function cloneSelection(duplicate: boolean): void {
    if (draft === undefined || invalidDraftPath || loading || disposed) return;
    const node = duplicate ? currentNode() : clipboard?.node; if (!node) return;
    const point = duplicate ? canvas.positionOf(node.id) : clipboard?.position;
    const config = graphConfiguration(), cloned = cloneWorkflowNode(config, node, duplicate);
    commit(putNode(config, cloned), true, cloned.id, point ? { x: point.x + 40, y: point.y + 40 } : undefined);
    if (!duplicate && clipboard && point) clipboard.position = { x: point.x + 40, y: point.y + 40 };
    canvas.focusNode(cloned.id);
  }
  function keydown(event: KeyboardEvent): void {
    if (!visible || disposed || editor.hidden || !(event.target instanceof Node) || !editor.contains(event.target)
        || !editor.contains(root.ownerDocument.activeElement) || event.defaultPrevented || event.isComposing) return;
    const modal = root.ownerDocument.querySelector<HTMLElement>("dialog[open], [role='dialog'][aria-modal='true']:not([hidden])");
    if (modal || (event.target instanceof Element && event.target.closest("dialog,[role='dialog']"))) {
      if (event.key === "Escape" && modal instanceof HTMLDialogElement) { event.preventDefault(); event.stopPropagation(); modal.close(); }
      return;
    }
    const help = editor.querySelector<HTMLDetailsElement>(".pipeline-shortcuts");
    const more = element<HTMLDetailsElement>("pipeline-more");
    if (event.key === "Escape" && help?.open) { event.preventDefault(); event.stopPropagation(); help.open = false; return; }
    if (event.key === "Escape" && more.open) { event.preventDefault(); event.stopPropagation(); more.open = false; more.querySelector<HTMLElement>("summary")?.focus(); return; }
    if (!canvas.hasFocus()) return;
    const shortcut = pipelineShortcut(event, isTextEntry(event.target)); if (!shortcut || loading) return;
    if (["copy", "cut", "duplicate", "move"].includes(shortcut.kind) && !currentNode()) return;
    if (shortcut.kind === "paste" && !clipboard) return;
    if (shortcut.kind === "delete" && !currentNode() && !selectedEdge) return;
    event.preventDefault(); event.stopPropagation();
    switch (shortcut.kind) {
      case "undo": restoreHistory(historyIndex - 1); break;
      case "redo": restoreHistory(historyIndex + 1); break;
      case "copy": copySelection(); break;
      case "cut": if (copySelection()) removeSelection(); break;
      case "paste": cloneSelection(false); break;
      case "duplicate": cloneSelection(true); break;
      case "delete": removeSelection(); break;
      case "cancel": selected = null; selectedEdge = null; canvas.cancelConnection(false); renderGraph(); renderInspector(); canvas.focusViewport(); break;
      case "apply": element<HTMLButtonElement>("pipeline-apply").click(); break;
      case "move": { const previous = snapshot(); if (canvas.moveNode(selected!, shortcut.dx, shortcut.dy)) { recordHistory(previous); renderStatus(); } break; }
      case "zoom-in": canvas.zoomBy(1); break;
      case "zoom-out": canvas.zoomBy(-1); break;
      case "fit": canvas.fit(); break;
    }
  }
  const more = element<HTMLDetailsElement>("pipeline-more");
  const closeMore = (event: Event): void => { if (more.open && event.target instanceof Node && !more.contains(event.target)) more.open = false; };
  root.ownerDocument.addEventListener("pointerdown", closeMore);
  for (const control of more.querySelectorAll<HTMLButtonElement>(".pipeline-menu-actions button")) control.addEventListener("click", () => { more.open = false; });
  root.addEventListener("keydown", keydown);
  return {
    open(): void { if (!saved && !loading) void load(); else { refreshChangedDocument(); renderInspector(); renderStatus(); canvas.refresh(); } },
    observeRevision(revision: string | null): void {
      if (disposed || observedRevision === revision) return;
      observedRevision = revision;
      refreshChangedDocument();
      renderStatus();
    },
    update(nextActive: boolean, nextVisible: boolean): void { const changed = active !== nextActive || visible !== nextVisible; if (visible && !nextVisible) inspectorView.pause(); active = nextActive; visible = nextVisible; if (changed) renderStatus(); },
    localeChanged(): void { renderDocument(); },
    suspend(): void { inspectorView.pause(); controller?.abort(); controller = null; loading = false; },
    dispose(): void { disposed = true; inspectorView.dispose(); controller?.abort(); controller = null; root.removeEventListener("keydown", keydown); root.ownerDocument.removeEventListener("pointerdown", closeMore); canvas.dispose(); },
  };
}
