"use client";

import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { StockControls } from "@/components/constructor/StockControls";
import { ApiError, apiFetch } from "@/lib/api";
import {
  extractCentralBore,
  extractScadFeatures,
  type ScadExtraction,
} from "@/lib/scadFeatureExtractor";
import {
  extractCustomizerParams,
  updateScadVariable,
} from "@/lib/scadCustomizer";
import { useAuthStore } from "@/stores/auth";
import { selectActiveRouteFeature, useConstructorStore } from "@/stores/constructor";

/** Сводка распознанного (Ф2.3): «N отв. Ø…×… · M паз/карм. · K фасок». */
function recognizedSummary(extraction: ScadExtraction): string {
  const parts: string[] = [];
  const holes = [...extraction.tagged, ...extraction.heuristic];
  if (holes.length > 0) {
    const first = holes[0]!;
    parts.push(
      `${holes.length} отв. (Ø${Math.round(first.diameter)}×${Math.round(first.depth)}…)`,
    );
  }
  if (extraction.pockets.length > 0) {
    const first = extraction.pockets[0]!;
    parts.push(
      `${extraction.pockets.length} паз/карм. (${first.length}×${first.width}×${first.depth}…)`,
    );
  }
  if (extraction.chamfers.length > 0) {
    parts.push(`фасок: ${extraction.chamfers.length}`);
  }
  if (parts.length === 0) {
    return "— переходы не найдены (только базовая геометрия)";
  }
  return parts.join(" · ");
}

/**
 * Параметры и редактирование кода модели OpenSCAD.
 *
 * Распознанные фичи (@feature-теги и эвристика difference) применяются
 * автоматически («правки.md», Блок 2.1) — прямо во вьюпорте; баннер
 * подтверждения удалён.
 *
 * Блок 3.3 «двусторонняя подсветка»: hover/выбор операции или фичи
 * подсвечивает источник — группу ползунка (переменная) или строку кода.
 */
export function ScadPanel({ showAllowance }: { showAllowance: boolean }) {
  const router = useRouter();
  const token = useAuthStore((s) => s.token);
  const mode = useConstructorStore((s) => s.mode);
  const setMode = useConstructorStore((s) => s.setMode);
  const scadCode = useConstructorStore((s) => s.scadCode);
  const routeDeclarations = useConstructorStore((s) => s.scadRouteDeclarations);
  const setScadCode = useConstructorStore((s) => s.setScadCode);
  const scadMeta = useConstructorStore((s) => s.scadMeta);
  const features = useConstructorStore((s) => s.features);
  const hoveredFeatureId = useConstructorStore((s) => s.hoveredFeatureId);
  const selectedFeatureId = useConstructorStore((s) => s.selectedFeatureId);
  const blankShape = useConstructorStore((s) => s.blankShape);
  const suggestedRoute = useConstructorStore((s) => s.suggestedRoute);
  const importRequest = useRef<AbortController | null>(null);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);

  useEffect(() => () => importRequest.current?.abort(), []);

  async function openInCad() {
    if (!token || !scadCode.trim() || importRequest.current) return;
    const controller = new AbortController();
    importRequest.current = controller;
    setImporting(true);
    setImportError(null);
    try {
      const revision = await apiFetch<{ id: string }>("/cad/from-scad", token, {
        method: "POST",
        body: { scad_code: scadCode, route_declarations: routeDeclarations },
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const current = useConstructorStore.getState();
      if (current.scadCode !== scadCode || current.scadRouteDeclarations !== routeDeclarations) {
        setImportError("Исходные данные изменились. Откройте актуальную модель.");
        return;
      }
      router.push("/constructor/cad?revision=" + revision.id);
    } catch (err) {
      if (controller.signal.aborted) return;
      setImportError(err instanceof ApiError ? err.message : "Не удалось открыть модель в редакторе.");
    } finally {
      importRequest.current = null;
      if (!controller.signal.aborted) setImporting(false);
    }
  }

  const isRaw = mode === "SCAD_RAW_CODE";

  const params = useMemo(
    () => extractCustomizerParams(scadCode),
    [scadCode],
  );

  const extraction = useMemo(() => extractScadFeatures(scadCode), [scadCode]);
  const bore = useMemo(() => extractCentralBore(scadCode), [scadCode]);

  // Источник подсветки: распознанная фича под курсором (или выбранная) —
  // отверстие или паз (оба типа несут строку/переменную источника)
  const highlight = useMemo(() => {
    const id = hoveredFeatureId ?? selectedFeatureId;
    const feature = features.find((f) => f.id === id);
    if (
      !feature ||
      feature.origin !== "scad" ||
      (feature.type !== "HOLE_ARRAY" && feature.type !== "RECT_POCKET")
    ) {
      return null;
    }
    return feature;
  }, [features, hoveredFeatureId, selectedFeatureId]);

  // Переход во вьюпорте соответствует той же переменной или строке кода.
  const activeRouteFeature = useConstructorStore(selectActiveRouteFeature);
  const routeVar = activeRouteFeature?.scad_param_names?.[0] ?? null;
  const routeLine = activeRouteFeature?.scad_line_range?.[0] ?? null;

  const parameterRefs = useRef<Map<string, HTMLLabelElement | null>>(new Map());
  useEffect(() => {
    if (isRaw) return;
    const target = highlight?.source_var ?? routeVar;
    if (!target) return;
    parameterRefs.current
      .get(target)
      ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [isRaw, highlight?.source_var, highlight?.id, routeVar]);

  const codeRef = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    if (!isRaw || !codeRef.current) return;
    const target = highlight?.source_line ?? routeLine;
    if (!target) return;
    // Приблизительная высота строки text-[11px] font-mono ≈ 14px
    codeRef.current.scrollTop = Math.max(0, (target - 4) * 14);
  }, [isRaw, highlight?.source_line, highlight?.id, routeLine]);

  // Диагностика («правки-3.2»): номер строки из ошибки парсера OpenSCAD —
  // красная плашка с содержимым строки и скролл к ней
  const scadError = useConstructorStore((s) => s.scadError);
  const errorLine = useMemo(() => {
    if (!scadError) return null;
    const match = /line (\d+)/.exec(scadError);
    return match ? Number(match[1]) : null;
  }, [scadError]);
  const errorLineText =
    errorLine != null ? (scadCode.split("\n")[errorLine - 1] ?? "").trim() : null;
  useEffect(() => {
    if (!isRaw || errorLine == null || !codeRef.current) return;
    codeRef.current.scrollTop = Math.max(0, (errorLine - 4) * 14);
  }, [isRaw, errorLine, scadError]);

  return (
    <div className="space-y-3">
      <div className="flex gap-1 rounded-md border bg-zinc-50 p-1">
        <button
          type="button"
          onClick={() => setMode("SCAD_CUSTOMIZER")}
          className={`flex-1 rounded px-2 py-1 text-xs ${
            !isRaw ? "bg-zinc-900 text-white" : "text-zinc-600 hover:bg-zinc-100"
          }`}
        >
          Ползунки (кастомайзер)
        </button>
        <button
          type="button"
          onClick={() => setMode("SCAD_RAW_CODE")}
          className={`flex-1 rounded px-2 py-1 text-xs ${
            isRaw ? "bg-zinc-900 text-white" : "text-zinc-600 hover:bg-zinc-100"
          }`}
        >
          Код OpenSCAD
        </button>
      </div>

      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={!token || !scadCode.trim() || importing}
        onClick={() => void openInCad()}
      >
        {importing ? "Подготовка модели…" : "Открыть в редакторе"}
      </Button>
      {importError && (
        <p role="alert" className="whitespace-pre-wrap rounded bg-red-50 p-2 text-xs text-red-700">
          {importError}
        </p>
      )}

      <StockControls showAllowance={showAllowance} />

      {/* Система определения этапов: семейство + предложенная заготовка */}
      {suggestedRoute && (
        <div
          className={`flex items-center justify-between gap-2 rounded border px-2 py-1 text-[11px] ${
            suggestedRoute.part_family === "rod"
              ? "border-emerald-200 bg-emerald-50 text-emerald-700"
              : "border-sky-200 bg-sky-50 text-sky-700"
          }`}
          title="Распознанная геометрия и технологическая последовательность"
        >
          <span className="font-medium">
            {suggestedRoute.gear
              ? "Распознано зубчатое колесо"
              : suggestedRoute.part_family === "rod"
                ? "Распознано тело вращения"
                : "Распознана корпусная деталь"}
          </span>
          <span className="shrink-0 tabular-nums">
            {suggestedRoute.needs_reposition ? "Переворот" : ""}
          </span>
        </div>
      )}

      {errorLineText != null && (
        <div className="rounded border border-red-300 bg-red-50 px-2 py-1 text-[11px] leading-snug text-red-700">
          <span className="font-semibold">
            Ошибка синтаксиса: строка {errorLine}
          </span>
          <p
            className="truncate font-mono"
            title={errorLineText}
          >
            {errorLineText.length > 120
              ? errorLineText.slice(0, 120) + "…"
              : errorLineText}
          </p>
          {errorLineText.trim() === "" && (
            <p className="text-red-500">
              Строка пустая — проверьте скобки/точки с запятой строкой выше
            </p>
          )}
        </div>
      )}
      {!isRaw ? (
        <div className="space-y-1">
          {params.length === 0 && (
            <p className="text-xs text-zinc-400">
              В коде нет переменных с комментариями вида{" "}
              <code>{"// [min:шаг:max] Лейбл"}</code>
            </p>
          )}
          {params.map((param) => {
            const highlighted =
              highlight?.source_var === param.name || routeVar === param.name;
            return (
              <label
                key={param.name}
                ref={(element) => {
                  parameterRefs.current.set(param.name, element);
                }}
                className={`flex items-center gap-2 text-xs text-zinc-600 ${
                  highlighted
                    ? "-mx-1 rounded bg-blue-50/60 px-1 py-0.5 ring-2 ring-blue-300"
                    : ""
                }`}
                title={
                  highlighted
                    ? `Источник подсвеченной операции: переменная ${param.name}`
                    : param.name
                }
              >
                <span className="w-28 shrink-0 truncate" title={param.name}>
                  {param.label}
                </span>
                <input
                  type="range"
                  min={param.min ?? 0}
                  max={param.max ?? Math.max(param.value * 2, 100)}
                  step={param.step ?? 1}
                  value={param.value}
                  onChange={(event) =>
                    setScadCode(
                      updateScadVariable(scadCode, param.name, Number(event.target.value)),
                    )
                  }
                  className="flex-1"
                />
                <span className="w-12 shrink-0 text-right font-mono">
                  {param.value}
                </span>
              </label>
            );
          })}
        </div>
      ) : (
        <div className="space-y-1">
          {(highlight?.source_line != null || routeLine != null) && (
            <p className="rounded border border-blue-200 bg-blue-50 px-2 py-1 text-[11px] text-blue-700">
              {`Источник подсвеченной операции: строка ${
                highlight?.source_line ?? routeLine
              }${
                highlight?.source_var ?? routeVar
                  ? ` · переменная ${highlight?.source_var ?? routeVar}`
                  : ""
              }`}
            </p>
          )}
          <textarea
            ref={codeRef}
            value={scadCode}
            onChange={(event) => setScadCode(event.target.value)}
            spellCheck={false}
            placeholder="// Код OpenSCAD, например:&#10;cylinder(h=10, d=20, $fn=96);"
            className="h-64 w-full resize-none rounded border bg-zinc-50 p-2 font-mono text-[11px] text-zinc-800 outline-none focus:border-zinc-400"
          />
        </div>
      )}

      {scadMeta && (
        <p className="text-[11px] text-zinc-400">
          v_net {scadMeta.v_net_cm3.toFixed(2)} см³ · bbox{" "}
          {scadMeta.bbox_mm.map((v) => v.toFixed(0)).join("×")} мм ·{" "}
          {scadMeta.compile_ms} мс
        </p>
      )}
      {extraction && (
        <p className="text-[11px] text-zinc-500">
          Заготовка для сметы{" "}
          {blankShape === "ROUND" || (blankShape === "AUTO" && scadMeta?.detected_morphology === "ROTATIONAL_TURNING")
            ? "· круг"
            : blankShape === "PLATE" || scadMeta?.detected_morphology === "PRISMATIC_MILLING"
              ? "· плита"
              : "· по геометрии"}
          {bore
            ? ` · расточка Ø${Math.round(bore.diameter)}×${Math.round(bore.length)} → T2`
            : extraction.hasCentralBore
              ? " · расточка → T2 (размеры из формы)"
              : ""}
        </p>
      )}
      {extraction && (
        <p className="text-[11px] text-zinc-500">
          Признаки для сметы: {recognizedSummary(extraction)}
        </p>
      )}
      {extraction &&
        extraction.family === "UNKNOWN" &&
        extraction.tagged.length +
          extraction.heuristic.length +
          extraction.pockets.length ===
          0 && (
          <p className="rounded border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-700">
            Для сметы используется шаблон по габаритам. Технологические признаки
            можно указать в коде через @feature-теги.
          </p>
        )}
    </div>
  );
}
