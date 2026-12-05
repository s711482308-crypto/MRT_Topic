/** Workflow wire contracts and editor state stay within the workflow feature. */
export const NODE_DRAG_TYPE = "application/x-mrt-node-kind";

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

export interface JsonSchema {
  $ref?: string;
  $defs?: Record<string, JsonSchema>;
  definitions?: Record<string, JsonSchema>;
  type?: string | string[];
  title?: string;
  title_key?: string;
  description?: string;
  default?: JsonValue;
  const?: JsonValue;
  enum?: JsonValue[];
  properties?: Record<string, JsonSchema>;
  required?: string[];
  additionalProperties?: boolean | JsonSchema;
  items?: JsonSchema;
  anyOf?: JsonSchema[];
  oneOf?: JsonSchema[];
  allOf?: JsonSchema[];
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  multipleOf?: number;
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  minItems?: number;
  maxItems?: number;
  [key: string]: unknown;
}

export interface InputPortDescriptor { name: string; type: string; accepted_types: string[]; required: boolean }
export interface OutputPortDescriptor { name: string; type: string; is_analysis?: boolean }

export interface NodeDescriptor {
  kind: string;
  title: string;
  title_key?: string | null;
  category: string;
  category_key?: string | null;
  locales?: Record<string, Record<string, string>>;
  scope: "source" | "group";
  input_ports: InputPortDescriptor[];
  output_ports: OutputPortDescriptor[];
  config_schema: JsonSchema;
  default_config: JsonObject;
  capabilities?: string[];
}

export interface PortConnection { node_id: string | null; port: string }
export interface WorkflowNode { id: string; kind: string; config: JsonObject; connections: Record<string, PortConnection> }
export interface WorkflowSpec { nodes: WorkflowNode[]; outputs: { analysis?: PortConnection } }
export interface PipelineDocument { configuration: JsonValue; catalog: NodeDescriptor[]; root_ports: OutputPortDescriptor[]; revision: string }
export interface PipelinePosition { x: number; y: number }
export interface PipelineViewportState { zoom: number; offset: PipelinePosition }
export interface PipelineEdgeSelection { target: string | null; input: string }
export type PipelineLayout = Record<string, PipelinePosition>;
export interface PipelineHistoryEntry { configuration: JsonValue; layout: PipelineLayout; selected: string | null; edge: PipelineEdgeSelection | null }
export interface PipelineClipboard { node: WorkflowNode; position: PipelinePosition | null }
export type PipelineShortcut = { kind: "undo" | "redo" | "copy" | "cut" | "paste" | "duplicate" | "delete" | "cancel" | "apply" | "zoom-in" | "zoom-out" | "fit" }
  | { kind: "move"; dx: number; dy: number };
export interface PipelineIssue { key: string; node: string; input?: string; path?: string; limit?: number }
export interface SchemaIssue { key: string; path: string; limit?: number }
export interface PipelineCanvasCallbacks {
  select: (id: string | null) => void;
  selectEdge?: (edge: PipelineEdgeSelection | null) => void;
  disconnect?: (edge: PipelineEdgeSelection) => void;
  layoutChanged?: (before: PipelineLayout) => void;
  connect: (source: PortConnection, target: string, input: string) => void;
  add?: (kind: string, position: PipelinePosition) => void;
}

export interface PipelineInspectorState {
  configuration: JsonObject;
  catalog: readonly NodeDescriptor[];
  roots: readonly OutputPortDescriptor[];
  selected: string | null;
  edge: PipelineEdgeSelection | null;
  visible: boolean;
}

export interface PipelineInspectorActions {
  currentNode: () => WorkflowNode | undefined;
  rename: (id: string, renamed: string) => void;
  changeKind: (id: string, kind: string) => void;
  connect: (id: string, input: string, source: PortConnection | null) => void;
  configure: (id: string, config: JsonObject, refresh?: boolean) => void;
  duplicate: () => void;
  remove: (id: string) => void;
  removeEdge: () => void;
  error: (error: unknown) => void;
}
