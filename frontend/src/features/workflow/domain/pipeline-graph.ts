import type { JsonObject, JsonValue, NodeDescriptor, OutputPortDescriptor, PipelineIssue, PortConnection, WorkflowNode, WorkflowSpec } from "./types";
import { isObject, schemaIssues } from "./schema";
export { isObject } from "./schema";

export function workflowSpec(configuration: JsonObject): WorkflowSpec {
  const workflow = configuration.workflow;
  return isObject(workflow) && Array.isArray(workflow.nodes) ? workflow as unknown as WorkflowSpec : { nodes: [], outputs: {} };
}
export function pipelineNodes(configuration: JsonObject): WorkflowNode[] { return workflowSpec(configuration).nodes; }
export function cloneWorkflowNode(configuration: JsonObject, node: WorkflowNode, preserveConnections: boolean): WorkflowNode {
  const identifiers = new Set(pipelineNodes(configuration).map((entry) => entry.id));
  let suffix = "_copy", counter = 1;
  let id = `${node.id.slice(0, 100 - suffix.length)}${suffix}`;
  while (identifiers.has(id)) { suffix = `_copy_${counter++}`; id = `${node.id.slice(0, 100 - suffix.length)}${suffix}`; }
  return { ...structuredClone(node), id, connections: preserveConnections ? structuredClone(node.connections) : {} };
}
function withWorkflow(configuration: JsonObject, workflow: WorkflowSpec): JsonObject { return { ...configuration, workflow: workflow as unknown as JsonValue }; }

export function putNode(configuration: JsonObject, node: WorkflowNode): JsonObject {
  const workflow = structuredClone(workflowSpec(configuration));
  const index = workflow.nodes.findIndex((entry) => entry.id === node.id);
  if (index < 0) workflow.nodes.push(structuredClone(node)); else workflow.nodes[index] = structuredClone(node);
  return withWorkflow(configuration, workflow);
}
export function removeNode(configuration: JsonObject, id: string): JsonObject {
  const workflow = structuredClone(workflowSpec(configuration));
  workflow.nodes = workflow.nodes.filter((node) => node.id !== id).map((node) => ({ ...node,
    connections: Object.fromEntries(Object.entries(node.connections).filter(([, edge]) => edge.node_id !== id)) }));
  if (workflow.outputs?.analysis?.node_id === id) delete workflow.outputs.analysis;
  return withWorkflow(configuration, workflow);
}
export function renameNode(configuration: JsonObject, id: string, renamed: string): JsonObject {
  if (!renamed.trim() || ["__proto__", "constructor", "prototype"].includes(renamed)) throw new Error("pipelineInvalidRole");
  if (id === renamed) return configuration;
  const workflow = structuredClone(workflowSpec(configuration));
  if (workflow.nodes.some((node) => node.id === renamed)) throw new Error("pipelineDuplicateRole");
  if (!workflow.nodes.some((node) => node.id === id)) throw new Error("pipelineMissingNode");
  workflow.nodes = workflow.nodes.map((node) => ({ ...node, id: node.id === id ? renamed : node.id,
    connections: Object.fromEntries(Object.entries(node.connections).map(([input, edge]) => [input, edge.node_id === id ? { ...edge, node_id: renamed } : edge])) }));
  if (workflow.outputs?.analysis?.node_id === id) workflow.outputs.analysis.node_id = renamed;
  return withWorkflow(configuration, workflow);
}
export function outputType(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[], edge: PortConnection): string | null {
  if (edge.node_id === null) return roots.find((port) => port.name === edge.port)?.type ?? null;
  const node = pipelineNodes(configuration).find((item) => item.id === edge.node_id);
  return catalog.find((item) => item.kind === node?.kind)?.output_ports.find((port) => port.name === edge.port)?.type ?? null;
}
export function connectionIssue(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[], edge: PortConnection, target: string, inputName: string): string | null {
  const nodes = pipelineNodes(configuration);
  const node = nodes.find((item) => item.id === target);
  const descriptor = catalog.find((item) => item.kind === node?.kind);
  const input = descriptor?.input_ports.find((port) => port.name === inputName);
  if (!node || (edge.node_id !== null && !nodes.some((item) => item.id === edge.node_id))) return "pipelineMissingNode";
  if (!input) return "pipelineUnknownPort";
  const type = outputType(configuration, catalog, roots, edge);
  if (!type || !(input.accepted_types ?? [input.type]).includes(type)) return "pipelineIncompatiblePorts";
  const visit = (id: string, seen = new Set<string>()): boolean => {
    if (id === target) return true;
    if (seen.has(id)) return false;
    seen.add(id);
    return Object.values(nodes.find((item) => item.id === id)?.connections ?? {}).some((connection) => connection.node_id !== null && visit(connection.node_id, seen));
  };
  return edge.node_id !== null && visit(edge.node_id) ? "pipelineCycle" : null;
}
export function connectNodes(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[], source: PortConnection, target: string, input: string): JsonObject {
  const issue = connectionIssue(configuration, catalog, roots, source, target, input);
  if (issue) throw new Error(issue);
  const node = pipelineNodes(configuration).find((entry) => entry.id === target)!;
  return putNode(configuration, { ...node, connections: { ...node.connections, [input]: structuredClone(source) } });
}
export function disconnectNode(configuration: JsonObject, id: string, input: string): JsonObject {
  const node = pipelineNodes(configuration).find((entry) => entry.id === id);
  if (!node) return configuration;
  const connections = { ...node.connections }; delete connections[input];
  return putNode(configuration, { ...node, connections });
}
export function setAnalysisOutput(configuration: JsonObject, edge: PortConnection | null): JsonObject {
  const workflow = structuredClone(workflowSpec(configuration)); workflow.outputs = { ...workflow.outputs };
  if (edge) workflow.outputs.analysis = structuredClone(edge); else delete workflow.outputs.analysis;
  return withWorkflow(configuration, workflow);
}

/** Infer the runnable analysis tail from declared data types and actual edges. */
function terminalAnalysis(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[]): { candidates: PortConnection[]; selected: PortConnection | null } {
  const workflow = workflowSpec(configuration), nodes = new Map(workflow.nodes.map((node) => [node.id, node]));
  const kinds = new Map(catalog.map((descriptor) => [descriptor.kind, descriptor]));
  const complete = new Map<string, boolean>(), visiting = new Set<string>();
  const ready = (id: string): boolean => {
    if (complete.has(id)) return complete.get(id)!;
    if (visiting.has(id)) return false;
    visiting.add(id);
    const node = nodes.get(id), descriptor = node ? kinds.get(node.kind) : undefined;
    let valid = !!node && !!descriptor;
    if (node && descriptor) {
      valid = !schemaIssues(node.config, descriptor.config_schema).length
        && descriptor.input_ports.every((input) => !input.required || !!node.connections[input.name])
        && Object.entries(node.connections).every(([input, edge]) => !connectionIssue(configuration, catalog, roots, edge, id, input)
          && (edge.node_id === null || ready(edge.node_id)));
    }
    visiting.delete(id); complete.set(id, valid); return valid;
  };
  const frameAncestors = new Map<string, boolean>();
  const receivesFrame = (id: string, seen = new Set<string>()): boolean => {
    if (frameAncestors.has(id)) return frameAncestors.get(id)!;
    if (seen.has(id)) return false;
    seen.add(id);
    const connected = Object.values(nodes.get(id)?.connections ?? {}).some((edge) => edge.node_id === null
      ? roots.some((port) => port.name === edge.port && port.type === "FrameInput")
      : receivesFrame(edge.node_id, seen));
    frameAncestors.set(id, connected);
    return connected;
  };
  const active = workflow.nodes.filter((node) => ready(node.id));
  const analysisNodes = new Set(active.filter((node) => receivesFrame(node.id)
    && kinds.get(node.kind)?.output_ports.some((port) => port.type === "FrameAnalysis")).map((node) => node.id));
  const consumers = new Map<string, WorkflowNode[]>();
  const key = (edge: PortConnection): string => JSON.stringify([edge.node_id, edge.port]);
  for (const node of active) for (const edge of Object.values(node.connections)) {
    const list = consumers.get(key(edge)) ?? []; list.push(node); consumers.set(key(edge), list);
  }
  const hasAnalysisDescendant = (edge: PortConnection, seen = new Set<string>()): boolean => {
    for (const node of consumers.get(key(edge)) ?? []) {
      if (analysisNodes.has(node.id)) return true;
      if (seen.has(node.id)) continue;
      seen.add(node.id);
      if (kinds.get(node.kind)?.output_ports.some((port) => hasAnalysisDescendant({ node_id: node.id, port: port.name }, seen))) return true;
    }
    return false;
  };
  const candidates = active.filter((node) => analysisNodes.has(node.id)).flatMap((node) => (kinds.get(node.kind)?.output_ports ?? [])
    .filter((port) => port.type === "FrameAnalysis")
    .map((port) => ({ node_id: node.id, port: port.name }))
    .filter((edge) => !hasAnalysisDescendant(edge)));
  const previous = workflow.outputs?.analysis;
  const selected = candidates.length === 1 ? candidates[0]
    : candidates.find((edge) => edge.node_id === previous?.node_id && edge.port === previous.port) ?? null;
  return { candidates, selected };
}

export function normalizeAnalysisOutput(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[] = [{ name: "frame", type: "FrameInput" }]): JsonObject {
  const { selected } = terminalAnalysis(configuration, catalog, roots), previous = workflowSpec(configuration).outputs?.analysis;
  if (selected?.node_id === previous?.node_id && selected?.port === previous?.port) return configuration;
  if (!selected && !previous) return configuration;
  return setAnalysisOutput(configuration, selected);
}
export function pipelineIssues(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[] = [{ name: "frame", type: "FrameInput" }]): PipelineIssue[] {
  const workflow = workflowSpec(configuration), result: PipelineIssue[] = [], identifiers = new Set<string>();
  for (const node of workflow.nodes) {
    if (identifiers.has(node.id)) result.push({ key: "pipelineDuplicateRole", node: node.id });
    identifiers.add(node.id);
    const descriptor = catalog.find((entry) => entry.kind === node.kind);
    if (!descriptor) { result.push({ key: "pipelineUnknownKind", node: node.id }); continue; }
    for (const input of descriptor.input_ports) if (input.required && !node.connections[input.name]) result.push({ key: "pipelineRequiredInput", node: node.id, input: input.name });
    for (const [input, edge] of Object.entries(node.connections)) { const key = connectionIssue(configuration, catalog, roots, edge, node.id, input); if (key) result.push({ key, node: node.id, input }); }
    for (const issue of schemaIssues(node.config, descriptor.config_schema)) result.push({ ...issue, node: node.id });
  }
  const analysis = terminalAnalysis(configuration, catalog, roots);
  if (!analysis.selected) result.push({ key: analysis.candidates.length > 1 ? "pipelineAnalysisFlowAmbiguous" : "pipelineAnalysisFlowRequired", node: "" });
  return result;
}
export function replaceNodeKind(configuration: JsonObject, id: string, descriptor: NodeDescriptor, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[]): JsonObject {
  const node = pipelineNodes(configuration).find((entry) => entry.id === id);
  if (!node) throw new Error("pipelineMissingNode");
  const config = structuredClone(descriptor.default_config);
  for (const [key, value] of Object.entries(node.config)) { const schema = descriptor.config_schema.properties?.[key]; if (schema && schemaIssues(value, schema, descriptor.config_schema, key).length === 0) config[key] = structuredClone(value); }
  let next = putNode(configuration, { ...node, kind: descriptor.kind, config, connections: {} });
  for (const [input, edge] of Object.entries(node.connections)) if (!connectionIssue(next, catalog, roots, edge, id, input)) next = connectNodes(next, catalog, roots, edge, id, input);
  for (const current of pipelineNodes(next)) for (const [input, edge] of Object.entries(current.connections)) if (edge.node_id === id && connectionIssue(next, catalog, roots, edge, current.id, input)) next = disconnectNode(next, current.id, input);
  const analysis = workflowSpec(next).outputs?.analysis;
  if (analysis && !["FrameAnalysis"].includes(outputType(next, catalog, roots, analysis) ?? "")) next = setAnalysisOutput(next, null);
  return next;
}
