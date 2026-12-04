import { ApiError, uploadMultipart } from "../../../shared/http/api";
import type { NodeAsset } from "../domain/assets";

export function nodeAssetUrl(nodeKind: string, fieldPath: readonly string[]): string {
  const parameters = new URLSearchParams({ node_kind: nodeKind });
  for (const field of fieldPath) parameters.append("field", field);
  return `/api/node-assets?${parameters.toString()}`;
}

/** Validate node-asset responses after shared transport completes. */
export async function uploadNodeAsset(url: string, file: File, signal: AbortSignal,
  progress: (percent: number) => void): Promise<NodeAsset> {
  const payload = await uploadMultipart<unknown>(url, file, progress, signal);
  const entry = payload && typeof payload === "object" ? payload as Record<string, unknown> : {};
  if (typeof entry.path !== "string" || typeof entry.name !== "string" || !Number.isSafeInteger(entry.size_bytes) || Number(entry.size_bytes) < 0) throw new ApiError("request");
  return entry as unknown as NodeAsset;
}
