import type { JsonObject, JsonValue, NodeDescriptor, OutputPortDescriptor, PipelineIssue, PortConnection, WorkflowNode, WorkflowSpec } from "./types";
import { isObject, schemaIssues } from "./schema";
export { isObject } from "./schema";

/** The wire format defaults omitted per-node settings and inputs to empty objects. */
export function readWorkflowConfiguration(configuration: JsonObject): JsonObject;
export function readWorkflowConfiguration(configuration: JsonValue): JsonValue;
export function readWorkflowConfiguration(configuration: JsonValue): JsonValue {
  if (!isObject(configuration)) return configuration;
  const workflow = configuration.workflow;
  if (!isObject(workflow) || !Array.isArray(workflow.nodes)) return configuration;
  return { ...configuration, workflow: { ...workflow, nodes: workflow.nodes.map((node) =>
    isObject(node) ? { config: {}, connections: {}, ...node } : node) } };
}

function isConnection(value: JsonValue): boolean {
  return isObject(value) && (value.node_id === null || typeof value.node_id === "string") && typeof value.port === "string";
}

/** Report shapes the visual graph cannot edit. Leave those values in the raw draft. */
export function workflowStructureIssue(configuration: JsonValue): string | null {
  if (!isObject(configuration)) return "configuration";
  const workflow = configuration.workflow;
  if (!isObject(workflow)) return "workflow";
  if (!Array.isArray(workflow.nodes)) return "workflow.nodes";
  for (const [index, node] of workflow.nodes.entries()) {
    const path = `workflow.nodes[${index}]`;
    if (!isObject(node)) return path;
    if (typeof node.id !== "string" || !node.id) return `${path}.id`;
    if (typeof node.kind !== "string" || !node.kind) return `${path}.kind`;
    if (!isObject(node.config)) return `${path}.config`;
    if (!isObject(node.connections)) return `${path}.connections`;
    for (const [input, edge] of Object.entries(node.connections)) {
      if (!isConnection(edge)) return `${path}.connections.${input}`;
    }
  }
  if (workflow.outputs !== undefined) {
    if (!isObject(workflow.outputs)) return "workflow.outputs";
    for (const [name, edge] of Object.entries(workflow.outputs)) {
      if (!isConnection(edge)) return `workflow.outputs.${name}`;
    }
  }
  return null;
}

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

const analysisPort = (port: OutputPortDescriptor): boolean => port.is_analysis ?? port.type === "FrameAnalysis";

export function analysisOutputs(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[]): PortConnection[] {
  const nodes = new Map(pipelineNodes(configuration).map((node) => [node.id, node]));
  const kinds = new Map(catalog.map((descriptor) => [descriptor.kind, descriptor]));
  function receivesFrame(id: string, seen = new Set<string>()): boolean {
    if (seen.has(id)) return false;
    seen.add(id);
    return Object.values(nodes.get(id)?.connections ?? {}).some((edge) => edge.node_id === null
      ? roots.some((port) => port.name === edge.port && port.type === "FrameInput") : receivesFrame(edge.node_id, seen));
  }
  return [...nodes.values()].filter((node) => receivesFrame(node.id)).flatMap((node) => (kinds.get(node.kind)?.output_ports ?? [])
    .filter(analysisPort).map((port) => ({ node_id: node.id, port: port.name })));
}

/** Infer a runnable tail only for a workflow that has no explicit output. */
export function terminalAnalysis(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[]): PortConnection[] {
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
  const active = workflow.nodes.filter((node) => ready(node.id));
  const outputs = analysisOutputs(configuration, catalog, roots).filter((edge) => edge.node_id !== null && ready(edge.node_id));
  const analysisNodes = new Set(outputs.map((edge) => edge.node_id));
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
  return outputs.filter((edge) => !hasAnalysisDescendant(edge));
}

export function normalizeAnalysisOutput(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[] = [{ name: "frame", type: "FrameInput" }]): JsonObject {
  if (workflowSpec(configuration).outputs?.analysis) return configuration;
  const candidates = terminalAnalysis(configuration, catalog, roots);
  return candidates.length === 1 ? setAnalysisOutput(configuration, candidates[0]) : configuration;
}
export function pipelineIssues(configuration: JsonObject, catalog: readonly NodeDescriptor[], roots: readonly OutputPortDescriptor[] = [{ name: "frame", type: "FrameInput" }]): PipelineIssue[] {
  const invalidPath = workflowStructureIssue(configuration);
  if (invalidPath) return [{ key: "pipelineInvalidWorkflowShape", node: "", path: invalidPath }];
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
  const selected = workflow.outputs?.analysis;
  if (selected) {
    if (!analysisOutputs(configuration, catalog, roots).some((edge) => edge.node_id === selected.node_id && edge.port === selected.port)) {
      result.push({ key: "pipelineAnalysisOutputUnavailable", node: "" });
    }
  } else {
    const candidates = terminalAnalysis(configuration, catalog, roots);
    if (candidates.length !== 1) result.push({ key: candidates.length ? "pipelineAnalysisFlowAmbiguous" : "pipelineAnalysisFlowRequired", node: "" });
  }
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
  return next;
}
