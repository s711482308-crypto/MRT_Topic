export interface ThemeEntry {
  id: string;
  labelKey: string;
  file: string;
}

export interface ThemeRegistry {
  default: string;
  themes: ThemeEntry[];
}

export interface ThemeDefinition {
  id: string;
  colorScheme: "light" | "dark";
  tokens: Record<string, string>;
}
