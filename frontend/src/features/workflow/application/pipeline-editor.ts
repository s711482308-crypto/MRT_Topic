import { api, ApiError } from "../../../shared/http/api";
import { textElement } from "../../../shared/dom";
import type { I18n } from "../../../shared/localization/i18n";
import type { JsonObject, NodeDescriptor, PipelineClipboard, PipelineDocument, PipelineEdgeSelection, PipelineHistoryEntry, PipelinePosition, WorkflowNode } from "../domain/types";
import { cloneWorkflowNode, connectNodes, disconnectNode, isObject, normalizeAnalysisOutput, pipelineIssues, pipelineNodes, putNode, removeNode, renameNode, replaceNodeKind } from "../domain/pipeline-graph";
import { isTextEntry, pipelineShortcut } from "../domain/shortcuts";
import { PipelineCanvas } from "../presentation/pipeline-canvas";
import { NodePalette } from "../presentation/node-palette";
import { createPipelineInspector } from "../presentation/pipeline-inspector";



export function createPipelineEditor(root: HTMLElement, i18n: I18n, onApplied: () => void) {
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  let saved: PipelineDocument | null = null;
  let draft: JsonObject | null = null;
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
  const palette = new NodePalette(element("pipeline-node-palette"), i18n, (kind) => addNode(kind));
  const roots = (): PipelineDocument["root_ports"] => saved?.root_ports ?? [{ name: "frame", type: "FrameInput" }];
  const descriptors = (): NodeDescriptor[] => saved?.catalog ?? [];
  const canvas = new PipelineCanvas(element("pipeline-graph"), i18n, {
    select(id) { selected = id; selectedEdge = null; renderGraph(); renderInspector(); },
    selectEdge(edge) { selected = null; selectedEdge = edge?.target === null ? null : edge; renderGraph(); renderInspector(); },
    disconnect(edge) { if (edge.target !== null) mutate(() => disconnectNode(draft!, edge.target!, edge.input)); },
    layoutChanged(before) { if (!draft || loading || disposed) return; const previous = snapshot(); previous.layout = before; recordHistory(previous); renderStatus(); },
    connect(edge, target, input) { mutate(() => connectNodes(draft!, descriptors(), roots(), edge, target, input)); },
    add(kind, position) { addNode(kind, position); },
  });
  const inspectorView = createPipelineInspector(inspector, i18n, {
    currentNode,
    rename(id, renamed) { if (!loading && !disposed) commit(renameNode(draft!, id, renamed), true, renamed); },
    changeKind(id, kind) { const descriptor = descriptors().find((entry) => entry.kind === kind); if (descriptor) mutate(() => replaceNodeKind(draft!, id, descriptor, descriptors(), roots())); },
    connect(id, input, source) { mutate(() => source ? connectNodes(draft!, descriptors(), roots(), source, id, input) : disconnectNode(draft!, id, input)); },
    configure(id, config, refresh) { if (currentNode()?.id === id) mutate(() => putNode(draft!, { ...currentNode()!, config }), refresh); },
    duplicate() { cloneSelection(true); },
    remove(id) { mutate(() => removeNode(draft!, id)); },
    removeEdge() { canvas.disconnectSelection(); canvas.focusViewport(); },
    error: showError,
  });
  function dirty(): boolean { return !!draft && JSON.stringify(draft) !== JSON.stringify(saved?.configuration); }
  function changedExternally(): boolean { return !!saved && observedRevision !== undefined && observedRevision !== saved.revision; }
  function refreshChangedDocument(): void {
    if (disposed || !visible || loading || !saved || dirty() || !observedRevision
        || observedRevision === saved.revision || attemptedRevision === observedRevision) return;
    attemptedRevision = observedRevision;
    void load();
  }
  function clearError(): void { errorCode = ""; errorReason = ""; statusKey = ""; }
  function showError(error: unknown): void {
    errorCode = error instanceof ApiError ? `error_${error.code}` : error instanceof Error ? error.message : "error_request";
    errorReason = error instanceof ApiError ? error.detail ?? "" : ""; renderStatus();
  }
  function renderStatus(): void {
    const ready = !!draft && !loading;
    element<HTMLButtonElement>("pipeline-apply").disabled = !ready || active || !dirty();
    palette.update(descriptors(), ready);
    element<HTMLButtonElement>("pipeline-arrange").disabled = !ready;
    element<HTMLButtonElement>("pipeline-restore").disabled = !ready || !dirty();
    element<HTMLButtonElement>("pipeline-reload").disabled = loading;
    element<HTMLButtonElement>("pipeline-reload-nodes").disabled = loading;
    element<HTMLButtonElement>("pipeline-undo").disabled = !ready || historyIndex <= 0;
    element<HTMLButtonElement>("pipeline-redo").disabled = !ready || historyIndex >= history.length - 1;
    serviceJson.disabled = !ready;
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
    if (draft) for (const issue of pipelineIssues(draft, descriptors(), roots()).slice(0, 20)) validation.append(textElement("li", "", i18n.t(issue.key, { node: issue.node, role: issue.node, input: issue.input ?? "", path: issue.path ? `${issue.node}.${issue.path}` : issue.node, limit: issue.limit ?? "" })));
  }
  function renderGraph(): void { canvas.update(draft ?? {}, descriptors(), roots(), selected, selectedEdge); }
  function renderSettings(): void { serviceJson.value = JSON.stringify(Object.fromEntries(Object.entries(draft ?? {}).filter(([key]) => key !== "workflow")), null, 2); serviceJson.setCustomValidity(""); }
  function snapshot(): PipelineHistoryEntry {
    return { configuration: structuredClone(draft ?? {}), layout: canvas.layout(), selected, edge: selectedEdge ? { ...selectedEdge } : null };
  }
  function recordHistory(previous: PipelineHistoryEntry): void {
    const next = snapshot();
    if (JSON.stringify(previous.configuration) === JSON.stringify(next.configuration) && JSON.stringify(previous.layout) === JSON.stringify(next.layout)) return;
    if (historyIndex >= 0) history[historyIndex] = previous;
    history = [...history.slice(0, historyIndex + 1), next].slice(-50); historyIndex = history.length - 1;
  }
  function normalizeSelection(): void {
    if (!pipelineNodes(draft ?? {}).some((node) => node.id === selected)) selected = null;
    if (selectedEdge && (selectedEdge.target === null || !pipelineNodes(draft ?? {}).find((node) => node.id === selectedEdge!.target)?.connections[selectedEdge.input])) selectedEdge = null;
  }
  function commit(next: JsonObject, refreshInspector = true, nextSelection?: string | null, position?: PipelinePosition): void {
    if (loading || disposed) return;
    const previous = snapshot(); clearError();
    if (nextSelection && previous.selected && !pipelineNodes(next).some((node) => node.id === previous.selected)) canvas.renamePosition(previous.selected, nextSelection);
    draft = normalizeAnalysisOutput(next, descriptors(), roots()); canvas.cancelConnection(false);
    if (nextSelection !== undefined) { selected = nextSelection; selectedEdge = null; }
    if (nextSelection && position) canvas.placeNode(nextSelection, position);
    normalizeSelection(); renderGraph(); recordHistory(previous); if (refreshInspector) renderInspector(); renderStatus();
  }
  function mutate(operation: () => JsonObject, refreshInspector = true): void { if (!draft || loading || disposed) return; try { commit(operation(), refreshInspector); } catch (error) { showError(error); } }
  function currentNode(): WorkflowNode | undefined { return draft ? pipelineNodes(draft).find((node) => node.id === selected) : undefined; }
  function renderInspector(): void {
    inspectorView.render({ configuration: draft ?? {}, catalog: descriptors(), roots: roots(), selected, edge: selectedEdge, visible });
    renderStatus();
  }
  function renderDocument(): void { palette.localeChanged(); renderSettings(); renderGraph(); renderInspector(); renderStatus(); }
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
        saved = next; draft = structuredClone(next.configuration); history = []; historyIndex = -1; selectedEdge = null;
        if (observedRevision === revisionAtRequest || observedRevision === next.revision) observedRevision = next.revision;
      }
      if (draft) draft = normalizeAnalysisOutput(draft, descriptors(), roots());
      normalizeSelection(); renderDocument();
      if (!preserveDraft || historyIndex < 0) { history = [snapshot()]; historyIndex = 0; }
    } catch (error) { if (!request.signal.aborted) showError(error); }
    finally { finishRequest(request, generation); }
  }
  function addNode(kind: string, position = canvas.insertionPosition()): void {
    const descriptor = descriptors().find((entry) => entry.kind === kind); if (!draft || !descriptor || loading || disposed) return;
    const nodes = pipelineNodes(draft); let id = descriptor.kind;
    for (let suffix = 1; nodes.some((node) => node.id === id); suffix++) id = `${descriptor.kind}_${suffix}`;
    commit(putNode(draft!, { id, kind: descriptor.kind, config: structuredClone(descriptor.default_config), connections: {} }), true, id, position); canvas.focusNode(id);
  }
  const restoreHistory = (index: number): void => {
    if (loading || disposed || index < 0 || index >= history.length) return;
    historyIndex = index; const entry = history[index]; draft = normalizeAnalysisOutput(structuredClone(entry.configuration), descriptors(), roots());
    selected = entry.selected; selectedEdge = entry.edge ? { ...entry.edge } : null;
    canvas.cancelConnection(false); canvas.restoreLayout(entry.layout); normalizeSelection(); clearError(); renderDocument(); focusSelection();
  };
  element<HTMLButtonElement>("pipeline-undo").addEventListener("click", () => restoreHistory(historyIndex - 1));
  element<HTMLButtonElement>("pipeline-redo").addEventListener("click", () => restoreHistory(historyIndex + 1));
  element<HTMLButtonElement>("pipeline-restore").addEventListener("click", () => { if (saved) { commit(structuredClone(saved.configuration)); renderSettings(); } });
  element<HTMLButtonElement>("pipeline-reload").addEventListener("click", () => void load());
  element<HTMLButtonElement>("pipeline-reload-nodes").addEventListener("click", () => void load(true));
  element<HTMLButtonElement>("pipeline-arrange").addEventListener("click", () => { if (!loading && !disposed) canvas.arrange(); });
  element<HTMLButtonElement>("pipeline-apply").addEventListener("click", async () => {
    if (!draft || !saved || active || loading) return;
    draft = normalizeAnalysisOutput(draft, descriptors(), roots());
    for (const input of editor.querySelectorAll<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>("input,textarea,select")) if (!input.checkValidity()) {
      let parent = input.parentElement;
      while (parent && parent !== editor) { if (parent instanceof HTMLDetailsElement) parent.open = true; parent = parent.parentElement; }
      input.reportValidity(); return;
    }
    if (pipelineIssues(draft, descriptors(), roots()).length) { errorCode = "pipelineFixValidation"; renderStatus(); return; }
    const generation = inspectorView.pause();
    loading = true; clearError(); renderStatus(); const request = new AbortController(); controller = request;
    try {
      const next = await api<PipelineDocument>("/api/pipeline", { method: "PUT", headers: { "Content-Type": "application/json" }, signal: request.signal, body: JSON.stringify({ configuration: draft, revision: saved.revision }) });
      if (disposed || request.signal.aborted) return;
      i18n.setNodeCatalog(next.catalog);
      observedRevision = next.revision;
      attemptedRevision = next.revision;
      saved = next; draft = normalizeAnalysisOutput(structuredClone(next.configuration), descriptors(), roots()); normalizeSelection(); history = [snapshot()]; historyIndex = 0; statusKey = "pipelineApplied"; renderDocument(); onApplied();
    } catch (error) { if (!request.signal.aborted) showError(error); }
    finally { finishRequest(request, generation); }
  });
  const commitSettings = (report: boolean): void => {
    try {
      const settings = JSON.parse(serviceJson.value) as unknown; if (!isObject(settings)) throw new Error("pipelineInvalidJson");
      if ("workflow" in settings) throw new Error("pipelineSettingsOnly");
      serviceJson.setCustomValidity(""); mutate(() => ({ ...settings, workflow: draft!.workflow }), false);
    } catch (error) { serviceJson.setCustomValidity(i18n.t("pipelineInvalidJson")); if (report) { showError(error); serviceJson.reportValidity(); } }
  };
  serviceJson.addEventListener("input", () => commitSettings(false)); serviceJson.addEventListener("change", () => commitSettings(true));
  function focusSelection(): void { if (selected) canvas.focusNode(selected); else if (selectedEdge) canvas.focusEdge(selectedEdge); else canvas.focusViewport(); }
  function copySelection(): boolean {
    const node = currentNode(); if (!node) return false;
    clipboard = { node: structuredClone(node), position: canvas.positionOf(node.id) }; return true;
  }
  function removeSelection(): void {
    if (!draft || loading || disposed) return;
    if (selectedEdge) canvas.disconnectSelection();
    else if (currentNode()) mutate(() => removeNode(draft!, selected!));
    focusSelection();
  }
  function cloneSelection(duplicate: boolean): void {
    if (!draft || loading || disposed) return;
    const node = duplicate ? currentNode() : clipboard?.node; if (!node) return;
    const point = duplicate ? canvas.positionOf(node.id) : clipboard?.position;
    const cloned = cloneWorkflowNode(draft, node, duplicate);
    commit(putNode(draft, cloned), true, cloned.id, point ? { x: point.x + 40, y: point.y + 40 } : undefined);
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
