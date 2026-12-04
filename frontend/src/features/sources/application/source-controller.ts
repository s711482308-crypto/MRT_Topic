import { api, ApiError, uploadMultipart } from "../../../shared/http/api";
import type { CameraSourceRequest, Source } from "../../../shared/types/api";
import type { SourceCallbacks, SourceController } from "../domain/types";

export function createSourceController(callbacks: SourceCallbacks): SourceController {
  let sources: Source[] = [];
  let selectedId = "";
  let checkedSourceIds: string[] = [];
  let uploading = false;
  let deleting = false;
  let uploadProgress = 0;
  let addingCamera = false;
  let cameraError = "";
  function applySources(next: readonly Source[]): void {
    sources = [...next];
    const available = new Set(sources.map((source) => source.id));
    checkedSourceIds = checkedSourceIds.filter((id) => available.has(id));
    if (!available.has(selectedId)) selectedId = sources[0]?.id ?? "";
  }

  function remember(source: Source): void {
    applySources([...sources.filter((entry) => entry.id !== source.id), source]);
    selectedId = source.id;
  }

  function reconcileUnknownOutcome(error: unknown): void {
    if (!(error instanceof ApiError) || ["connection", "request", "upload"].includes(error.code)) callbacks.resync();
  }

  async function removeSource(id: string): Promise<void> {
    if (deleting) return;
    deleting = true;
    callbacks.clearError();
    callbacks.changed();
    try {
      await api(`/api/sources/${encodeURIComponent(id)}`, { method: "DELETE" });
      applySources(sources.filter((source) => source.id !== id));
      callbacks.removed(id);
    } catch (error) { callbacks.error(error); reconcileUnknownOutcome(error); }
    finally { deleting = false; callbacks.changed(); }
  }

  async function importFile(file: File | undefined, maxUploadMb: number): Promise<void> {
    if (!file || uploading) return;
    if (file.size > maxUploadMb * 1024 * 1024) { callbacks.error(new ApiError("file_too_large")); return; }
    uploading = true;
    uploadProgress = 0;
    callbacks.clearError();
    callbacks.changed();
    try {
      const source = await uploadMultipart<Source>("/api/sources", file, (percent) => { uploadProgress = percent; callbacks.changed(); });
      remember(source);
      callbacks.resync();
    } catch (error) { callbacks.error(error); reconcileUnknownOutcome(error); }
    finally { uploading = false; callbacks.changed(); }
  }

  async function addCamera(request: CameraSourceRequest): Promise<boolean> {
    if (addingCamera) return false;
    addingCamera = true;
    cameraError = "";
    callbacks.clearError();
    callbacks.changed();
    try {
      const source = await api<Source>("/api/sources/cameras", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
      });
      remember(source);
      callbacks.resync();
      return true;
    } catch (error) { cameraError = error instanceof ApiError ? error.code : "request"; reconcileUnknownOutcome(error); return false; }
    finally { addingCamera = false; callbacks.changed(); }
  }

  return {
    applySources,
    removeSource,
    importFile,
    addCamera,
    clearCameraError(): void { if (cameraError) { cameraError = ""; callbacks.changed(); } },
    toggleCheckedSource(id: string): void {
      if (!sources.some((source) => source.id === id)) return;
      checkedSourceIds = checkedSourceIds.includes(id) ? checkedSourceIds.filter((entry) => entry !== id) : [...checkedSourceIds, id];
      callbacks.changed();
    },
    setCheckedSources(ids: readonly string[]): void {
      const available = new Set(sources.map((source) => source.id));
      checkedSourceIds = [...new Set(ids)].filter((id) => available.has(id));
    },
    select(id: string, notify = true): void {
      if (!sources.some((source) => source.id === id)) return;
      selectedId = id;
      if (notify) { callbacks.clearError(); callbacks.changed(); }
    },
    get state() { return { sources, selectedId, uploading, deleting, uploadProgress, addingCamera, cameraError, checkedSourceIds }; },
    get selected() { return sources.find((source) => source.id === selectedId) ?? null; },
    get selectedId() { return selectedId; },
    get busy() { return deleting || addingCamera; },
  };
}
