/** Asset contracts belong to schema-driven workflow configuration. */
export type AssetKind = "model" | "config" | "labels";

export interface NodeAsset {
  path: string;
  name: string;
  size_bytes: number;
}

export interface NodeAssetCatalog {
  assets: NodeAsset[];
  extensions: string[];
  asset_kind: AssetKind;
  max_upload_mb: number;
}

export interface AssetFieldMetadata {
  widget: "asset" | "model";
  asset_kind?: AssetKind;
  extensions?: string[];
}

export interface SchemaAssetContext {
  nodeKind: string;
  isCurrent: () => boolean;
  registerDisposer: (dispose: () => void) => void;
}

export interface AssetPickerOptions {
  nodeKind: string;
  fieldPath: readonly string[];
  value: string | null | undefined;
  metadata: AssetFieldMetadata;
  label: string;
  required: boolean;
  t: (key: string, values?: Record<string, string | number>) => string;
  isCurrent: () => boolean;
  currentValue: () => string | null | undefined;
  validate: (path: string) => string;
  onChange: (path: string | undefined) => void;
}
