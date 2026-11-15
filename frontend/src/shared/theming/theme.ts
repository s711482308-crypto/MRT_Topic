import bundledRegistry from "../../../../assets/frontend/themes/index.json";
import bundledLight from "../../../../assets/frontend/themes/light.json";
import bundledDark from "../../../../assets/frontend/themes/dark.json";
import type { ThemeDefinition, ThemeEntry, ThemeRegistry } from "../types/theme";

const expectedTokens = Object.keys(bundledLight.tokens).sort();
const bundledThemes: Record<string, unknown> = { light: bundledLight, dark: bundledDark };

function validColor(value: unknown): value is string {
  if (typeof value !== "string") return false;
  if (/^#(?:[\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/i.test(value)) return true;
  const match = value.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i);
  if (!match) return false;
  const channels = match.slice(1, 4).map(Number);
  return channels.every((channel) => Number.isFinite(channel) && channel >= 0 && channel <= 255)
    && (match[4] === undefined || (Number.isFinite(Number(match[4])) && Number(match[4]) >= 0 && Number(match[4]) <= 1));
}

function themeDefinition(value: unknown, id: string): ThemeDefinition | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<ThemeDefinition>;
  if (candidate.id !== id || !["light", "dark"].includes(candidate.colorScheme ?? "")
      || !candidate.tokens || typeof candidate.tokens !== "object" || Array.isArray(candidate.tokens)) return null;
  const keys = Object.keys(candidate.tokens).sort();
  if (keys.length !== expectedTokens.length || keys.some((key, index) => key !== expectedTokens[index])
      || !Object.values(candidate.tokens).every(validColor)) return null;
  return candidate as ThemeDefinition;
}

function themeRegistry(value: unknown): ThemeRegistry | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<ThemeRegistry>;
  if (typeof candidate.default !== "string" || !Array.isArray(candidate.themes) || !candidate.themes.length) return null;
  const ids = new Set<string>();
  for (const entry of candidate.themes) {
    if (!entry || typeof entry !== "object" || typeof entry.id !== "string" || !/^[a-z][a-z\d-]*$/.test(entry.id)
        || typeof entry.labelKey !== "string" || !entry.labelKey.trim()
        || typeof entry.file !== "string" || !/^[a-z][a-z\d-]*\.json$/.test(entry.file)
        || ids.has(entry.id)) return null;
    ids.add(entry.id);
  }
  return ids.has(candidate.default) ? candidate as ThemeRegistry : null;
}

async function themeResource(file: string): Promise<unknown> {
  const response = await fetch(`/assets/frontend/themes/${file}`, { signal: AbortSignal.timeout(3000) });
  if (!response.ok) throw new Error(`Theme resource ${file}: ${response.status}`);
  return response.json();
}

export class ThemeManager {
  private activeRegistry = themeRegistry(bundledRegistry)!;
  private activeId = this.activeRegistry.default;
  private revision = 0;

  get themes(): readonly ThemeEntry[] { return this.activeRegistry.themes; }
  get current(): string { return this.activeId; }

  async initialize(root: HTMLElement): Promise<void> {
    let preferred: string | undefined;
    try { preferred = localStorage.getItem("mrt.theme") ?? undefined; } catch {}
    const initialId = preferred && Object.hasOwn(bundledThemes, preferred) ? preferred : bundledRegistry.default;
    this.commit(root, themeDefinition(bundledThemes[initialId], initialId)!);
    try { this.activeRegistry = themeRegistry(await themeResource("index.json")) ?? this.activeRegistry; }
    catch {}
    await this.apply(root, preferred);
  }

  async apply(root: HTMLElement, id = this.activeRegistry.default): Promise<void> {
    const revision = ++this.revision;
    const entry = this.themes.find((theme) => theme.id === id)
      ?? this.themes.find((theme) => theme.id === this.activeRegistry.default)!;
    let definition: ThemeDefinition | null = null;
    try { definition = themeDefinition(await themeResource(entry.file), entry.id); }
    catch {}
    definition ??= themeDefinition(bundledThemes[entry.id], entry.id);
    definition ??= themeDefinition(bundledLight, bundledLight.id)!;
    if (revision !== this.revision) return;
    this.commit(root, definition);
  }

  private commit(root: HTMLElement, definition: ThemeDefinition): void {
    for (const [name, value] of Object.entries(definition.tokens)) root.style.setProperty(`--${name}`, value);
    root.style.colorScheme = definition.colorScheme;
    root.dataset.theme = definition.id;
    this.activeId = definition.id;
    try { localStorage.setItem("mrt.theme", this.activeId); } catch {}
  }
}
