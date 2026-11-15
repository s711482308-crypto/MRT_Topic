import { escapeHtml, textElement } from "../dom";
import type { ButtonOptions, ControlTone, SelectOption, TextFieldOptions } from "../types/presentation";

export function buttonMarkup(options: ButtonOptions): string {
  return `<button type="button" class="button${options.primary ? " primary" : ""}" id="${escapeHtml(options.id)}"${options.disabled ? " disabled" : ""}><span aria-hidden="true">${escapeHtml(options.icon)}</span><span data-i18n="${escapeHtml(options.labelKey)}"></span></button>`;
}

export function iconButton(icon: string, label: string, tone: ControlTone = "default"): HTMLButtonElement {
  const button = textElement("button", "button icon-button", icon);
  button.type = "button";
  button.title = label;
  button.setAttribute("aria-label", label);
  button.dataset.tone = tone;
  return button;
}

export function preferenceSelectMarkup(id: string, labelKey: string, options: readonly SelectOption[] = []): string {
  return `<label class="sr-only" for="${escapeHtml(id)}" data-i18n="${escapeHtml(labelKey)}"></label><select id="${escapeHtml(id)}">${options.map((option) => `<option value="${escapeHtml(option.value)}" data-i18n="${escapeHtml(option.labelKey)}"></option>`).join("")}</select>`;
}

export function textFieldMarkup(options: TextFieldOptions): string {
  return `<label class="form-field" for="${escapeHtml(options.id)}"><span data-i18n="${escapeHtml(options.labelKey)}"></span><input type="text" id="${escapeHtml(options.id)}" autocomplete="off"${options.required ? " required" : ""}${options.maxLength ? ` maxlength="${options.maxLength}"` : ""}${options.placeholderKey ? ` data-i18n-placeholder="${escapeHtml(options.placeholderKey)}"` : ""}></label>`;
}
