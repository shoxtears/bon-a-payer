/** Checks a JSON value against a schema of ``ui/openapi.json``; the subset that FastAPI writes. */

import { readFileSync } from "node:fs";
import { join } from "node:path";

type Schema = {
  $ref?: string;
  anyOf?: Schema[];
  oneOf?: Schema[];
  type?: string;
  enum?: unknown[];
  pattern?: string;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: boolean | Schema;
  items?: Schema;
};

const document: { components: { schemas: Record<string, Schema> } } = JSON.parse(
  readFileSync(join(import.meta.dirname, "../../openapi.json"), "utf8"),
);

function typeOf(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (Number.isInteger(value)) return "integer";
  return typeof value;
}

function problems(value: unknown, schema: Schema, at: string): string[] {
  if (schema.$ref) {
    const name = schema.$ref.split("/").at(-1) ?? "";
    const target = document.components.schemas[name];
    return target ? problems(value, target, at) : [`${at}: no schema ${name}`];
  }
  const choices = schema.anyOf ?? schema.oneOf;
  if (choices) {
    const tried = choices.map((choice) => problems(value, choice, at));
    return tried.some((found) => found.length === 0) ? [] : (tried[0] ?? []);
  }
  const found: string[] = [];
  const actual = typeOf(value);
  if (schema.type && schema.type !== actual && !(schema.type === "number" && actual === "integer")) {
    return [`${at}: ${actual} where ${schema.type} is expected`];
  }
  if (schema.enum && !schema.enum.includes(value)) found.push(`${at}: ${String(value)} is not listed`);
  if (schema.pattern && typeof value === "string" && !new RegExp(schema.pattern).test(value)) {
    found.push(`${at}: ${value} does not match ${schema.pattern}`);
  }
  if (Array.isArray(value) && schema.items) {
    const items = schema.items;
    value.forEach((item, i) => found.push(...problems(item, items, `${at}[${i}]`)));
  }
  if (actual === "object") {
    const object = value as Record<string, unknown>;
    for (const name of schema.required ?? []) {
      if (!(name in object)) found.push(`${at}.${name}: missing`);
    }
    for (const [name, item] of Object.entries(object)) {
      const property = schema.properties?.[name];
      if (property) found.push(...problems(item, property, `${at}.${name}`));
      else if (schema.additionalProperties === false) found.push(`${at}.${name}: not in the schema`);
      else if (typeof schema.additionalProperties === "object") {
        found.push(...problems(item, schema.additionalProperties, `${at}.${name}`));
      }
    }
  }
  return found;
}

export function mismatches(value: unknown, name: string): string[] {
  return problems(value, { $ref: `#/components/schemas/${name}` }, name);
}
