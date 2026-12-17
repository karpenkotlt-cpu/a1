import { afterEach, expect, it, vi } from "vitest";

import { connectCadPreferences, type CadApi } from "@/lib/cad-preferences";

afterEach(() => vi.unstubAllGlobals());

it.each([
  {
    name: "starts in Light when no theme has been saved",
    saved: null,
    expected: { theme: "light" },
  },
  {
    name: "restores the palette and contrast alongside obsolete preferences",
    saved: {
      theme: "gruvbox-light",
      accent: "#22c55e",
      nav: "obsolete",
      theme_options: { "retired-theme": { enabled: true }, "gruvbox-light": { contrast: "hard" } },
    },
    expected: {
      theme: "gruvbox-light",
      accent: "#22c55e",
      nav: "fusion",
      theme_options: { "gruvbox-light": { contrast: "hard" } },
    },
  },
])("$name", async ({ saved, expected }) => {
  vi.stubGlobal("window", { localStorage: { getItem: () => saved && JSON.stringify(saved) } });
  let preferences: Record<string, unknown> = {
    theme: "dark",
    theme_ids: ["dark", "light", "gruvbox-light"],
    accent: "",
    nav: "fusion",
    theme_options: {},
    apply_enabled: false,
  };
  const api: CadApi = {
    async request<T>(method: string, changes: Record<string, unknown> = {}) {
      expect(method).toBe("ui.prefs");
      const options = changes.theme_options;
      if (changes.nav === "obsolete" || (options && typeof options === "object" && "retired-theme" in options)) {
        throw new Error("Unsupported preference");
      }
      preferences = { ...preferences, ...changes };
      return preferences as T;
    },
  };
  const controller = new AbortController();
  try {
    await connectCadPreferences(api, new EventTarget() as Window, 1, controller.signal, vi.fn());
    expect(preferences).toMatchObject(expected);
  } finally {
    controller.abort();
  }
});
