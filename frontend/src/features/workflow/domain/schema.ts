import type { JsonSchema, JsonValue, SchemaIssue } from "./types";

export function isObject(value: unknown): value is { [key: string]: JsonValue } { return typeof value === "object" && value !== null && !Array.isArray(value); }

export function resolveSchema(schema: JsonSchema, root: JsonSchema, seen = new Set<string>()): JsonSchema {
  if (!schema.$ref || !schema.$ref.startsWith("#/")) return schema;
  if (seen.has(schema.$ref)) return {};
  let resolved: unknown = root;
  for (const part of schema.$ref.slice(2).split("/")) {
    if (!resolved || typeof resolved !== "object") return schema;
    resolved = (resolved as Record<string, unknown>)[part.replace(/~1/g, "/").replace(/~0/g, "~")];
  }
  return resolved && typeof resolved === "object" ? { ...resolveSchema(resolved as JsonSchema, root, new Set([...seen, schema.$ref])), ...Object.fromEntries(Object.entries(schema).filter(([key]) => key !== "$ref")) } : schema;
}

export function schemaIssues(value: JsonValue | undefined, raw: JsonSchema, root = raw, path = "config", required = true): SchemaIssue[] {
  const schema = resolveSchema(raw, root);
  const issue = (key: string, limit?: number): SchemaIssue[] => [{ key, path, limit }];
  if (value === undefined) return required ? issue("schemaRequired") : [];
  if (schema.allOf) return schema.allOf.flatMap((item) => schemaIssues(value, item, root, path));
  const alternatives = schema.anyOf ?? schema.oneOf;
  if (alternatives) {
    const accepted = alternatives.filter((item) => schemaIssues(value, item, root, path).length === 0).length;
    return (schema.oneOf ? accepted === 1 : accepted > 0) ? [] : issue("schemaInvalidType");
  }
  if (schema.enum && !schema.enum.some((entry) => JSON.stringify(entry) === JSON.stringify(value))) return issue("schemaInvalidEnum");
  if (Object.prototype.hasOwnProperty.call(schema, "const") && JSON.stringify(value) !== JSON.stringify(schema.const)) return issue("schemaInvalidEnum");
  const types = Array.isArray(schema.type) ? schema.type : schema.type ? [schema.type] : [];
  const matches = (type: string): boolean => type === "null" ? value === null : type === "array" ? Array.isArray(value)
    : type === "object" ? isObject(value) : type === "integer" ? typeof value === "number" && Number.isInteger(value)
      : type === "number" ? typeof value === "number" && Number.isFinite(value) : typeof value === type;
  if (types.length && !types.some(matches)) return issue("schemaInvalidType");
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return issue("schemaInvalidType");
    if (schema.minimum !== undefined && value < schema.minimum) return issue("schemaMinimum", schema.minimum);
    if (schema.maximum !== undefined && value > schema.maximum) return issue("schemaMaximum", schema.maximum);
    if (schema.exclusiveMinimum !== undefined && value <= schema.exclusiveMinimum) return issue("schemaExclusiveMinimum", schema.exclusiveMinimum);
    if (schema.exclusiveMaximum !== undefined && value >= schema.exclusiveMaximum) return issue("schemaExclusiveMaximum", schema.exclusiveMaximum);
    if (schema.multipleOf && Math.abs(value / schema.multipleOf - Math.round(value / schema.multipleOf)) > 1e-8) return issue("schemaMultipleOf", schema.multipleOf);
  }
  if (typeof value === "string") {
    if (schema.minLength !== undefined && value.length < schema.minLength) return issue("schemaMinLength", schema.minLength);
    if (schema.maxLength !== undefined && value.length > schema.maxLength) return issue("schemaMaxLength", schema.maxLength);
    if (schema.pattern) { try { if (!new RegExp(schema.pattern).test(value)) return issue("schemaPattern"); } catch { /* Backend validates unsupported patterns. */ } }
  }
  if (Array.isArray(value)) {
    if (schema.minItems !== undefined && value.length < schema.minItems) return issue("schemaMinItems", schema.minItems);
    if (schema.maxItems !== undefined && value.length > schema.maxItems) return issue("schemaMaxItems", schema.maxItems);
    return schema.items ? value.flatMap((entry, index) => schemaIssues(entry, schema.items!, root, `${path}[${index}]`)) : [];
  }
  if (isObject(value)) {
    const result: SchemaIssue[] = [];
    for (const [name, property] of Object.entries(schema.properties ?? {})) result.push(...schemaIssues(value[name], property, root, `${path}.${name}`, schema.required?.includes(name) ?? false));
    for (const name of schema.required ?? []) if (!(name in value) && !schema.properties?.[name]) result.push({ key: "schemaRequired", path: `${path}.${name}` });
    for (const [name, entry] of Object.entries(value)) {
      if (schema.properties?.[name]) continue;
      if (schema.additionalProperties === false) result.push({ key: "schemaUnknownField", path: `${path}.${name}` });
      else if (schema.additionalProperties && typeof schema.additionalProperties === "object") result.push(...schemaIssues(entry, schema.additionalProperties, root, `${path}.${name}`));
    }
    return result;
  }
  return [];
}
