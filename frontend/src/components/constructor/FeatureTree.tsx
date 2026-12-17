"use client";

import { useEffect, useRef } from "react";

import { featuresVolumeCm3, isScadCalculationFeature } from "@/lib/feature-auto";
import type { CalculationResult, ConstructorFeature } from "@/lib/constructor-types";
import { useConstructorStore } from "@/stores/constructor";

function featureSummary(feature: ConstructorFeature): string {
  if (feature.type === "HOLE_ARRAY") {
    const through = feature.is_through ? "сквозные" : `гл. ${feature.depth}`;
    const thread = feature.thread ? `, ${feature.thread}` : "";
    const cb =
      feature.counterbore_diameter && feature.counterbore_depth
        ? `, цек. Ø${feature.counterbore_diameter}×${feature.counterbore_depth}`
        : "";
    return `${feature.count}×Ø${feature.diameter} ${through} · ${feature.tolerance}${thread}${cb}`;
  }
  if (feature.type === "RECT_POCKET") {
    return `${feature.count}× карман ${feature.length}×${feature.width}×${feature.depth} · ${feature.tolerance}`;
  }
  if (feature.type === "CSG_FEATURE") {
    const label =
      feature.process_type === "DRILL_HOLE"
        ? "отв."
        : feature.process_type === "BORE_H7"
          ? "расточка"
          : "вырез";
    const count =
      feature.pattern_count > 1 ? `${feature.pattern_count}× ` : "";
    const thread = feature.thread ? `, ${feature.thread}` : "";
    const mode = feature.declare === "EXISTING" ? "[в модели] " : "";
    return `${mode}${count}${label} ${feature.primitive} · ${feature.tolerance}${thread}`;
  }
  if (feature.type === "PROFILE_ZONE") {
    return `зубья/профиль: ${feature.area_dm2} дм²${
      feature.volume_cm3 ? ` · ${feature.volume_cm3} см³` : ""
    } · ${feature.operation_code} · ${feature.tolerance}`;
  }
  return `тег ${feature.surface_kind}: ${feature.manual_area_dm2} дм² · ${feature.tolerance}`;
}

/** Бейдж источника фичи («правки.md», Блок 2.2): распознано из кода/модели
 * или добавлено вручную; title поясняет происхождение (переменная/строка). */
function OriginBadge({ feature }: { feature: ConstructorFeature }) {
  if (feature.origin === "scad") {
    const fromVar =
      feature.type === "HOLE_ARRAY" && feature.source_var
        ? `переменная ${feature.source_var}` +
          (feature.source_line ? ` · строка ${feature.source_line}` : "")
        : null;
    return (
      <span
        className="shrink-0 rounded bg-blue-50 px-1 py-0.5 text-[9px] font-medium text-blue-700"
        title={
          fromVar
            ? `Распознано из OpenSCAD (${fromVar})`
            : "Распознано из кода/модели автоматически"
        }
      >
        3D / SCAD
      </span>
    );
  }
  return (
    <span
      className="shrink-0 rounded bg-zinc-100 px-1 py-0.5 text-[9px] font-medium text-zinc-500"
      title="Элемент из сохранённого расчёта"
    >
      Сохранён
    </span>
  );
}

export function FeatureTree({ result }: { result?: CalculationResult | null }) {
  const features = useConstructorStore((s) => s.features);
  const mode = useConstructorStore((s) => s.mode);
  const selectedFeatureId = useConstructorStore((s) => s.selectedFeatureId);
  const setSelectedFeatureId = useConstructorStore((s) => s.setSelectedFeatureId);
  const hoveredFeatureId = useConstructorStore((s) => s.hoveredFeatureId);
  const setHoveredFeature = useConstructorStore((s) => s.setHoveredFeature);
  const selectedRow = useRef<HTMLButtonElement>(null);
  const visibleFeatures = features.filter((feature) =>
    mode === "MODEL" ? !isScadCalculationFeature(feature) : isScadCalculationFeature(feature),
  );

  useEffect(() => {
    selectedRow.current?.scrollIntoView({ block: "nearest" });
  }, [selectedFeatureId]);

  return (
    <section className="space-y-2" aria-label="Элементы конструкции">
      {visibleFeatures.length === 0 && (
        <p className="text-sm text-zinc-500">Распознанные операции доступны в технологическом маршруте.</p>
      )}
      {visibleFeatures.map((feature) => {
        const selected = feature.id === selectedFeatureId;
        const highlighted = selected || feature.id === hoveredFeatureId;
        return (
          <button
            key={feature.id}
            ref={selected ? selectedRow : undefined}
            type="button"
            aria-pressed={selected}
            onMouseEnter={() => setHoveredFeature(feature.id)}
            onMouseLeave={() => setHoveredFeature(null)}
            onClick={() => setSelectedFeatureId(selected ? null : feature.id)}
            className={`flex w-full items-center justify-between gap-2 rounded-lg border p-2 text-left text-sm ${
              highlighted ? "border-amber-300 bg-amber-50" : "hover:bg-zinc-50"
            }`}
          >
            <span>
              {featureSummary(feature)}
              {!feature.enabled && <span className="ml-1 text-xs text-zinc-500">Отключён</span>}
            </span>
            <OriginBadge feature={feature} />
          </button>
        );
      })}
      {result && visibleFeatures.length > 0 && (
        <VolumeCheckCard result={result} features={visibleFeatures} />
      )}
    </section>
  );
}

function VolumeCheckCard({
  result,
  features,
}: {
  result: CalculationResult;
  features: ConstructorFeature[];
}) {
  const sum = featuresVolumeCm3(features);
  const removal = result.v_gross_cm3 - result.v_net_cm3;
  const share = removal > 0 ? sum / removal : 0;
  const exceeds = removal > 0 && sum > removal * 1.001;
  return (
    <div
      className={`rounded-md border px-2 py-1.5 text-[11px] leading-snug ${
        exceeds
          ? "border-amber-200 bg-amber-50 text-amber-800"
          : "border-zinc-200 bg-zinc-50 text-zinc-600"
      }`}
      title="Съём = Vзаготовки − Vдетали (по STL/сетке); сумма фич — аналитическое приближение для сверки"
    >
      <span className="font-medium">Проверка объёма:</span> Σ фич{" "}
      {sum.toFixed(1)} см³ · съём {removal.toFixed(1)} см³
      {removal > 0 && ` · покрытие ${(share * 100).toFixed(0)}%`}
      {exceeds
        ? " — Σ фич больше съёма: проверьте дубли/выключенные тела"
        : " — остальное: базовый съём заготовки (ступени, габарит)"}
    </div>
  );
}
