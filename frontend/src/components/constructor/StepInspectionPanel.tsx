"use client";

import { Button } from "@/components/ui/button";
import type { PartRecognitionResult } from "@/lib/constructor-types";
import { useConstructorStore } from "@/stores/constructor";

const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

export function StepInspectionPanel({ recognition }: { recognition: PartRecognitionResult }) {
  const selection = useConstructorStore((state) =>
    Array.isArray(state.stepReviewSelection) ? null : state.stepReviewSelection,
  );
  const select = useConstructorStore((state) => state.setStepReviewSelection);
  const inspection = recognition.step_inspection;
  if (!inspection) return null;

  const { triangle_count: triangles, route_triangle_limit: limit, unresolved_face_ids: faces } = inspection;
  const initialTriangles = inspection.initial_triangle_count;
  const compacted = initialTriangles != null && triangles < initialTriangles;
  const skipped = limit != null && triangles > limit;
  const balance = recognition.volume_balance;
  const residual = balance?.unaccounted_residual_mm3;
  const hasResidual = balance?.status === "review_required" && residual != null;
  const canHighlight = faces.length > 0 && Boolean(recognition.source.face_triangle_ranges?.length);
  if (!compacted && !skipped && faces.length === 0 && balance?.status !== "unmeasured" && !hasResidual) return null;

  return (
    <section aria-label="Проверка STEP" className="space-y-2 rounded-md border border-amber-200 bg-amber-50/50 p-2 text-amber-950">
      {compacted && (
        <p>Расчётная сетка · {number.format(triangles)} треугольников после повторной тесселяции из {number.format(initialTriangles)}.</p>
      )}
      {skipped && (
        <p>
          Детализация фрезерного маршрута пропущена. В сетке {number.format(triangles)}
          {" треугольников при лимите "}{number.format(limit)}.
        </p>
      )}
      {balance?.status === "unmeasured" && (
        <p>Оценка съёма при импорте {number.format(balance.initial_removal_mm3 / 1000)} см³. Требуется сверить съём по переходам.</p>
      )}
      {hasResidual && (
        <p>Расхождение баланса при импорте {number.format(Math.abs(residual) / 1000)} см³.</p>
      )}
      {faces.length > 0 && (
        <div className="space-y-2">
          <p>Грани на проверке · {number.format(faces.length)}</p>
          {canHighlight && (
            <Button type="button" size="sm" variant="outline" aria-pressed={selection != null}
              onClick={() => select(selection == null ? "all" : null)}>
              {selection == null ? "Подсветить грани" : "Снять подсветку"}
            </Button>
          )}
          {canHighlight && selection != null && (
            <select
              aria-label="Грань STEP на проверке"
              className="h-8 w-full rounded-md border border-input bg-background px-2 text-xs"
              value={selection}
              onChange={(event) => select(event.target.value === "all" ? "all" : Number(event.target.value))}
            >
              <option value="all">Все спорные грани</option>
              {faces.map((id) => <option key={id} value={id}>Грань {id}</option>)}
            </select>
          )}
        </div>
      )}
    </section>
  );
}
