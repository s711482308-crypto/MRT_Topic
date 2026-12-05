import type { I18n } from "../../../shared/localization/i18n";
import type { SourceContext, SourceController } from "../domain/types";
import { elementsById, setText, textElement } from "../../../shared/dom";
import { buttonMarkup, iconButton, textFieldMarkup } from "../../../shared/presentation/controls";
import { emptyMessage, panelHeadingMarkup } from "../../../shared/presentation/panels";
import { videoTime } from "../../../shared/format";

export const sourcePanelMarkup = String.raw`<aside class="source-panel" aria-labelledby="source-heading">
        ${panelHeadingMarkup("source-heading", "sources", "source-count")}
        <div class="source-actions"><label class="upload-zone" id="upload-zone" for="upload"><span class="upload-icon" aria-hidden="true">＋</span><strong data-i18n="uploadVideo"></strong><span class="sr-only" data-i18n="dropVideo"></span><small id="upload-formats" class="sr-only"></small><input id="upload" type="file"></label>
        <details class="source-form" id="camera-details"><summary><span data-i18n="addCamera"></span><small id="camera-status" role="status" hidden></small></summary><form id="camera-form">
          ${textFieldMarkup({ id: "camera-name", labelKey: "cameraName", required: true, maxLength: 80 })}
          ${textFieldMarkup({ id: "camera-device", labelKey: "cameraDevice", placeholderKey: "cameraDevicePlaceholder", required: true })}
          ${buttonMarkup({ id: "camera-submit", labelKey: "addCamera", icon: "+" })}
          <p id="camera-error" class="camera-error" role="alert" hidden></p>
        </form></details></div><div id="upload-status" class="upload-status" role="status" hidden></div>
        <div id="sources" class="source-list"></div>
        <section id="analysis-selection" class="analysis-selection" aria-labelledby="analysis-selection-title"><details class="analysis-selection-info"><summary><span id="analysis-selection-title" data-i18n="analysisSources"></span><span id="selection-count" class="count"></span></summary><p data-i18n="sourceSelectionHelp"></p></details></section>
      </aside>`;



export function createSourcePanel(root: HTMLElement, i18n: I18n, controller: SourceController) {
  const element = elementsById(root);
  const text = (id: string, value: string | number): void => setText(element(id), String(value));
  const t = (key: string, values?: Record<string, string | number>): string => i18n.t(key, values);
  const input = element<HTMLInputElement>("upload");
  let sourcesKey = "";
  let context: SourceContext = { activeSourceIds: [], playingSourceIds: [], selectionLocked: false, maxUploadMb: 1024, videoExtensions: [] };

  function render(): void {
    const { uploading, uploadProgress } = controller.state;
    const videoFormats = context.videoExtensions.map((extension) => extension.slice(1).toUpperCase()).join(" · ");
    element("upload-zone").classList.toggle("busy", uploading);
    element("upload-zone").title = videoFormats ? `${t("dropVideo")} · ${videoFormats}` : t("dropVideo");
    input.accept = context.videoExtensions.join(",");
    text("upload-formats", videoFormats);
    input.disabled = uploading;
    element("upload-status").hidden = !uploading;
    text("upload-status", t(uploadProgress >= 100 ? "uploadValidating" : "uploading", { progress: uploadProgress }));
    element<HTMLButtonElement>("camera-submit").disabled = controller.state.addingCamera;
    element<HTMLInputElement>("camera-name").disabled = controller.state.addingCamera;
    element<HTMLInputElement>("camera-device").disabled = controller.state.addingCamera;
    element("camera-status").hidden = !controller.state.addingCamera;
    text("camera-status", controller.state.addingCamera ? t("checkingCamera") : "");
    const cameraError = controller.state.cameraError;
    element("camera-error").hidden = !cameraError;
    const cameraErrorKey = cameraError === "validation" ? "cameraRequestValidation" : `error_${cameraError}`;
    text("camera-error", cameraError ? t(i18n.has(cameraErrorKey) ? cameraErrorKey : "error_request") : "");
    element<HTMLInputElement>("camera-device").setAttribute("aria-invalid", String(!!cameraError));
    if (cameraError) element<HTMLDetailsElement>("camera-details").open = true;
    text("selection-count", t("sourceSelectionCount", { count: controller.state.checkedSourceIds.length }));
    renderSources();
  }
  function renderSources(): void {
    const { sources, selectedId, uploading, deleting, checkedSourceIds } = controller.state;
    const signature = JSON.stringify([i18n.locale, sources, selectedId, context, uploading, deleting, checkedSourceIds]);
    if (signature === sourcesKey) return;
    sourcesKey = signature;
    text("source-count", sources.length);
    const list = element("sources");
    list.replaceChildren();
    if (!sources.length) list.append(emptyMessage(t("noSources")));
    for (const source of sources) {
      const item = textElement("div", `source-item${source.id === selectedId ? " selected" : ""}`);
      item.classList.toggle("source-checked", checkedSourceIds.includes(source.id));
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = checkedSourceIds.includes(source.id);
      checkbox.className = "source-checkbox";
      checkbox.setAttribute("aria-label", t("selectAnalysisSource", { name: source.name }));
      checkbox.disabled = !!context.selectionLocked;
      checkbox.addEventListener("change", () => controller.toggleCheckedSource(source.id));
      item.append(checkbox);
      const select = textElement("button", "source-select");
      select.type = "button";
      select.setAttribute("aria-pressed", String(source.id === selectedId));
      const glyph = textElement("span", "source-glyph", source.kind === "camera" ? "◉" : "▷");
      glyph.setAttribute("aria-hidden", "true");
      const copy = textElement("span", "source-copy");
      const title = textElement("strong", "", source.name);
      title.title = source.name;
      const metadata = source.kind === "camera" ? t("cameraSource") : t("sourceMetadata", {
        duration: videoTime(source.duration_seconds ?? 0), width: source.width ?? "—", height: source.height ?? "—",
      });
      const details = textElement("span", "source-meta");
      details.append(textElement("small", "", metadata));
      const active = context.activeSourceIds.includes(source.id);
      const playing = context.playingSourceIds.includes(source.id);
      if (active || playing) details.append(textElement("small", "active-indicator", t(playing ? "playing" : "state_running")));
      copy.append(title, details);
      select.append(glyph, copy);
      select.addEventListener("click", () => {
        controller.select(source.id);
      });
      const remove = iconButton("×", t("deleteSource", { name: source.name }), "danger");
      remove.disabled = deleting || active || !!playing;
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
  element("camera-device").setAttribute("aria-describedby", "camera-error");
  element<HTMLDetailsElement>("camera-details").addEventListener("toggle", (event) => {
    if (!(event.currentTarget as HTMLDetailsElement).open) controller.clearCameraError();
  });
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
