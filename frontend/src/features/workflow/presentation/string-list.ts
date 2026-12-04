import { textElement } from "../../../shared/dom";
import type { I18n } from "../../../shared/localization/i18n";
import type { JsonSchema, JsonValue } from "../domain/types";

interface StringListOptions {
  value: string[] | null | undefined;
  itemSchema: JsonSchema;
  title: string;
  i18n: I18n;
  validate(value: JsonValue | undefined): string;
  change(value: string[]): void;
}

/** Edit string values without turning empty lists into null or inventing defaults. */
export function createStringList(options: StringListOptions): { element: HTMLElement; input: HTMLInputElement } {
  const { i18n, title } = options;
  const element = textElement("div", "pipeline-string-list");
  const list = textElement("ul", "pipeline-string-list-items");
  const empty = textElement("p", "pipeline-string-list-empty", i18n.t("pipelineStringListEmpty"));
  const addRow = textElement("div", "pipeline-string-list-add");
  const input = document.createElement("input"); input.type = "text";
  input.placeholder = i18n.t("pipelineStringListPlaceholder");
  const add = textElement("button", "button", i18n.t("pipelineStringListAdd")); add.type = "button";
  add.setAttribute("aria-label", i18n.t("pipelineStringListAddFor", { field: title }));
  const status = textElement("p", "pipeline-string-list-error"); status.setAttribute("role", "status");
  let values = [...(options.value ?? [])];
  let current: JsonValue | undefined = options.value;

  const validity = (error = options.validate(current)): void => {
    input.setCustomValidity(error); status.textContent = error; status.hidden = !error;
  };
  const update = (next: string[], report = false): void => {
    values = next; current = next;
    const error = options.validate(next); validity(error);
    if (!error) { options.change(next); element.dispatchEvent(new Event("change", { bubbles: true })); }
    else if (report) input.reportValidity();
  };
  const render = (): void => {
    list.replaceChildren(); empty.hidden = values.length > 0;
    values.forEach((value, index) => {
      const row = textElement("li", "pipeline-string-list-item");
      const editor = document.createElement("input"); editor.type = "text"; editor.value = value;
      editor.setAttribute("aria-label", i18n.t("pipelineStringListItem", { field: title, index: index + 1 }));
      if (options.itemSchema.minLength !== undefined) editor.minLength = options.itemSchema.minLength;
      if (options.itemSchema.maxLength !== undefined) editor.maxLength = options.itemSchema.maxLength;
      const change = (): void => { const next = [...values]; next[index] = editor.value; update(next); };
      editor.addEventListener("input", change); editor.addEventListener("change", change);
      const remove = textElement("button", "button pipeline-string-list-remove", "×"); remove.type = "button";
      remove.setAttribute("aria-label", i18n.t("pipelineStringListRemove", { field: title, index: index + 1 }));
      remove.title = remove.getAttribute("aria-label")!;
      remove.addEventListener("click", () => {
        update(values.filter((_, item) => item !== index)); render();
        const editors = list.querySelectorAll<HTMLInputElement>("input");
        (editors[Math.min(index, editors.length - 1)] ?? input).focus();
      });
      row.append(editor, remove); list.append(row);
    });
    validity();
  };
  const append = (): void => {
    const next = [...values, input.value], error = options.validate(next);
    if (error) { validity(error); input.reportValidity(); return; }
    update(next); input.value = ""; render(); input.focus();
  };
  add.addEventListener("click", append);
  input.addEventListener("input", () => validity());
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); event.stopPropagation(); append(); }
  });
  addRow.append(input, add); element.append(list, empty, addRow, status); render();
  return { element, input };
}
