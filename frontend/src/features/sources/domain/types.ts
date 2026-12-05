import type { CameraSourceRequest, Source } from "../../../shared/types/api";

export interface SourceContext {
  maxUploadMb: number;
  videoExtensions: readonly string[];
  activeSourceIds: readonly string[];
  playingSourceIds: readonly string[];
  selectionLocked: boolean;
}

export interface SourceCallbacks {
  changed: () => void;
  clearError: () => void;
  error: (error: unknown) => void;
  resync: () => void;
}

export interface SourceState {
  sources: readonly Source[];
  selectedId: string;
  uploading: boolean;
  deleting: boolean;
  uploadProgress: number;
  addingCamera: boolean;
  cameraError: string;
  checkedSourceIds: readonly string[];
}

export interface SourceController {
  readonly state: SourceState;
  readonly selected: Source | null;
  readonly selectedId: string;
  readonly busy: boolean;
  applySources(sources: readonly Source[]): void;
  select(id: string, notify?: boolean): void;
  toggleCheckedSource(id: string): void;
  setCheckedSources(ids: readonly string[]): void;
  removeSource(id: string): Promise<void>;
  importFile(file: File | undefined, maxUploadMb: number): Promise<void>;
  addCamera(request: CameraSourceRequest): Promise<boolean>;
  clearCameraError(): void;
}
