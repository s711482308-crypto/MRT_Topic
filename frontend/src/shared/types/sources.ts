import type { CameraSourceRequest, Source } from "./api";

export interface SourceContext {
  activeSourceId: string | null;
  runActive: boolean;
  playing?: boolean;
  maxUploadMb: number;
}

export interface SourceCallbacks {
  changed: () => void;
  clearError: () => void;
  error: (error: unknown) => void;
  removed: (id: string) => void;
  succeeded: () => void;
}

export interface SourceState {
  sources: readonly Source[];
  selectedId: string;
  uploading: boolean;
  deleting: boolean;
  uploadProgress: number;
  addingCamera: boolean;
}

export interface SourceController {
  readonly state: SourceState;
  readonly selected: Source | null;
  readonly selectedId: string;
  readonly busy: boolean;
  refresh(signal?: AbortSignal): Promise<void>;
  select(id: string, notify?: boolean): void;
  removeSource(id: string): Promise<void>;
  importFile(file: File | undefined, maxUploadMb: number): Promise<void>;
  addCamera(request: CameraSourceRequest): Promise<boolean>;
}
