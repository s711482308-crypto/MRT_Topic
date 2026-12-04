import { api, ApiError } from "../../../shared/http/api";
import { nodeAssetUrl, uploadNodeAsset } from "../application/node-assets";
import { textElement } from "../../../shared/dom";
import type { AssetPickerOptions, NodeAsset, NodeAssetCatalog } from "../domain/assets";

/** One schema-declared resource field owns its requests and original-node binding. */
export function createAssetPicker(options: AssetPickerOptions) {
  const root = textElement("div", "pipeline-asset-picker");
  const controls = textElement("div", "pipeline-asset-controls");
  const actions = textElement("div", "pipeline-asset-actions");
  const select = document.createElement("select"); select.required = options.required; select.className = "pipeline-asset-select";
  select.setAttribute("aria-label", options.label);
  const upload = textElement("button", "button", options.t("assetUpload")); upload.type = "button";
  upload.setAttribute("aria-label", options.t("assetUploadFor", { field: options.label }));
  const refresh = textElement("button", "button", options.t("assetRefresh")); refresh.type = "button";
  refresh.setAttribute("aria-label", options.t("assetRefreshFor", { field: options.label }));
  const chooser = document.createElement("input"); chooser.type = "file"; chooser.hidden = true; chooser.required = false; chooser.className = "pipeline-asset-file";
  chooser.setAttribute("aria-label", options.t("assetUploadFor", { field: options.label }));
  const status = textElement("p", "pipeline-asset-status"); status.setAttribute("role", "status");
  const error = textElement("p", "pipeline-asset-error"); error.setAttribute("role", "alert"); error.hidden = true;
  const progress = document.createElement("progress"); progress.max = 100; progress.hidden = true;
  progress.setAttribute("aria-label", options.t("assetUploadProgress"));
  actions.append(upload, refresh, chooser); controls.append(select, actions); root.append(controls, status, error, progress);
  const url = nodeAssetUrl(options.nodeKind, options.fieldPath);
  let value = options.value ?? undefined;
  let catalog: NodeAssetCatalog | null = null;
  let disposed = false, loading = false, uploading = false;
  let generation = 0, percent = 0, uploadFinished = false;
  let problem = "", reason = "";
  let request: AbortController | null = null;
  const alive = (): boolean => !disposed && options.isCurrent();
  const extensions = (): string[] => catalog?.extensions ?? options.metadata.extensions ?? [];
  const compatible = (filename: string): boolean => !extensions().length || extensions().some((extension) => filename.toLowerCase().endsWith(extension.toLowerCase()));
  const selectedAsset = (): NodeAsset | undefined => catalog?.assets.find((asset) => asset.path === value);
  const markError = (exception: unknown): void => {
    const code = exception instanceof ApiError ? exception.code : "request";
    const aliases: Record<string, string> = { upload_too_large: "assetTooLarge", node_asset_extension_invalid: "assetExtensionInvalid", node_asset_empty: "assetEmptyFile", node_asset_write_failed: "assetWriteFailed", connection: "assetConnectionFailed", upload: "assetUploadFailed", node_asset_name_invalid: "assetNameInvalid", node_asset_path_invalid: "assetPathInvalid", pipeline_configuration_invalid: "assetFieldUnavailable", node_asset_field_invalid: "assetFieldUnavailable", node_kind_not_found: "assetFieldUnavailable" };
    problem = aliases[code] ?? "assetRequestFailed"; reason = exception instanceof ApiError ? exception.detail ?? "" : "";
  };
  function render(): void {
    if (!alive()) return;
    const missing = !!value && !!catalog && !selectedAsset(), incompatible = !!value && !compatible(value);
    root.dataset.state = problem ? "error" : uploading ? "uploading" : loading ? "loading" : incompatible ? "incompatible" : missing ? "missing" : !value ? "empty" : "ready";
    root.dataset.assetKind = catalog?.asset_kind ?? options.metadata.asset_kind ?? "model";
    select.disabled = loading || uploading || !catalog;
    upload.disabled = loading || uploading || !catalog; refresh.disabled = loading || uploading;
    chooser.disabled = uploading || loading || !catalog; chooser.accept = extensions().join(",");
    select.replaceChildren();
    const blank = textElement("option", "", options.t("assetChoose")); blank.value = ""; select.append(blank);
    if (value && !selectedAsset()) {
      const retained = textElement("option", "", value.replace(/\\/g, "/").split("/").at(-1) || value);
      retained.value = value; retained.title = value; retained.disabled = true; select.append(retained);
    }
    const assets = catalog?.assets ?? [];
    const pathsByName = new Map<string, Set<string>>();
    for (const asset of assets) {
      const paths = pathsByName.get(asset.name) ?? new Set<string>();
      paths.add(asset.path); pathsByName.set(asset.name, paths);
    }
    for (const asset of assets) {
      const duplicate = pathsByName.get(asset.name)!.size > 1;
      const location = asset.path.replace(/\\/g, "/").split("/").at(-2) ?? "";
      const option = textElement("option", "", duplicate ? `${asset.name} · ${location}` : asset.name); option.value = asset.path; option.title = asset.path; option.disabled = !compatible(asset.path); select.append(option);
    }
    select.value = value ?? ""; select.title = value ?? "";
    select.setCustomValidity(value ? options.validate(value) : options.required ? options.t("assetChoose") : "");
    let message = uploading ? percent >= 100 ? "assetFinalizing" : "assetUploading" : loading ? "assetLoading" : incompatible ? "assetExtensionInvalid" : missing ? "assetMissing" : uploadFinished ? "assetUploaded" : !catalog?.assets.length ? "assetNoFiles" : "assetReady";
    if (problem && !uploading && !loading) message = catalog ? value ? "assetValueRetained" : "assetChoose" : "assetLoadFailed";
    status.textContent = options.t(message, { progress: percent, extensions: extensions().join(", "), max: catalog?.max_upload_mb ?? "" });
    status.hidden = !problem && !uploading && !loading && !incompatible && !missing && !uploadFinished && !!catalog?.assets.length;
    error.hidden = !problem; error.textContent = problem ? `${options.t(problem, { max: catalog?.max_upload_mb ?? "", extensions: extensions().join(", ") })}${reason ? ` · ${reason}` : ""}` : "";
    progress.hidden = !uploading; progress.value = percent;
  }
  function choose(next: string | undefined): boolean {
    if (!alive()) return false;
    const invalid = next ? options.validate(next) : options.required ? options.t("assetChoose") : "";
    select.setCustomValidity(invalid);
    if (invalid) { select.reportValidity(); return false; }
    value = next; problem = ""; reason = ""; options.onChange(next); return true;
  }
  async function load(): Promise<void> {
    if (!alive() || uploading) return;
    request?.abort(); const current = ++generation, controller = new AbortController(); request = controller;
    loading = true; problem = ""; reason = ""; uploadFinished = false; render();
    try {
      const next = await api<NodeAssetCatalog>(url, { signal: controller.signal });
      if (!alive() || current !== generation || controller.signal.aborted) return;
      catalog = next; value = options.currentValue() ?? undefined;
    } catch (exception) { if (alive() && current === generation && !controller.signal.aborted) markError(exception); }
    finally { if (alive() && current === generation) { loading = false; if (request === controller) request = null; render(); } }
  }
  async function importFile(file: File | undefined): Promise<void> {
    if (!file || !alive() || uploading || !catalog) return;
    problem = ""; reason = ""; uploadFinished = false;
    if (!file.size || !compatible(file.name) || file.size > catalog.max_upload_mb * 1024 * 1024) {
      markError(new ApiError(!file.size ? "node_asset_empty" : !compatible(file.name) ? "node_asset_extension_invalid" : "upload_too_large")); render(); return;
    }
    request?.abort(); const current = ++generation, controller = new AbortController(); request = controller;
    const previous = options.currentValue(); uploading = true; percent = 0; render();
    try {
      const asset = await uploadNodeAsset(url, file, controller.signal, (next) => { if (alive() && current === generation) { percent = next; render(); } });
      if (!alive() || current !== generation || controller.signal.aborted) return;
      if (options.currentValue() !== previous) { value = options.currentValue() ?? undefined; return; }
      if (!catalog.assets.some((entry) => entry.path === asset.path)) catalog = { ...catalog, assets: [...catalog.assets, asset] };
      if (choose(asset.path)) uploadFinished = true;
    } catch (exception) { if (alive() && current === generation && !controller.signal.aborted) markError(exception); }
    finally { if (alive() && current === generation) { uploading = false; if (request === controller) request = null; chooser.value = ""; render(); } }
  }
  select.addEventListener("change", () => { if (!loading && !uploading && alive()) { uploadFinished = false; choose(select.value || undefined); render(); } });
  upload.addEventListener("click", () => { if (alive()) chooser.click(); });
  refresh.addEventListener("click", () => void load());
  chooser.addEventListener("change", () => void importFile(chooser.files?.[0]));
  void load();
  return {
    element: root,
    select,
    dispose(): void { disposed = true; generation++; request?.abort(); request = null; select.disabled = true; upload.disabled = true; refresh.disabled = true; chooser.disabled = true; },
  };
}
