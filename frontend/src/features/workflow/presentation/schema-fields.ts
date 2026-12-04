import type { JsonObject, JsonSchema, JsonValue } from "../domain/types";
import type { I18n } from "../../../shared/localization/i18n";
import { textElement } from "../../../shared/dom";
import { isObject, resolveSchema, schemaIssues } from "../domain/schema";
import type { AssetFieldMetadata, SchemaAssetContext } from "../domain/assets";
import { createAssetPicker } from "./asset-picker";
import { createStringList } from "./string-list";

let fieldId = 0;

function valueAt(config: JsonObject, path: string[]): JsonValue | undefined {
  let value: JsonValue | undefined = config;
  for (const name of path) value = isObject(value) ? value[name] : undefined;
  return value;
}
function withValue(config: JsonObject, path: string[], value: JsonValue | undefined): JsonObject {
  const next = structuredClone(config); let parent = next;
  for (const name of path.slice(0, -1)) { if (!isObject(parent[name])) parent[name] = {}; parent = parent[name] as JsonObject; }
  if (value === undefined) delete parent[path.at(-1)!]; else parent[path.at(-1)!] = value;
  return next;
}

function containsAsset(raw: JsonSchema, root: JsonSchema, seen = new Set<JsonSchema>()): boolean {
  if (seen.has(raw)) return false;
  const schema = resolveSchema(raw, root); seen.add(raw);
  if (schema.widget === "asset" || schema.widget === "model") return true;
  return [...Object.values(schema.properties ?? {}), ...(schema.anyOf ?? []), ...(schema.oneOf ?? []), ...(schema.allOf ?? [])]
    .some((child) => containsAsset(child, root, seen));
}

/** Pydantic JSON Schema controls ordinary config data, including nullable settings. */
export function schemaFields(rootSchema: JsonSchema, config: JsonObject, i18n: I18n,
  replace: (config: JsonObject, refreshInspector: boolean) => void, currentConfig: () => JsonObject,
  assetContext?: SchemaAssetContext): HTMLElement {
  const root = textElement("div", "pipeline-parameters");
  const json = document.createElement("textarea");
  const message = (value: JsonValue | undefined, schema: JsonSchema, path: string[], required: boolean): string => {
    const issue = schemaIssues(value, schema, rootSchema, path.join("."), required)[0];
    return issue ? i18n.t(issue.key, { path: issue.path, limit: issue.limit ?? "" }) : "";
  };
  const commit = (path: string[], value: JsonValue | undefined, refresh = false): void => {
    if (assetContext && !assetContext.isCurrent()) return;
    replace(withValue(currentConfig(), path, value), refresh);
    if (root.ownerDocument.activeElement !== json) { json.value = JSON.stringify(currentConfig(), null, 2); json.setCustomValidity(""); }
  };
  function render(raw: JsonSchema, path: string[], required: boolean, depth = 0): HTMLElement {
    const resolved = resolveSchema(raw, rootSchema), value = valueAt(config, path);
    const alternatives = resolved.anyOf ?? resolved.oneOf;
    const nonNull = alternatives?.map((entry) => resolveSchema(entry, rootSchema)).filter((entry) => entry.type !== "null");
    const nullable = alternatives?.some((entry) => resolveSchema(entry, rootSchema).type === "null") || (Array.isArray(resolved.type) && resolved.type.includes("null"));
    const schema = nonNull?.length === 1 ? { ...resolved, ...nonNull[0], anyOf: undefined, oneOf: undefined }
      : Array.isArray(resolved.type) && resolved.type.filter((type) => type !== "null").length === 1 ? { ...resolved, type: resolved.type.find((type) => type !== "null") } : resolved;
    const titleKey = raw.title_key ?? resolved.title_key;
    const title = titleKey && i18n.has(titleKey) ? i18n.t(titleKey) : raw.title ?? resolved.title ?? path.at(-1) ?? i18n.t("pipelineParameters");
    const descriptionKey = raw.description_key ?? resolved.description_key;
    const description = typeof descriptionKey === "string" && i18n.has(descriptionKey) ? i18n.t(descriptionKey) : schema.description;
    const wrapper = textElement("div", "pipeline-schema-field");
    const content = textElement("div", "pipeline-schema-content");
    if (nullable) {
      const label = textElement("label", "pipeline-null-setting");
      const checkbox = document.createElement("input"); checkbox.type = "checkbox"; checkbox.checked = value === null;
      checkbox.setAttribute("aria-label", i18n.t("schemaUseNullFor", { field: title }));
      checkbox.addEventListener("change", () => commit(path, checkbox.checked ? null : undefined, true));
      label.append(checkbox, textElement("span", "", i18n.t("schemaUseNullFor", { field: title }))); wrapper.append(label);
      content.hidden = checkbox.checked;
    }
    const known = schema.properties;
    if ((schema.type === "object" || known) && known && depth < 8) {
      const group = document.createElement("details"); group.className = "pipeline-schema-object";
      group.dataset.schemaPath = JSON.stringify(path);
      group.open = containsAsset(raw, rootSchema) || schemaIssues(value, raw, rootSchema, path.join("."), required).length > 0;
      group.append(textElement("summary", "", title));
      if (description) group.append(textElement("p", "pipeline-field-help", description));
      group.addEventListener("invalid", () => { group.open = true; }, true);
      for (const [name, property] of Object.entries(known)) group.append(render(property, [...path, name], schema.required?.includes(name) ?? false, depth + 1));
      content.append(group);
    } else {
      const widget = schema.widget ?? raw.widget;
      const metadata: AssetFieldMetadata | null = widget === "asset" || widget === "model" ? {
        widget,
        asset_kind: ["model", "config", "labels"].includes(String(schema.asset_kind)) ? schema.asset_kind as AssetFieldMetadata["asset_kind"] : undefined,
        extensions: Array.isArray(schema.extensions) ? schema.extensions.filter((entry): entry is string => typeof entry === "string") : undefined,
      } : null;
      const field = textElement("div", "pipeline-field");
      const heading = textElement("span", "pipeline-field-title");
      heading.title = Array.isArray(schema.type) ? schema.type.join(" | ") : schema.type ?? "JSON";
      const label = textElement("label", ""); label.append(textElement("strong", "", title));
      heading.append(label); field.append(heading);
      let control: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
      let stringList = false;
      const enumeration = schema.enum ?? (Object.prototype.hasOwnProperty.call(schema, "const") ? [schema.const!] : null);
      const itemSchema = schema.items ? resolveSchema(schema.items, rootSchema) : null;
      if (metadata) {
        if (assetContext && !(nullable && value === null)) {
          const picker = createAssetPicker({
            nodeKind: assetContext.nodeKind, fieldPath: path, metadata, label: title, required,
            value: typeof value === "string" || value === null ? value : undefined,
            t: (key, values) => i18n.t(key, values), isCurrent: assetContext.isCurrent,
            currentValue: () => { const next = valueAt(currentConfig(), path); return typeof next === "string" || next === null ? next : undefined; },
            validate: (next) => message(next, raw, path, required),
            onChange: (next) => commit(path, next),
          });
          control = picker.select; field.append(picker.element); assetContext.registerDisposer(picker.dispose);
        } else {
          const select = document.createElement("select"); select.disabled = true;
          const current = textElement("option", "", typeof value === "string" ? value : i18n.t("assetFieldUnavailable")); current.value = typeof value === "string" ? value : ""; select.append(current);
          field.append(select); control = select;
        }
      } else if (enumeration) {
        const select = document.createElement("select");
        const blank = textElement("option", "", i18n.t("pipelineDefaultValue")); blank.value = ""; select.append(blank);
        const enumLabels = (schema["x-option-title-keys"] ?? schema.enum_labels) as Record<string, string> | undefined;
        for (const entry of enumeration) {
          const key = enumLabels?.[String(entry)];
          const caption = key && i18n.has(key) ? i18n.t(key) : typeof entry === "boolean" ? i18n.t(entry ? "schemaBooleanTrue" : "schemaBooleanFalse") : typeof entry === "string" ? entry : JSON.stringify(entry);
          const option = textElement("option", "", caption); option.value = JSON.stringify(entry); select.append(option);
        }
        select.value = value === undefined ? "" : JSON.stringify(value);
        const update = (): void => { const parsed = select.value ? JSON.parse(select.value) as JsonValue : undefined; select.setCustomValidity(message(parsed, raw, path, required)); if (select.validity.valid) commit(path, parsed); };
        select.addEventListener("input", update); select.addEventListener("change", update); control = select;
      } else if (schema.type === "array" && itemSchema?.type === "string" && !itemSchema.enum
          && !Object.prototype.hasOwnProperty.call(itemSchema, "const") && !itemSchema.anyOf && !itemSchema.oneOf
          && (value === undefined || value === null || Array.isArray(value) && value.every((entry) => typeof entry === "string"))) {
        const editor = createStringList({ value: value as string[] | null | undefined, itemSchema, title, i18n,
          validate: (next) => message(next, raw, path, required), change: (next) => commit(path, next) });
        control = editor.input; stringList = true; field.append(editor.element);
      } else if (schema.type === "boolean") {
        const select = document.createElement("select");
        for (const [entry, label] of [["", i18n.t("pipelineDefaultValue")], ["true", i18n.t("schemaBooleanTrue")], ["false", i18n.t("schemaBooleanFalse")]]) { const option = textElement("option", "", label); option.value = entry; select.append(option); }
        select.value = typeof value === "boolean" ? String(value) : "";
        const update = (): void => { const parsed = select.value === "" ? undefined : select.value === "true"; select.setCustomValidity(message(parsed, raw, path, required)); if (select.validity.valid) commit(path, parsed); };
        select.addEventListener("input", update); select.addEventListener("change", update); control = select;
      } else if (["string", "number", "integer"].includes(String(schema.type)) && !alternatives?.some((item) => item.type !== "null" && item.type !== schema.type)) {
        const input = document.createElement("input"); const number = schema.type !== "string";
        input.type = number ? "number" : "text"; input.value = value === undefined || value === null ? "" : String(value);
        input.placeholder = schema.default === undefined || schema.default === null ? "" : String(schema.default);
        if (number) { input.step = schema.type === "integer" ? "1" : "any"; if (schema.minimum !== undefined) input.min = String(schema.minimum); if (schema.maximum !== undefined) input.max = String(schema.maximum); }
        else { if (schema.minLength !== undefined) input.minLength = schema.minLength; if (schema.maxLength !== undefined) input.maxLength = schema.maxLength; }
        const update = (report: boolean): void => {
          input.setCustomValidity("");
          if (!input.validity.valid) { if (report) input.reportValidity(); return; }
          const parsed = number ? input.value === "" ? undefined : Number(input.value) : input.value;
          const error = message(parsed, raw, path, required); input.setCustomValidity(error);
          if (!error) commit(path, parsed); else if (report) input.reportValidity();
        };
        input.addEventListener("input", () => update(false)); input.addEventListener("change", () => update(true)); control = input;
      } else {
        const input = document.createElement("textarea"); input.rows = 3;
        input.value = value === undefined || value === null && nullable ? "" : JSON.stringify(value, null, 2);
        input.placeholder = schema.default === undefined ? "JSON" : JSON.stringify(schema.default);
        const update = (report: boolean): void => {
          try {
            const parsed = input.value.trim() ? JSON.parse(input.value) as JsonValue : undefined;
            const error = message(parsed, raw, path, required); input.setCustomValidity(error);
            if (!error) commit(path, parsed); else if (report) input.reportValidity();
          } catch { input.setCustomValidity(i18n.t("pipelineInvalidJson")); if (report) input.reportValidity(); }
        };
        input.addEventListener("input", () => update(false)); input.addEventListener("change", () => update(true)); control = input;
      }
      control.required = required && !stringList; control.setAttribute("aria-label", title);
      if (!control.id) control.id = `pipeline-config-field-${++fieldId}`;
      label.htmlFor = control.id;
      if (description) {
        const help = textElement("p", "pipeline-field-help", description); help.id = `${control.id}-help`;
        control.setAttribute("aria-describedby", help.id); field.append(help);
      }
      if (!metadata) {
        if (!stringList) field.append(control);
        const reset = textElement("button", "pipeline-clear-parameter pipeline-reset-icon", "↺"); reset.type = "button"; reset.disabled = value === undefined;
        reset.setAttribute("aria-label", i18n.t("pipelineUnsetNamedParameter", { name: title })); reset.title = i18n.t("pipelineUnsetNamedParameter", { name: title });
        reset.addEventListener("click", () => { commit(path, undefined, stringList); control.value = ""; control.setCustomValidity(""); reset.disabled = true; });
        const updateReset = (): void => { reset.disabled = valueAt(currentConfig(), path) === undefined; };
        control.addEventListener("input", updateReset); field.addEventListener("change", updateReset); heading.append(reset);
      }
      content.append(field);
    }
    if (nullable && value === null) for (const control of content.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement | HTMLButtonElement>("input,select,textarea,button")) control.disabled = true;
    wrapper.append(content); return wrapper;
  }
  const properties = resolveSchema(rootSchema, rootSchema).properties ?? {};
  const entries = Object.entries(properties);
  const assets = entries.filter(([, property]) => containsAsset(property, rootSchema));
  const parameters = entries.filter(([, property]) => !containsAsset(property, rootSchema));
  const renderProperty = ([name, property]: [string, JsonSchema]): HTMLElement => render(property, [name], rootSchema.required?.includes(name) ?? false);
  if (assets.length && parameters.length) {
    for (const entry of assets) root.append(renderProperty(entry));
    const extra = document.createElement("details"); extra.className = "pipeline-extra-parameters";
    extra.open = parameters.some(([name, property]) => schemaIssues(config[name], property, rootSchema, name, rootSchema.required?.includes(name) ?? false).length > 0);
    extra.append(textElement("summary", "", i18n.t("pipelineAdvancedParameters")));
    for (const entry of parameters) extra.append(renderProperty(entry));
    // Native invalid events do not bubble; expand before validity reporting
    // attempts to focus a control inside the collapsed parameter group.
    extra.addEventListener("invalid", () => { extra.open = true; }, true);
    root.append(extra);
  } else {
    for (const entry of entries) root.append(renderProperty(entry));
  }
  if (!Object.keys(properties).length) root.append(textElement("p", "pipeline-muted", i18n.t("pipelineNoParameters")));
  const advanced = document.createElement("details"); advanced.className = "pipeline-options-json"; advanced.append(textElement("summary", "", i18n.t("pipelineAllOptions")));
  json.rows = 8; json.value = JSON.stringify(config, null, 2); json.setAttribute("aria-label", i18n.t("pipelineAllOptions"));
  advanced.addEventListener("toggle", () => { if (advanced.open && root.ownerDocument.activeElement !== json) { json.value = JSON.stringify(currentConfig(), null, 2); json.setCustomValidity(""); } });
  const updateAll = (report: boolean): void => {
    if (assetContext && !assetContext.isCurrent()) return;
    try {
      const next = JSON.parse(json.value) as JsonValue;
      if (!isObject(next)) throw new Error("object_required");
      const error = message(next, rootSchema, [], true); json.setCustomValidity(error);
      if (!error) replace(next, report); else if (report) json.reportValidity();
    } catch { json.setCustomValidity(i18n.t("pipelineInvalidJson")); if (report) json.reportValidity(); }
  };
  json.addEventListener("input", () => updateAll(false)); json.addEventListener("change", () => updateAll(true)); advanced.append(json); root.append(advanced);
  return root;
}
