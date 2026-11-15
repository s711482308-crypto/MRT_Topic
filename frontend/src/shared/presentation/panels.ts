import { escapeHtml, textElement } from "../dom";

export function panelHeadingMarkup(id: string, labelKey: string, countId?: string): string {
  return `<div class="panel-heading"><h2 id="${escapeHtml(id)}" data-i18n="${escapeHtml(labelKey)}"></h2>${countId ? `<span id="${escapeHtml(countId)}" class="count">0</span>` : ""}</div>`;
}

export function emptyMessage(message: string): HTMLDivElement {
  return textElement("div", "empty-message", message);
}
