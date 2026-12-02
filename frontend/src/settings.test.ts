import { beforeEach, describe, expect, it } from "vitest";
import { DEFAULT_SETTINGS, loadSettings, saveSettings } from "./settings";

describe("workbench preferences", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("uses documented defaults when no preferences are stored", () => {
    expect(loadSettings()).toEqual({ settings: DEFAULT_SETTINGS, error: null });
  });

  it("reports invalid stored JSON rather than hiding the storage failure", () => {
    window.localStorage.setItem("devrelayx.workbench.settings.v1", "{");

    const result = loadSettings();

    expect(result.settings).toEqual(DEFAULT_SETTINGS);
    expect(result.error).toBeTruthy();
  });

  it("stores only the declared non-secret preferences", () => {
    const result = saveSettings({ ...DEFAULT_SETTINGS, model: "qwen2.5-coder:3b" });
    const stored = JSON.parse(window.localStorage.getItem("devrelayx.workbench.settings.v1") ?? "{}");

    expect(result.error).toBeNull();
    expect(Object.keys(stored).sort()).toEqual(Object.keys(DEFAULT_SETTINGS).sort());
    expect(loadSettings().settings.model).toBe("qwen2.5-coder:3b");
  });
});
