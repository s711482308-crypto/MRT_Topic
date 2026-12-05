export const pipelineEditorMarkup = String.raw`<section id="pipeline-editor" class="pipeline-editor" aria-labelledby="pipeline-editor-title" tabindex="-1" hidden>
  <div class="pipeline-heading">
    <div><h1 id="pipeline-editor-title" data-i18n="pipelineEditorTitle"></h1><p data-i18n="pipelineEditorDescription"></p></div>
    <div class="pipeline-main-actions"><span id="pipeline-draft-state" class="state-badge"></span>
      <div class="pipeline-history-actions"><button id="pipeline-undo" class="button pipeline-icon-control" type="button" data-i18n-aria="pipelineUndo"><span aria-hidden="true">↶</span></button><button id="pipeline-redo" class="button pipeline-icon-control" type="button" data-i18n-aria="pipelineRedo"><span aria-hidden="true">↷</span></button></div>
      <button id="pipeline-arrange" class="button" type="button" data-i18n="pipelineArrange"></button>
      <details class="pipeline-more" id="pipeline-more"><summary class="button" data-i18n="pipelineMoreActions"></summary><div class="pipeline-menu">
        <div class="pipeline-menu-actions"><button id="pipeline-reload-nodes" class="button" type="button" data-i18n="pipelineReloadNodes"></button><button id="pipeline-reload" class="button" type="button" data-i18n="pipelineReload"></button><button id="pipeline-restore" class="button" type="button" data-i18n="pipelineRestore"></button></div>
  <details class="pipeline-service-settings"><summary data-i18n="pipelineServiceSettings"></summary><p data-i18n="pipelineServiceSettingsHelp"></p><textarea id="pipeline-service-json" rows="10" data-i18n-aria="pipelineServiceSettings"></textarea></details>
  <details class="pipeline-shortcuts"><summary data-i18n="pipelineShortcutsTitle"></summary><p data-i18n="pipelineShortcutsScope"></p><dl class="pipeline-shortcut-list">
    <dt><kbd data-i18n="shortcutKeysUndo"></kbd></dt><dd data-i18n="pipelineUndo"></dd>
    <dt><kbd data-i18n="shortcutKeysRedo"></kbd></dt><dd data-i18n="pipelineRedo"></dd>
    <dt><kbd data-i18n="shortcutKeysClipboard"></kbd></dt><dd data-i18n="pipelineShortcutClipboard"></dd>
    <dt><kbd data-i18n="shortcutKeysDuplicate"></kbd></dt><dd data-i18n="pipelineShortcutDuplicate"></dd>
    <dt><kbd data-i18n="shortcutKeysDelete"></kbd></dt><dd data-i18n="pipelineShortcutDelete"></dd>
    <dt><kbd data-i18n="shortcutKeysCancel"></kbd></dt><dd data-i18n="pipelineShortcutCancel"></dd>
    <dt><kbd data-i18n="shortcutKeysApply"></kbd></dt><dd data-i18n="pipelineApply"></dd>
    <dt><kbd data-i18n="shortcutKeysMove"></kbd></dt><dd data-i18n="pipelineShortcutMove"></dd>
    <dt><kbd data-i18n="shortcutKeysZoom"></kbd></dt><dd data-i18n="pipelineShortcutZoom"></dd>
    <dt><kbd data-i18n="shortcutKeysFit"></kbd></dt><dd data-i18n="pipelineShortcutFit"></dd>
  </dl></details>
      </div></details><button id="pipeline-apply" class="button primary" type="button" data-i18n="pipelineApply"></button>
    </div>
  </div>
  <label id="pipeline-output-field" class="pipeline-field pipeline-output"><span data-i18n="pipelineOutputLabel"></span><select id="pipeline-analysis-output"></select></label>
  <p id="pipeline-status" class="pipeline-status" role="status" hidden></p><div id="pipeline-error" class="notification" role="alert" hidden></div>
  <section id="pipeline-repair" class="pipeline-field" aria-labelledby="pipeline-repair-title" hidden>
    <h2 id="pipeline-repair-title"></h2>
    <textarea id="pipeline-repair-json" rows="10" spellcheck="false" aria-labelledby="pipeline-repair-title" aria-describedby="pipeline-validation"></textarea>
    <div><button id="pipeline-repair-update" type="button" class="button" data-i18n="pipelineRepairUpdateDraft"></button></div>
  </section>
  <div id="pipeline-layout" class="pipeline-layout"><aside id="pipeline-node-palette"></aside><section id="pipeline-graph" class="pipeline-graph"></section><aside id="pipeline-inspector" class="pipeline-inspector" data-i18n-aria="pipelineNodeProperties"></aside></div>
  <ul id="pipeline-validation" class="pipeline-validation"></ul>
</section>`;
