const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api/v1";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Диагностика сбоев для UI (инцидент 2026-11-05: лежачий PG давал 500
 * на всех auth-эндпоинтах, а фронт писал «Ошибка компиляции SCAD»). */
export function isServerUnreachable(err: unknown): boolean {
  if (err instanceof ApiError) return err.status >= 500;
  // fetch падает TypeError'ом при обрыве сети/DNS; ApiError — нет
  return err instanceof TypeError;
}

export const SERVER_UNREACHABLE_MESSAGE =
  "Сервер недоступен (проверьте, что backend и база данных запущены) — повторите попытку позже";

interface RequestOptions {
  method?: string;
  body?: unknown;
  /** P1: отмена устаревшего запроса (debounce ползунков не штормит сеть). */
  signal?: AbortSignal;
}

export const UNAUTHORIZED_EVENT = "qcs:unauthorized";

/**
 * 401 от API (кроме /auth/*): протухший/невалидный JWT. Сообщаем приложению
 * событием — слушатель в StoreHydrator делает logout() и ведёт на /login.
 * Без этого просроченный токен в localStorage «застревает»: гварды проверяют
 * только наличие токена, страницы показывают "Invalid token".
 */
function notifyUnauthorized(path: string): void {
  if (typeof window === "undefined") return;
  // Логин при неверном пароле тоже даёт 401 — редирект зациклился бы.
  if (path.startsWith("/auth/")) return;
  window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

async function checkResponse(path: string, response: Response): Promise<void> {
  if (response.ok) return;
  if (response.status === 401) notifyUnauthorized(path);
  const payload: unknown = await response.json().catch(() => null);
  const detail = payload && typeof payload === "object" && "detail" in payload
    && typeof payload.detail === "string" ? payload.detail : `HTTP ${response.status}`;
  throw new ApiError(response.status, detail);
}

export async function apiBlob(
  path: string,
  token: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
  await checkResponse(path, response);
  return response.blob();
}

export async function apiDownload(path: string, token: string, filename: string): Promise<void> {
  downloadBlob(await apiBlob(path, token), filename);
}

export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export async function apiFetch<T>(
  path: string,
  token: string | null,
  options: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  // FormData (multipart, загрузка STL): Content-Type не задаём — boundary
  // проставит браузер; JSON.stringify превратил бы файл в "{}"
  const isFormData =
    typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body !== undefined && !isFormData) {
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET",
    headers,
    signal: options.signal,
    body:
      options.body === undefined
        ? undefined
        : isFormData
          ? (options.body as FormData)
          : JSON.stringify(options.body),
  });
  await checkResponse(path, response);
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}
