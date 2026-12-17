import { afterEach, expect, it, vi } from "vitest";

import {
  DEFAULT_EDITOR_VERSION,
  importFailureMessage,
  missingEditorMessage,
  resolveEditorVersion,
} from "@/lib/cad-editor";

// Список сборок ведёт скрипт установки, на диске их может стать меньше.
let listed = [DEFAULT_EDITOR_VERSION];
let onDisk = new Set([DEFAULT_EDITOR_VERSION]);
const fetchMock = vi.fn(async (url: string) => {
  if (url === "/cad-editor/editors.json") {
    return new Response(JSON.stringify({ installed: listed }), { status: 200 });
  }
  const version = /\/editor-runtime\/([^/]+)\/editor\.html$/.exec(url)?.[1];
  return onDisk.has(version ?? "") ? new Response(null, { status: 200 }) : new Response(null, { status: 404 });
});

async function setup(options: { listed?: string[]; onDisk?: string[]; broken?: boolean } = {}): Promise<void> {
  listed = options.listed ?? [DEFAULT_EDITOR_VERSION];
  onDisk = new Set(options.onDisk ?? [DEFAULT_EDITOR_VERSION]);
  vi.stubGlobal("fetch", options.broken
    ? vi.fn(async () => { throw new TypeError("network"); })
    : fetchMock);
}

const signal = () => new AbortController().signal;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it("opens a model in the web editor of the SolidCraft CLI that built it", async () => {
  await setup({ listed: ["0.51.2", "9.9.9"], onDisk: ["0.51.2", "9.9.9"] });
  expect(await resolveEditorVersion("9.9.9", signal())).toBe("9.9.9");
  expect(fetchMock).toHaveBeenLastCalledWith("/editor-runtime/9.9.9/editor.html", expect.objectContaining({ method: "HEAD" }));
});

it("falls back to the bundled editor when the matching build is missing", async () => {
  await setup({ listed: ["0.51.2", "9.9.9"] });
  expect(await resolveEditorVersion("9.9.9", signal())).toBe("0.51.2");
});

it("ignores a build the list names but that is gone from disk", async () => {
  await setup({ listed: ["0.51.2", "9.9.9"], onDisk: ["0.51.2"] });
  expect(await resolveEditorVersion("9.9.9", signal())).toBe("0.51.2");
});

it("uses any installed build when the bundled one is absent", async () => {
  await setup({ listed: ["9.9.9"], onDisk: ["9.9.9"] });
  expect(await resolveEditorVersion("0.63.0", signal())).toBe("9.9.9");
  expect(await resolveEditorVersion(null, signal())).toBe("9.9.9");
});

it("names the bundled editor when nothing is installed or nothing answers", async () => {
  await setup({ listed: [], onDisk: [] });
  expect(await resolveEditorVersion("9.9.9", signal())).toBe(DEFAULT_EDITOR_VERSION);
  await setup({ broken: true });
  expect(await resolveEditorVersion("9.9.9", signal())).toBe(DEFAULT_EDITOR_VERSION);
});

it("explains how to match the editor to the CLI when it refuses a newer format", () => {
  const error = new Error("this design was saved by a newer SolidCraft (format 96, this version reads up to 74)");
  expect(importFailureMessage(error, "9.9.9", "0.51.2")).toBe(
    "Веб-редактор SolidCraft 0.51.2 не открыл модель, собранную SolidCraft CLI 9.9.9."
    + " Установите веб-редактор той же версии из корня проекта: .\\backend\\scripts\\download_solidcraft_web.ps1."
    + "\nthis design was saved by a newer SolidCraft (format 96, this version reads up to 74)",
  );
});

it("keeps other import failures free of the version advice", () => {
  expect(importFailureMessage(new Error("sketch is not closed"), "9.9.9", "0.51.2")).toBe(
    "Веб-редактор SolidCraft 0.51.2 не открыл модель, собранную SolidCraft CLI 9.9.9.\nsketch is not closed",
  );
  expect(importFailureMessage("plain text", "", "0.51.2")).toContain("неизвестной версии");
});

it("names the command that installs a missing editor", () => {
  expect(missingEditorMessage()).toContain(".\\backend\\scripts\\download_solidcraft_web.ps1");
});
