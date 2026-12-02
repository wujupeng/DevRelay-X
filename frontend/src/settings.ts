export type ThemePreference = "system" | "dark" | "light";
export type Language = "zh-CN" | "en-US";

export interface AppSettings {
  theme: ThemePreference;
  language: Language;
  backendUrl: string;
  model: string;
  defaultWorkspace: string;
  editorFontSize: number;
  logLevel: "error" | "warning" | "info" | "debug";
  terminalShell: string;
}

export const DEFAULT_SETTINGS: AppSettings = {
  theme: "dark",
  language: "zh-CN",
  backendUrl: "http://127.0.0.1:8000",
  model: "",
  defaultWorkspace: "",
  editorFontSize: 14,
  logLevel: "info",
  terminalShell: "",
};

const STORAGE_KEY = "devrelayx.workbench.settings.v1";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function decodeSettings(value: unknown): AppSettings {
  if (!isRecord(value)) return DEFAULT_SETTINGS;

  return {
    theme: value.theme === "light" || value.theme === "system" ? value.theme : DEFAULT_SETTINGS.theme,
    language: value.language === "en-US" ? "en-US" : DEFAULT_SETTINGS.language,
    backendUrl: typeof value.backendUrl === "string" ? value.backendUrl : DEFAULT_SETTINGS.backendUrl,
    model: typeof value.model === "string" ? value.model : DEFAULT_SETTINGS.model,
    defaultWorkspace:
      typeof value.defaultWorkspace === "string" ? value.defaultWorkspace : DEFAULT_SETTINGS.defaultWorkspace,
    editorFontSize:
      typeof value.editorFontSize === "number" && Number.isInteger(value.editorFontSize)
        ? Math.min(32, Math.max(10, value.editorFontSize))
        : DEFAULT_SETTINGS.editorFontSize,
    logLevel:
      value.logLevel === "error" || value.logLevel === "warning" || value.logLevel === "debug"
        ? value.logLevel
        : DEFAULT_SETTINGS.logLevel,
    terminalShell: typeof value.terminalShell === "string" ? value.terminalShell : DEFAULT_SETTINGS.terminalShell,
  };
}

export function loadSettings(storage?: Storage): { settings: AppSettings; error: string | null } {
  try {
    const target = storage ?? window.localStorage;
    const raw = target.getItem(STORAGE_KEY);
    if (raw === null) return { settings: DEFAULT_SETTINGS, error: null };
    return { settings: decodeSettings(JSON.parse(raw) as unknown), error: null };
  } catch (error) {
    return {
      settings: DEFAULT_SETTINGS,
      error: error instanceof Error ? error.message : "Local storage unavailable",
    };
  }
}

export function saveSettings(
  settings: AppSettings,
  storage?: Storage,
): { error: string | null } {
  try {
    const target = storage ?? window.localStorage;
    target.setItem(STORAGE_KEY, JSON.stringify(settings));
    return { error: null };
  } catch (error) {
    return { error: error instanceof Error ? error.message : "Local storage unavailable" };
  }
}
