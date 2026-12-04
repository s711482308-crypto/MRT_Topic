import type { Locale, Messages } from "../types/ui";
import zhTW from "../../../../assets/frontend/i18n/zh-TW.json";
import en from "../../../../assets/frontend/i18n/en.json";

export class I18n {
  private messages: Messages = {};
  private nodeLocales: Record<string, Messages> = {};
  locale: Locale = "zh-TW";

  async load(locale: Locale): Promise<void> {
    // Runtime and offline messages share the same asset files.
    try {
      const response = await fetch(`/assets/frontend/i18n/${locale}.json`, { signal: AbortSignal.timeout(3000) });
      if (!response.ok) throw new Error(`Locale ${locale}: ${response.status}`);
      this.messages = await response.json() as Messages;
    } catch { this.messages = locale === "en" ? en : zhTW; }
    this.locale = locale;
    document.documentElement.lang = locale === "zh-TW" ? "zh-Hant" : "en";
    document.title = this.t("pageTitle");
    try { localStorage.setItem("mrt.locale", locale); } catch { /* Storage may be disabled. */ }
  }

  t(key: string, values: Record<string, string | number> = {}): string {
    const message = this.messages[key] ?? this.nodeLocales[this.locale]?.[key] ?? key;
    return message.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name] ?? ""));
  }

  has(key: string): boolean { return key in this.messages || key in (this.nodeLocales[this.locale] ?? {}); }

  /** Node packages own their messages; each catalog reload replaces the snapshot. */
  setNodeCatalog(catalog: readonly { locales?: Record<string, Messages> }[]): void {
    this.nodeLocales = {};
    for (const descriptor of catalog) {
      for (const [locale, messages] of Object.entries(descriptor.locales ?? {})) {
        Object.assign(this.nodeLocales[locale] ??= {}, messages);
      }
    }
  }

  apply(root: HTMLElement): void {
    root.querySelectorAll<HTMLElement>("[data-i18n]").forEach((element) => {
      element.textContent = this.t(element.dataset.i18n!);
    });
    root.querySelectorAll<HTMLElement>("[data-i18n-aria]").forEach((element) => {
      element.setAttribute("aria-label", this.t(element.dataset.i18nAria!));
    });
    root.querySelectorAll<HTMLInputElement>("[data-i18n-placeholder]").forEach((element) => {
      element.placeholder = this.t(element.dataset.i18nPlaceholder!);
    });
  }
}

export function savedLocale(): Locale {
  try { return localStorage.getItem("mrt.locale") === "en" ? "en" : "zh-TW"; } catch { return "zh-TW"; }
}
