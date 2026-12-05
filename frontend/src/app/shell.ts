import { sourcePanelMarkup } from "../features/sources/presentation/source-panel";
import { monitorPanelMarkup } from "../features/monitoring/presentation/monitor-panel";
import { pipelineEditorMarkup } from "../features/workflow/presentation/editor-shell";
import { preferenceSelectMarkup } from "../shared/presentation/controls";

export const workbenchMarkup = String.raw`<div id="mrt-app">
    <header class="topbar">
      <a class="brand" href="/" data-i18n-aria="brandName"><span class="brand-icon" aria-hidden="true" data-i18n="brandSymbol"></span><strong><span data-i18n="brandPrimary"></span> <span class="brand-secondary" data-i18n="brandSecondary"></span></strong></a>
      <nav class="view-tabs" role="tablist" data-i18n-aria="workbenchViews"><button id="monitor-tab" type="button" role="tab" aria-selected="true" aria-controls="monitor-workbench" data-i18n="monitorView"></button><button id="pipeline-tab" type="button" role="tab" aria-selected="false" aria-controls="pipeline-editor" data-i18n="pipelineEditorTitle" tabindex="-1"></button></nav>
      <div class="topbar-actions"><span id="connection" class="connection" role="status"></span><details class="topbar-preferences" id="appearance-settings"><summary data-i18n="appearanceSettings"></summary><div class="preferences-panel"><div class="preference-field"><span data-i18n="themeControl"></span>${preferenceSelectMarkup("theme", "themeControl")}</div><div class="preference-field"><span data-i18n="language"></span>${preferenceSelectMarkup("locale", "language", [{ value: "zh-TW", labelKey: "languageZhTW" }, { value: "en", labelKey: "languageEn" }])}</div></div></details></div>
    </header>

    <div id="pipeline-diagnostic" class="notification" role="alert" hidden></div>
    <div id="monitor-workbench" class="workbench" role="tabpanel" aria-labelledby="monitor-tab">
      ${sourcePanelMarkup}

      ${monitorPanelMarkup}

    </div>
    ${pipelineEditorMarkup}
  </div>`;
