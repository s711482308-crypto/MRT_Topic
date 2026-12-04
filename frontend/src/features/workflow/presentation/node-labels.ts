import type { I18n } from "../../../shared/localization/i18n";
import type { NodeDescriptor } from "../domain/types";

/** Catalog text follows the same package-locale fallback in every editor view. */
export function nodeTitle(descriptor: NodeDescriptor | undefined, i18n: I18n, fallback = ""): string {
  return descriptor?.title_key && i18n.has(descriptor.title_key)
    ? i18n.t(descriptor.title_key) : descriptor?.title ?? fallback;
}

export function nodeCategory(descriptor: NodeDescriptor, i18n: I18n): string {
  return descriptor.category_key && i18n.has(descriptor.category_key)
    ? i18n.t(descriptor.category_key) : descriptor.category;
}
