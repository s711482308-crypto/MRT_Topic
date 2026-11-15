import type { I18n } from "../../../shared/localization/i18n";
import type { SourceContext, SourceController } from "../../../shared/types/sources";
import { textElement } from "../../../shared/dom";
import { buttonMarkup, iconButton, textFieldMarkup } from "../../../shared/presentation/controls";
import { emptyMessage, panelHeadingMarkup } from "../../../shared/presentation/panels";
import { videoTime } from "../../../shared/format";

export const sourcePanelMarkup = String.raw`<aside class="source-panel" aria-labelledby="source-heading">
        ${panelHeadingMarkup("source-heading", "sources", "source-count")}
        <label class="upload-zone" id="upload-zone" for="upload"><span class="upload-icon" aria-hidden="true">＋</span><strong data-i18n="uploadVideo"></strong><span data-i18n="dropVideo"></span><small data-i18n="formats"></small><input id="upload" type="file" accept=".mp4,.avi,.mov,.mkv,.webm,.m4v,video/*"></label>
        <div id="upload-status" class="upload-status" role="status" hidden></div>
        <details class="source-form" id="camera-details"><summary data-i18n="addCamera"></summary><form id="camera-form">
          ${textFieldMarkup({ id: "camera-name", labelKey: "cameraName", required: true, maxLength: 80 })}
          ${textFieldMarkup({ id: "camera-device", labelKey: "cameraDevice", placeholderKey: "cameraDevicePlaceholder", required: true })}
          ${buttonMarkup({ id: "camera-submit", labelKey: "connectCamera", icon: "+" })}
        </form></details>
        <div id="sources" class="source-list"></div>
      </aside>`;



export function createSourcePanel(root: HTMLElement, i18n: I18n, controller: SourceController) {
  const element = <T extends HTMLElement = HTMLElement>(id: string): T => root.querySelector<T>(`#${id}`)!;
  const text = (id: string, value: string | number): void => { element(id).textContent = String(value); };
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  const input = element<HTMLInputElement>("upload");
  let sourcesKey = "";
  let context: SourceContext = { activeSourceId: null, runActive: false, maxUploadMb: 1024 };

  function render(): void {
    const { uploading, uploadProgress } = controller.state;
    element("upload-zone").classList.toggle("busy", uploading);
    input.disabled = uploading;
    element("upload-status").hidden = !uploading;
    text("upload-status", t(uploadProgress >= 100 ? "uploadValidating" : "uploading", { progress: uploadProgress }));
    element<HTMLButtonElement>("camera-submit").disabled = controller.state.addingCamera;
    element<HTMLInputElement>("camera-name").disabled = controller.state.addingCamera;
    element<HTMLInputElement>("camera-device").disabled = controller.state.addingCamera;
    renderSources();
  }
  function renderSources(): void {
    const { sources, selectedId, uploading, deleting } = controller.state;
    const signature = JSON.stringify([i18n.locale, sources, selectedId, context.activeSourceId, context.runActive, context.playing, uploading, deleting]);
    if (signature === sourcesKey) return;
    sourcesKey = signature;
    text("source-count", sources.length);
    const list = element("sources");
    list.replaceChildren();
    if (!sources.length) list.append(emptyMessage(t("noSources")));
    for (const source of sources) {
      const item = textElement("div", `source-item${source.id === selectedId ? " selected" : ""}`);
      const select = textElement("button", "source-select");
      select.type = "button";
      select.setAttribute("aria-pressed", String(source.id === selectedId));
      const glyph = textElement("span", "source-glyph", "▤");
      glyph.setAttribute("aria-hidden", "true");
      const copy = textElement("span", "source-copy");
      const title = textElement("strong", "", source.name);
      title.title = source.name;
      const metadata = source.kind === "camera" ? t("cameraSource") : t("sourceMetadata", {
        duration: videoTime(source.duration_seconds ?? 0), width: source.width ?? "—", height: source.height ?? "—",
      });
      copy.append(title, textElement("small", "", metadata));
      if (context.activeSourceId === source.id && (context.runActive || context.playing)) copy.append(textElement("small", "active-indicator", t(context.playing ? "playing" : "state_running")));
      select.append(glyph, copy);
      select.addEventListener("click", () => {
        controller.select(source.id);
      });
      const remove = iconButton("×", t("deleteSource", { name: source.name }), "danger");
      remove.disabled = deleting || ((context.runActive || !!context.playing) && context.activeSourceId === source.id);
      remove.addEventListener("click", () => void controller.removeSource(source.id));
      item.append(select, remove);
      list.append(item);
    }
  }


  async function importFile(file: File | undefined): Promise<void> {
    try { await controller.importFile(file, context.maxUploadMb); }
    finally { input.value = ""; }
  }
  input.addEventListener("change", () => void importFile(input.files?.[0]));
  const cameraForm = element<HTMLFormElement>("camera-form");
  element<HTMLButtonElement>("camera-submit").type = "submit";
  cameraForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!cameraForm.reportValidity()) return;
    const deviceValue = element<HTMLInputElement>("camera-device").value.trim();
    const device = /^\d+$/.test(deviceValue) ? Number(deviceValue) : deviceValue;
    if (await controller.addCamera({ name: element<HTMLInputElement>("camera-name").value.trim(), device })) {
      cameraForm.reset();
      element<HTMLDetailsElement>("camera-details").open = false;
    }
  });
  const uploadZone = element("upload-zone");
  uploadZone.addEventListener("dragover", (event) => { event.preventDefault(); if (!controller.state.uploading) uploadZone.classList.add("dragging"); });
  uploadZone.addEventListener("dragleave", () => uploadZone.classList.remove("dragging"));
  uploadZone.addEventListener("drop", (event) => {
    event.preventDefault();
    uploadZone.classList.remove("dragging");
    void importFile(event.dataTransfer?.files[0]);
  });
  return { update(next: SourceContext): void { context = next; render(); } };
}
