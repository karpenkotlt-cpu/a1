"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { Button, buttonVariants } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { StepInspectionPanel } from "@/components/constructor/StepInspectionPanel";
import { SetupReferenceAttachment } from "@/components/constructor/SetupReferencePanel";
import { StepToolAccessAttachment } from "@/components/constructor/StepToolAccessPanel";
import { PlateStockDimensions, StockControls } from "@/components/constructor/StockControls";
import { apiFetch } from "@/lib/api";
import type { PartRecognitionResult, StepAssemblyCatalog, UploadedStlMeta } from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

/** Модель детали и входные параметры расчёта заготовки. */
export function ModelPanel({ restoreError, calculatedRecognition }: {
  restoreError: string | null;
  calculatedRecognition?: PartRecognitionResult | null;
}) {
  const blankStrategy = useConstructorStore((s) => s.blankStrategy);
  const setBlankStrategy = useConstructorStore((s) => s.setBlankStrategy);
  const blankShape = useConstructorStore((s) => s.blankShape);
  const plateDimensionsMm = useConstructorStore((s) => s.plateDimensionsMm);
  const stepHoleReview = useConstructorStore((s) => s.stepHoleReview);
  const setStepHoleReview = useConstructorStore((s) => s.setStepHoleReview);
  const modelStlId = useConstructorStore((s) => s.modelStlId);
  const modelMeta = useConstructorStore((s) => s.modelMeta);
  const clearModelStl = useConstructorStore((s) => s.clearModelStl);
  const setBatchSize = useConstructorStore((s) => s.setBatchSize);
  const materialId = useConstructorStore((s) => s.materialId);
  const token = useAuthStore((s) => s.token);
  const router = useRouter();
  const stepInput = useRef<HTMLInputElement>(null);
  const openRequest = useRef<AbortController | null>(null);
  const [importing, setImporting] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [opening, setOpening] = useState(false);
  const [prepareError, setPrepareError] = useState<string | null>(null);
  const [openError, setOpenError] = useState<{ modelId: string; message: string } | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [assembly, setAssembly] = useState<{ file: File; catalog: StepAssemblyCatalog } | null>(null);
  const [occurrenceId, setOccurrenceId] = useState("");
  const recognition = modelMeta?.recognition;
  const step = recognition?.source.format === "step" ? recognition : null;
  const exactGeometry = step?.geometry_summary;
  const position = step?.source.assembly_position;
  const review = calculatedRecognition?.part_id === step?.part_id ? calculatedRecognition : step;
  const inspection = step?.step_inspection;
  const needsRouteMesh = inspection?.route_triangle_limit != null
    && inspection.triangle_count > inspection.route_triangle_limit;
  const editablePlate = blankStrategy === "BAR_OR_PLATE"
    && blankShape === "PLATE" && modelMeta?.valid_for_calculation;
  const busy = importing || preparing || opening;

  useEffect(() => () => openRequest.current?.abort(), []);

  async function importStep(file: File, selection?: { id: string; revision: string }) {
    if (!token || busy) return;
    setImporting(true);
    setImportError(null);
    const body = new FormData();
    body.append("file", file);
    if (selection) {
      body.append("occurrence_id", selection.id);
      body.append("revision_sha256", selection.revision);
    } else {
      setAssembly(null);
      setOccurrenceId("");
    }
    try {
      const result = await apiFetch<StepAssemblyCatalog | (UploadedStlMeta & { stl_base64: string })>(
        "/scad/upload-step", token, { method: "POST", body },
      );
      if (useAuthStore.getState().token !== token) return;
      if ("kind" in result) {
        setAssembly({ file, catalog: result });
        setOccurrenceId("");
        return;
      }
      const { stl_base64, ...meta } = result;
      const current = useConstructorStore.getState();
      current.setModelStl(meta.stl_id, stl_base64, meta, {
        newPart: true, preserveStock: false, keepScad: false, fromScad: false,
      });
      current.setMode("MODEL");
      setAssembly(null);
      setOccurrenceId("");
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "Ошибка импорта STEP.");
    } finally {
      setImporting(false);
    }
  }

  function openPlan() {
    const state = useConstructorStore.getState();
    state.setRightTab("breakdown");
    state.setCalculationView("plan");
  }

  async function prepareRouteMesh() {
    if (!token || !modelStlId || busy) return;
    setPreparing(true);
    setPrepareError(null);
    try {
      const { stl_base64, ...meta } = await apiFetch<UploadedStlMeta & { stl_base64: string }>(
        `/scad/upload/${modelStlId}/prepare-step-route`, token, { method: "POST" },
      );
      if (useAuthStore.getState().token !== token) return;
      const state = useConstructorStore.getState();
      state.applyPreparedStep(modelStlId, stl_base64, meta);
      if (useConstructorStore.getState().modelStlId === meta.stl_id) openPlan();
    } catch (error) {
      if (useConstructorStore.getState().modelStlId === modelStlId) {
        setPrepareError(error instanceof Error ? error.message : "Подготовка расчётной сетки недоступна.");
      }
    } finally {
      setPreparing(false);
    }
  }

  /** Строит редактируемую версию загруженного STEP и открывает её в SolidCraft. */
  async function openInEditor() {
    if (!token || !modelStlId || busy) return;
    const controller = new AbortController();
    openRequest.current = controller;
    setOpening(true);
    setOpenError(null);
    try {
      const revision = await apiFetch<{ id: string }>(`/cad/from-step/${modelStlId}`, token, {
        method: "POST", signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (useAuthStore.getState().token !== token) return;
      if (useConstructorStore.getState().modelStlId !== modelStlId) return;
      router.push("/constructor/cad?revision=" + encodeURIComponent(revision.id));
    } catch (error) {
      if (controller.signal.aborted) return;
      setOpenError({
        modelId: modelStlId,
        message: error instanceof Error ? error.message : "Не удалось открыть модель в редакторе.",
      });
    } finally {
      openRequest.current = null;
      if (!controller.signal.aborted) setOpening(false);
    }
  }

  return (
    <div className="space-y-3">
      <input ref={stepInput} type="file" accept=".step,.stp" aria-label="Файл STEP" className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void importStep(file);
        }} />
      <Button type="button" size="sm" variant="outline" disabled={!token || busy}
        onClick={() => stepInput.current?.click()}>
        {importing ? "Обработка STEP…" : "Импорт STEP"}
      </Button>
      {assembly && (
        <div className="space-y-2 rounded-md border p-2">
          <label className="block space-y-1 text-xs">
            <span>Позиция в сборке {assembly.file.name}</span>
            <select
              className="h-9 w-full rounded-md border border-input bg-background px-2 text-sm"
              value={occurrenceId}
              disabled={importing}
              onChange={(event) => {
                setOccurrenceId(event.target.value);
                setImportError(null);
              }}
            >
              <option value="">Выберите позицию для расчёта</option>
              {assembly.catalog.positions.map((item) => (
                <option key={item.occurrence_id} value={item.occurrence_id} disabled={Boolean(item.review_reason)}>
                  {item.occurrence_id} · {[item.assembly_path, item.name].filter(Boolean).join(" / ")}
                  {" · "}{item.review_reason ?? `${item.multiplicity} шт. в сборке`}
                </option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" disabled={!token || !occurrenceId || importing}
              onClick={() => void importStep(assembly.file, {
                id: occurrenceId, revision: assembly.catalog.revision_sha256,
              })}>
              Загрузить деталь
            </Button>
            <Button type="button" size="sm" variant="ghost" disabled={importing}
              onClick={() => {
                setAssembly(null);
                setOccurrenceId("");
                setImportError(null);
              }}>
              Отмена
            </Button>
          </div>
        </div>
      )}
      {importError && <p role="alert" className="text-xs text-red-700">{importError}</p>}
      {modelStlId && <div className="flex flex-wrap items-center gap-2 text-[11px]">
        {modelMeta?.cad_revision_id && !step && (
          <Link
            href={"/constructor/cad?revision=" + modelMeta.cad_revision_id}
            className="rounded border px-2 py-1 text-zinc-700 hover:bg-zinc-100"
          >
            Открыть в редакторе
          </Link>
        )}
        <button
          type="button"
          className="rounded border px-2 py-1 text-red-600 hover:bg-red-50"
          onClick={clearModelStl}
        >
          Убрать модель
        </button>
      </div>}
      {!modelMeta && restoreError && (
        <p className="rounded bg-red-50 px-2 py-1 text-[11px] text-red-600">
          {restoreError}
        </p>
      )}
      {modelMeta ? (
        <p className="text-[11px] text-zinc-500">
          {modelMeta.detected_morphology === "ROTATIONAL_TURNING"
            ? "тело вращения (токарная)"
            : "корпусная (фрезерная)"}{" "}
          · объём {(exactGeometry ? exactGeometry.part_volume_mm3 / 1000 : modelMeta.v_net_cm3).toFixed(2)} см³ ·{" "}
          {(exactGeometry?.bbox_dimensions_mm ?? modelMeta.bbox_mm).map((v) => v.toFixed(2)).join("×")} мм
          {!modelMeta.valid_for_calculation && " · ⚠ для расчёта нужна замкнутая сетка"}
        </p>
      ) : modelStlId ? (
        !restoreError && <p className="text-[11px] text-zinc-500">Восстанавливаем модель…</p>
      ) : (
        <p className="text-xs text-zinc-600">
          Нажмите «Новая деталь», постройте её в SolidCraft и выберите «Передать в расчёт».
        </p>
      )}
      {step && (
        <div className="space-y-1 text-xs text-zinc-600">
          <p>STEP · {step.source.units_original} → мм</p>
          {position && (
            <div className="space-y-1">
              <p>
                Позиция {position.occurrence_id} · {[position.assembly_path, position.name].filter(Boolean).join(" / ")}
                {" · "}{position.multiplicity} шт. в сборке
              </p>
              <Button type="button" variant="outline" size="sm" onClick={() => setBatchSize(position.multiplicity)}>
                Партия по сборке · {position.multiplicity} шт.
              </Button>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {needsRouteMesh && (
              <Button type="button" size="sm" disabled={!token || busy}
                onClick={() => void prepareRouteMesh()}>
                {preparing ? "Готовим расчётную сетку…" : "Подготовить расчётную сетку"}
              </Button>
            )}
            {modelMeta?.valid_for_calculation && (
              <Button type="button" size="sm" variant="outline" onClick={openPlan}>План обработки</Button>
            )}
            {modelMeta?.cad_revision_id ? (
              <Link
                href={"/constructor/cad?revision=" + encodeURIComponent(modelMeta.cad_revision_id)}
                className={buttonVariants({ variant: "outline", size: "sm" })}
              >
                Открыть в редакторе
              </Link>
            ) : (
              <Button type="button" size="sm" variant="outline" disabled={!token || busy}
                onClick={() => void openInEditor()}>
                {opening ? "Открываем в редакторе…" : "Открыть в редакторе"}
              </Button>
            )}
          </div>
          {openError?.modelId === modelStlId && (
            <p role="alert" className="text-red-700">{openError.message}</p>
          )}
          {modelMeta?.valid_for_calculation && materialId == null && (
            <p>Выберите материал в верхней панели для расчёта по модели.</p>
          )}
          {needsRouteMesh && prepareError && <p role="alert" className="text-red-700">{prepareError}</p>}
          {step.source.healing_applied.length > 0 && <p>Топология исправлена при импорте.</p>}
          <StepInspectionPanel recognition={step} />
          {modelStlId && <SetupReferenceAttachment key={modelStlId} modelId={modelStlId} />}
          {modelStlId && <StepToolAccessAttachment key={`access-${modelStlId}`} modelId={modelStlId} />}
          {stepHoleReview && (
            <Button type="button" size="sm" variant="outline" onClick={() => setStepHoleReview(null)}>
              Вернуть распознанные способы обработки
            </Button>
          )}
          {review?.review_required && (
            <ul className="list-disc space-y-1 pl-4 text-amber-800">
              {review.review_reasons.map((reason) => <li key={reason}>{reason}</li>)}
            </ul>
          )}
        </div>
      )}

      <div className="space-y-2 rounded-md border border-blue-100 bg-blue-50/40 p-2">
        <Label className="text-xs text-zinc-500">Стратегия заготовки</Label>
        <select
          value={blankStrategy}
          onChange={(event) =>
            setBlankStrategy(
              event.target.value as typeof blankStrategy,
            )
          }
          className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
        >
          <option value="BAR_OR_PLATE">
            Из проката (кругляк/плита + припуск)
          </option>
          <option value="CASTING_FORGING">
            Отливка/поковка (съём только корки)
          </option>
          {modelStlId && blankStrategy === "REWORK_ONLY" && (
            <option value="REWORK_ONLY">Доработка детали заказчика</option>
          )}
        </select>
        <StockControls
          showShape={blankStrategy === "BAR_OR_PLATE"}
          showAllowance={blankStrategy !== "REWORK_ONLY" && !(editablePlate && plateDimensionsMm)}
        />
        {editablePlate && (
          <PlateStockDimensions
            key={modelStlId}
            partDimensions={exactGeometry?.bbox_dimensions_mm ?? modelMeta.bbox_mm}
          />
        )}
        {modelStlId && blankStrategy === "REWORK_ONLY" && (
          <p className="text-[11px] text-amber-600">
            В расчёт входят сохранённые операции доработки и установка детали заказчика.
          </p>
        )}
      </div>
    </div>
  );
}
