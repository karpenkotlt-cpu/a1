"use client";

import { Tooltip } from "@base-ui/react/tooltip";
import { ArrowLeft, Settings } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactElement, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { editorUrl, importFailureMessage, missingEditorMessage, resolveEditorVersion } from "@/lib/cad-editor";
import { connectCadPreferences, type CadApi } from "@/lib/cad-preferences";
import type { UploadedStlMeta } from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

import "./CadEditor.css";

const ALLOWED_ROLES = ["MANAGER", "TECHNOLOGIST", "ADMIN"];
const EDITOR_LOAD_TIMEOUT_MS = 45_000;
const MODEL_REBUILD_TIMEOUT_MS = 180_000;

interface CadExport {
  text: string;
  revision: number;
  dirty: boolean;
}

interface CadRevision {
  id: string;
  document: string;
  origin: "native" | "scad_parametric" | "scad_gear" | "scad_worm" | "scad_step" | "scad_solid" | "scad_simplified" | "scad_mesh" | "step";
  source_scad: string | null;
  version: string;
}

const SOURCE_LABELS: Record<CadRevision["origin"], { label: string; description: string } | null> = {
  native: null,
  scad_parametric: { label: "Параметры SCAD", description: "Размеры и зависимости перенесены из SCAD" },
  scad_gear: { label: "Параметрическое колесо", description: "Размеры и нативные операции SolidCraft, включая винтовой венец, отверстия и шпоночный паз" },
  scad_worm: { label: "Параметрический червяк", description: "Размеры, винтовые витки, фаски, канавки и пазы перенесены в операции SolidCraft" },
  scad_step: { label: "STEP из STL", description: "Грани построены по сетке STL. Для расчёта без CAD-правок используется исходный STL" },
  scad_solid: { label: "Многогранное тело", description: "Твёрдое тело из сетки STL. Можно добавлять операции" },
  scad_simplified: { label: "Упрощённое многогранное тело", description: "Редактируемая копия с допуском упрощения до 0,05 мм. Для расчёта без CAD-правок используется исходная сетка" },
  scad_mesh: { label: "Сетка SCAD", description: "Сетка для просмотра. Для вырезов требуется твёрдое тело" },
  step: { label: "Загруженный STEP", description: "Твёрдое тело из файла STEP. Можно добавлять операции; без правок расчёт идёт по исходной модели" },
};

function CadToolbarHint({ text, children }: { text: string; children: ReactElement }) {
  return (
    <Tooltip.Root>
      <Tooltip.Trigger render={children} />
      <Tooltip.Portal>
        <Tooltip.Positioner side="bottom" sideOffset={5} className="z-50">
          <Tooltip.Popup role="tooltip" className="cad-editor-toolbar-hint rounded-md px-2 py-1 text-xs">
            {text}
          </Tooltip.Popup>
        </Tooltip.Positioner>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}

function CadWorkspace({ token, userId, revisionId }: { token: string; userId: number; revisionId: string | null }) {
  const router = useRouter();
  const frame = useRef<HTMLIFrameElement>(null);
  const pending = useRef<AbortController | null>(null);
  const model = useRef<CadRevision | null>(null);
  // null, пока не выбрана сборка редактора: она зависит от версии CLI, собравшей модель.
  const [editorVersion, setEditorVersion] = useState<string | null>(null);
  const [editor, setEditor] = useState<{ api: CadApi; source: CadRevision | null } | null>(null);
  const [loadStatus, setLoadStatus] = useState("Загрузка модели…");
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [publishing, setPublishing] = useState(false);

  useEffect(() => () => pending.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    let timedOut = false;
    const timeout = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, EDITOR_LOAD_TIMEOUT_MS);
    const request = revisionId
      ? apiFetch<CadRevision>("/cad/revisions/" + encodeURIComponent(revisionId), token, { signal: controller.signal })
      : Promise.resolve(null);
    request
      .then(async (source) => {
        model.current = source;
        return resolveEditorVersion(source?.version, controller.signal);
      })
      .then((version) => {
        if (!controller.signal.aborted) setEditorVersion(version);
      })
      .catch((err) => {
        if (timedOut) {
          setLoadError("Загрузка версии CAD превысила время ожидания.");
        } else if (!controller.signal.aborted) {
          setLoadError(err instanceof Error ? err.message : "Не удалось загрузить версию CAD.");
        }
      });
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [revisionId, token]);

  useEffect(() => {
    if (editorVersion === null) return;
    const version = editorVersion;
    const controller = new AbortController();
    const { signal } = controller;
    let timeout: number | undefined;

    function fail(message: string) {
      setLoadError(message);
      controller.abort();
    }

    function startStage(status: string, timeoutMessage: string, duration = EDITOR_LOAD_TIMEOUT_MS) {
      window.clearTimeout(timeout);
      setLoadStatus(status);
      timeout = window.setTimeout(() => fail(timeoutMessage), duration);
    }

    async function loadModel(api: CadApi, context: Window) {
      try {
        startStage("Подготовка редактора…", "Подготовка редактора превысила время ожидания.");
        await connectCadPreferences(api, context, userId, signal, () => {
          setError("Браузер не смог сохранить настройки редактора.");
        });
        if (signal.aborted) return;

        const source = model.current;
        if (source) {
          startStage("Перестроение модели…", "Перестроение модели превысила время ожидания.", MODEL_REBUILD_TIMEOUT_MS);
          try {
            await api.request("document.import", { text: source.document });
          } catch (err) {
            throw new Error(importFailureMessage(err, source.version, version));
          }
        }
        if (!signal.aborted) setEditor({ api, source });
      } catch (err) {
        if (!signal.aborted) {
          fail(err instanceof Error ? err.message : "Не удалось открыть модель в редакторе.");
        }
      } finally {
        window.clearTimeout(timeout);
      }
    }

    startStage("Загрузка редактора…", "Веб-редактор не запустился за отведённое время.");
    const poll = window.setInterval(() => {
      const context = frame.current?.contentWindow as (Window & { solidcraft?: CadApi }) | null;
      const api = context?.solidcraft;
      if (!context || !api) return;
      window.clearInterval(poll);
      void loadModel(api, context);
    }, 100);
    signal.addEventListener("abort", () => {
      window.clearInterval(poll);
      window.clearTimeout(timeout);
    }, { once: true });
    fetch(editorUrl(version), { method: "HEAD", signal }).then((response) => {
      if (!signal.aborted && !response.ok) {
        fail(missingEditorMessage());
      }
    }).catch(() => {
      if (!signal.aborted) {
        fail("Не удалось загрузить редактор.");
      }
    });
    return () => controller.abort();
  }, [editorVersion, userId]);

  async function returnToConstructor() {
    if (pending.current) return;
    if (editor) {
      try {
        const document = await editor.api.request<CadExport>("document.export");
        if (document.dirty && !window.confirm("Вернуться без передачи изменений в расчёт?")) return;
      } catch {
        setError("Не удалось проверить изменения в редакторе.");
        return;
      }
    }
    router.push("/constructor");
  }

  async function openSettings() {
    if (!editor || pending.current) return;
    setError(null);
    try {
      const settings = await editor.api.request<{ dialog: string | null }>("ui.prefs");
      if (!settings.dialog) await editor.api.request("ui.prefs", { open: "general" });
      frame.current?.contentWindow?.focus();
    } catch {
      setError("Не удалось открыть настройки редактора.");
    }
  }

  async function publish() {
    if (!editor || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setPublishing(true);
    setError(null);
    try {
      const document = await editor.api.request<CadExport>("document.export");
      if (controller.signal.aborted) return;
      const draft = useConstructorStore.getState();
      const fromScad = editor.source?.source_scad != null
        && draft.mode !== "MODEL"
        && editor.source.source_scad === draft.scadCode;
      const fromCurrentModel = editor.source?.id != null
        && draft.mode === "MODEL"
        && editor.source.id === draft.modelStlId;
      const { stl_base64, ...meta } = await apiFetch<UploadedStlMeta & { stl_base64: string }>(
        "/cad/revisions",
        token,
        {
          method: "POST",
          body: {
            document: document.text,
            parent_id: editor.source?.id ?? null,
            route_declarations: fromCurrentModel ? draft.modelRouteDeclarations : undefined,
          },
          signal: controller.signal,
        },
      );
      if (controller.signal.aborted) return;
      try {
        await editor.api.request("document.saved", { revision: document.revision });
      } catch {
        setError("Модель изменилась во время сборки. Передайте текущую версию.");
        return;
      }
      if (controller.signal.aborted) return;
      const current = useConstructorStore.getState();
      const sameScad = fromScad && current.mode !== "MODEL" && current.scadCode === draft.scadCode;
      const sameModel = fromCurrentModel && current.mode === "MODEL" && current.modelStlId === draft.modelStlId;
      current.setModelStl(meta.stl_id, stl_base64, meta, {
        preserveStock: sameScad || sameModel,
        keepScad: sameScad && meta.source_unchanged === true,
        fromScad: sameScad,
        newPart: editor.source === null,
      });
      router.push("/constructor");
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error
          ? err.message
          : "Не удалось передать модель в расчёт.");
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setPublishing(false);
    }
  }

  const sourceLabel = editor?.source ? SOURCE_LABELS[editor.source.origin] : null;

  return (
    <main className="flex h-dvh min-h-0 flex-col bg-zinc-100">
      <header className="cad-editor-toolbar flex shrink-0 items-center border-b bg-background">
        <CadToolbarHint text="Вернуться в конструктор">
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="cad-editor-toolbar-icon h-8"
            aria-label="В конструктор"
            disabled={publishing}
            onClick={() => void returnToConstructor()}
          >
            <ArrowLeft aria-hidden="true" />
            <span className="cad-editor-toolbar-wide-label">В конструктор</span>
          </Button>
        </CadToolbarHint>
        <div className="cad-editor-toolbar-identity flex min-w-0 flex-1 items-center">
          <h1 className="shrink-0 whitespace-nowrap text-sm leading-none font-semibold">Редактор</h1>
          {sourceLabel && (
            <span title={sourceLabel.description} className="cad-editor-toolbar-source min-w-0 truncate border-l text-xs text-muted-foreground">
              <span aria-hidden="true">{sourceLabel.label}</span>
              <span className="cad-editor-toolbar-description">{sourceLabel.description}</span>
            </span>
          )}
        </div>
        <div className="cad-editor-toolbar-actions flex shrink-0 items-center">
          <CadToolbarHint text="Настройки редактора">
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="cad-editor-toolbar-icon h-8"
              aria-label="Настройки"
              aria-haspopup="dialog"
              disabled={!editor || publishing}
              onClick={() => void openSettings()}
            >
              <Settings aria-hidden="true" />
              <span className="cad-editor-toolbar-wide-label">Настройки</span>
            </Button>
          </CadToolbarHint>
          <Button
            type="button"
            size="sm"
            className="h-8"
            aria-label={publishing ? "Перестроение…" : "Передать в расчёт"}
            disabled={!editor || publishing}
            onClick={() => void publish()}
          >
            {publishing ? "Перестроение…" : (
              <>
                <span className="cad-editor-toolbar-short-transfer">В расчёт</span>
                <span className="cad-editor-toolbar-full-transfer">Передать в расчёт</span>
              </>
            )}
          </Button>
        </div>
      </header>
      {error && <p role="alert" className="whitespace-pre-wrap bg-red-50 px-4 py-2 text-sm text-red-700">{error}</p>}
      <div className="relative min-h-0 flex-1" aria-busy={(!editor && !loadError) || publishing}>
        {editorVersion !== null && (
          <iframe ref={frame} src={`${editorUrl(editorVersion)}?embed=editor`} title="Редактор" className="h-full w-full border-0" />
        )}
        {(!editor || publishing) && (
          <div className={`absolute inset-0 flex items-center justify-center p-6 text-center text-sm text-zinc-700 ${
            publishing ? "bg-white/90" : "bg-white"
          }`}>
            {loadError
              ? <p role="alert" className="text-red-700">{loadError}</p>
              : <p role="status">{publishing ? "Проверяем модель для расчёта…" : loadStatus}</p>}
          </div>
        )}
      </div>
    </main>
  );
}

export function CadEditor() {
  const router = useRouter();
  const revisionId = useSearchParams().get("revision");
  const token = useAuthStore((s) => s.token);
  const hydrated = useAuthStore((s) => s.hydrated);
  const user = useAuthStore((s) => s.user);
  const role = user?.role;

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      const next = revisionId ? "/constructor/cad?revision=" + encodeURIComponent(revisionId) : "/constructor/cad";
      router.replace("/login?next=" + encodeURIComponent(next));
    } else if (role && !ALLOWED_ROLES.includes(role)) {
      router.replace("/materials");
    }
  }, [hydrated, token, role, revisionId, router]);

  if (!hydrated || !token || !user || !ALLOWED_ROLES.includes(user.role)) return null;

  return <CadWorkspace key={`${user.id}/${revisionId ?? "new"}`} token={token} userId={user.id} revisionId={revisionId} />;
}
