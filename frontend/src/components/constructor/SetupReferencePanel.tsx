"use client";

import { useRef, useState } from "react";

import { SetupReferenceLinkEditor } from "@/components/constructor/SetupReferenceLinkEditor";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import type { SetupReference, SetupReferenceReport } from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

export function SetupReferenceAttachment({ modelId }: { modelId: string }) {
  const token = useAuthStore((s) => s.token);
  const reference = useConstructorStore((s) => s.setupReference);
  const setReference = useConstructorStore((s) => s.setSetupReference);
  const fileInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function attach(file: File) {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      const body: unknown = JSON.parse(await file.text());
      const verified = await apiFetch<SetupReference>(`/calculate/setup-reference/${modelId}`, token, {
        method: "POST",
        body,
      });
      const state = useConstructorStore.getState();
      if (state.modelStlId === modelId && useAuthStore.getState().token === token) {
        setReference(verified);
        state.setRightTab("breakdown");
        state.setCalculationView("plan");
      }
    } catch (reason) {
      if (reason instanceof SyntaxError
        || (reason instanceof ApiError && reason.status === 422 && reason.message === "HTTP 422")) {
        setError("Выберите JSON эталона карты наладки.");
      } else {
        setError(reason instanceof Error ? reason.message : "Не удалось прикрепить карту.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-1">
      <input ref={fileInput} type="file" accept=".json,application/json" className="hidden"
        aria-label="JSON карты наладки" onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void attach(file);
        }} />
      {reference && <p className="break-words">{reference.source?.file_name ?? reference.part.designation}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" disabled={busy || !token}
          onClick={() => fileInput.current?.click()}>
          {busy ? "Проверка карты…" : reference ? "Заменить карту" : "Прикрепить карту (JSON)"}
        </Button>
        {reference && (
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => {
            setReference(null);
            setError(null);
          }}>
            Открепить
          </Button>
        )}
      </div>
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </div>
  );
}

const COMPARE_STATUS_LABELS = {
  same_process: "Способ обработки совпал",
  process_differs: "Способ обработки отличается",
  geometry_missing: "Требуется сопоставить группу с расчётным переходом",
  geometry_ambiguous: "Найдено несколько переходов",
  geometry_only: "Грани совпали",
};

const PROCESS_LABELS: Record<string, string> = {
  drilling: "Сверление",
  hole_milling: "Фрезерование отверстий",
};

export function SetupReferencePanel({ report, canSelect, onSelect, onShowResidual }: {
  report: SetupReferenceReport;
  canSelect: (id: string) => boolean;
  onSelect: (ids: string[]) => void;
  onShowResidual?: (operationId: string) => void;
}) {
  const reference = useConstructorStore((s) => s.setupReference);
  const dimensions = useConstructorStore((s) =>
    s.modelMeta?.recognition?.geometry_summary?.bbox_dimensions_mm ?? s.modelMeta?.bbox_mm,
  );
  const faceRanges = useConstructorStore((s) => s.modelMeta?.recognition?.source.face_triangle_ranges);
  const residualSetupOperationId = useConstructorStore((s) => s.residualSetupOperationId);
  const knownFaces = new Set(faceRanges?.map(([id]) => id));
  const comparison = report.comparison;
  const expectedStock = report.expected_stock_mm;
  const applyStock = report.status === "stock_mismatch" && dimensions?.every(
    (part, axis) => expectedStock[axis] >= part - 0.0001,
  );
  return (
    <section aria-label="Сверка с картой наладки" className="space-y-2 rounded-md border bg-background p-2 text-xs">
      <h3 className="font-semibold">Сверка с картой наладки</h3>
      <p className="break-words text-muted-foreground">{report.source?.file_name ?? report.designation}</p>
      {report.status === "stock_mismatch" && (
        <div className="space-y-1 text-amber-900">
          <p>Плита по карте {expectedStock.join(" × ")} мм.</p>
          {report.actual_stock_mm && <p>Плита в расчёте {report.actual_stock_mm.join(" × ")} мм.</p>}
          {applyStock ? (
            <Button type="button" size="sm" variant="outline" onClick={() => {
              const state = useConstructorStore.getState();
              state.setBlankStrategy("BAR_OR_PLATE");
              state.setBlankShape("PLATE");
              state.setPlateDimensionsMm(expectedStock);
            }}>
              Применить размеры из карты
            </Button>
          ) : <p>Сверьте размеры заготовки с осями модели.</p>}
        </div>
      )}
      {report.status === "revision_mismatch" && <p>Карта относится к другой ревизии STEP.</p>}
      {report.status === "occurrence_mismatch" && <p>Карта относится к другой позиции STEP-сборки.</p>}
      {report.status === "recognition_unavailable" && <p>Для сверки нужен рассчитанный маршрут STEP.</p>}
      {comparison && (
        <>
          <p>Расчёт · {comparison.setup_counts.calculation} уст. · {comparison.operation_counts.calculation} пер.</p>
          <p>Карта · {comparison.setup_counts.sheet} уст. · {comparison.operation_counts.sheet} пер.</p>
          <ul className="divide-y">
            {comparison.geometry_checks.map((check) => (
              <li key={JSON.stringify([check.operation_id, check.step_face_ids, check.manual_status])}
                className="space-y-1 py-2">
                <p className="font-medium">{check.operation_id} · {check.cam_name}</p>
                <p className={check.status === "same_process" ? "text-emerald-800" : "text-amber-800"}>
                  {COMPARE_STATUS_LABELS[check.status]}
                  {check.diameter_mm != null && ` · Ø${check.diameter_mm} мм`}
                </p>
                <p className="text-muted-foreground">
                  Грани {check.step_face_ids.join(", ")}
                  {check.manual_status === "confirmed" && " · привязка проверена вручную"}
                  {check.manual_status === "candidate" && " · ручной кандидат"}
                  {!check.manual_status && check.geometry_link_status === "candidate" && " · привязка требует подтверждения"}
                </p>
                {check.step_face_ids.every((face) => knownFaces.has(face)) && (
                  <div className="flex flex-wrap gap-x-3 gap-y-1">
                    <button type="button" className="text-blue-800 underline"
                      onClick={() => useConstructorStore.getState().setStepReviewSelection(check.step_face_ids)}>
                      Подсветить грани
                    </button>
                    {onShowResidual && (
                      <button type="button" className="text-blue-800 underline"
                        aria-label={`Области остатка перехода ${check.operation_id}`}
                        aria-pressed={residualSetupOperationId === check.operation_id}
                        onClick={() => onShowResidual(check.operation_id)}>
                        Области остатка
                      </button>
                    )}
                  </div>
                )}
                {check.expected_process && <p>По карте · {PROCESS_LABELS[check.expected_process]}</p>}
                {check.route_candidates.map((candidate) => (
                  <div key={candidate.op_id} className="space-y-1">
                    <p>В расчёте · {PROCESS_LABELS[candidate.process] ?? candidate.process}</p>
                    {candidate.method_basis && <p>Основание выбора · {candidate.method_basis}</p>}
                    {candidate.target_feature_ids.some(canSelect) && (
                      <button type="button" className="text-blue-800 underline"
                        onClick={() => onSelect(candidate.target_feature_ids.filter(canSelect))}>
                        Показать переход
                      </button>
                    )}
                  </div>
                ))}
                {check.evidence && <details>
                  <summary className="cursor-pointer">Основание привязки</summary>
                  <p className="py-1 text-muted-foreground">{check.evidence}</p>
                </details>}
              </li>
            ))}
          </ul>
          {!!comparison.unlinked_sheet_operations.length && (
            <details>
              <summary className="cursor-pointer">
                Переходы без указанных граней · {comparison.unlinked_sheet_operations.length}
              </summary>
              <p className="py-1 text-muted-foreground">{comparison.unlinked_sheet_operations.join(", ")}</p>
            </details>
          )}
          {reference && (
            <SetupReferenceLinkEditor reference={reference} firstUnlinked={comparison.unlinked_sheet_operations[0]} />
          )}
        </>
      )}
    </section>
  );
}
