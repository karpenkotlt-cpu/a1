import config from "../../cad-editor.json";

// Базовая сборка веб-редактора. Сборки ставит backend/scripts/download_solidcraft_web.ps1,
// он же ведёт список установленных — «Новая деталь» открывается в базовой из них.
export const DEFAULT_EDITOR_VERSION: string = config.version;

export function editorUrl(version: string): string {
  return `/editor-runtime/${encodeURIComponent(version)}/editor.html`;
}

async function installedEditors(signal: AbortSignal): Promise<string[]> {
  try {
    const response = await fetch("/cad-editor/editors.json", { signal, cache: "no-store" });
    if (!response.ok) return [];
    const list: unknown = (await response.json()).installed;
    return Array.isArray(list) ? list.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

async function editorInstalled(version: string, signal: AbortSignal): Promise<boolean> {
  try {
    return (await fetch(editorUrl(version), { method: "HEAD", signal })).ok;
  } catch {
    return false;
  }
}

// Документ, собранный SolidCraft CLI, надёжнее всего читает редактор той же версии.
// Сборки под версию CLI может не быть: тогда модель открывает базовый редактор,
// а нет и его — любая установленная сборка.
export async function resolveEditorVersion(
  cliVersion: string | null | undefined,
  signal: AbortSignal,
): Promise<string> {
  const candidates = [cliVersion, DEFAULT_EDITOR_VERSION, ...(await installedEditors(signal))];
  for (const version of new Set(candidates.filter((item): item is string => Boolean(item)))) {
    if (await editorInstalled(version, signal)) return version;
  }
  return DEFAULT_EDITOR_VERSION;
}

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  if (typeof error === "string") return error;
  if (error && typeof error === "object" && "message" in error) {
    return String(error.message);
  }
  return error ? JSON.stringify(error) : "";
}

// Так редактор отказывает на формат новее собственного.
const NEWER_FORMAT = /saved by a newer/i;

export function importFailureMessage(error: unknown, cliVersion: string, editorVersion: string): string {
  const cli = cliVersion || "неизвестной версии";
  const head = `Веб-редактор SolidCraft ${editorVersion} не открыл модель, собранную SolidCraft CLI ${cli}.`;
  const fix = NEWER_FORMAT.test(errorText(error)) && cliVersion
    ? " Установите веб-редактор той же версии из корня проекта: .\\backend\\scripts\\download_solidcraft_web.ps1."
    : "";
  return [head + fix, errorText(error)].filter(Boolean).join("\n");
}

export function missingEditorMessage(): string {
  return "Веб-редактор SolidCraft не установлен. Выполните из корня проекта: .\\backend\\scripts\\download_solidcraft_web.ps1";
}
