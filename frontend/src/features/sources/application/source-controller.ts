import { api, ApiError, uploadVideo } from "../../../shared/http/api";
import type { CameraSourceRequest, Source } from "../../../shared/types/api";
import type { SourceCallbacks, SourceController } from "../../../shared/types/sources";

export function createSourceController(callbacks: SourceCallbacks): SourceController {
  let sources: Source[] = [];
  let selectedId = "";
  let uploading = false;
  let deleting = false;
  let uploadProgress = 0;
  let addingCamera = false;
  let refreshRevision = 0;

  async function refresh(signal?: AbortSignal): Promise<void> {
    const revision = ++refreshRevision;
    const refreshed = await api<Source[]>("/api/sources", { signal });
    if (signal?.aborted || revision !== refreshRevision) return;
    sources = refreshed;
    if (!sources.some((source) => source.id === selectedId)) selectedId = sources[0]?.id ?? "";
  }

  async function removeSource(id: string): Promise<void> {
    if (deleting) return;
    deleting = true;
    callbacks.clearError();
    callbacks.changed();
    try {
      await api(`/api/sources/${encodeURIComponent(id)}`, { method: "DELETE" });
      await refresh();
      callbacks.removed(id);
    } catch (error) { callbacks.error(error); }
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
      const source = await uploadVideo<Source>(file, (percent) => { uploadProgress = percent; callbacks.changed(); });
      await refresh();
      selectedId = source.id;
      callbacks.succeeded();
    } catch (error) { callbacks.error(error); }
    finally { uploading = false; callbacks.changed(); }
  }

  async function addCamera(request: CameraSourceRequest): Promise<boolean> {
    if (addingCamera) return false;
    addingCamera = true;
    callbacks.clearError();
    callbacks.changed();
    try {
      const source = await api<Source>("/api/sources/cameras", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
      });
      await refresh();
      selectedId = source.id;
      callbacks.succeeded();
      return true;
    } catch (error) { callbacks.error(error); return false; }
    finally { addingCamera = false; callbacks.changed(); }
  }

  return {
    refresh,
    removeSource,
    importFile,
    addCamera,
    select(id: string, notify = true): void {
      if (!sources.some((source) => source.id === id)) return;
      selectedId = id;
      if (notify) { callbacks.clearError(); callbacks.changed(); }
    },
    get state() { return { sources, selectedId, uploading, deleting, uploadProgress, addingCamera }; },
    get selected() { return sources.find((source) => source.id === selectedId) ?? null; },
    get selectedId() { return selectedId; },
    get busy() { return deleting || addingCamera; },
  };
}
