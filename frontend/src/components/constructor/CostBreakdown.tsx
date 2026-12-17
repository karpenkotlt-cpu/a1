"use client";

import { RouteLedgerTable } from "@/components/constructor/RouteLedgerTable";

import { useEffect, useRef, useState } from "react";

import type {
  BaselineSnapshot,
  BatchPrice,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";
import { RouteTimeline, type RouteChargeLink } from "@/components/constructor/RouteTimeline";
import { SetupReferencePanel } from "@/components/constructor/SetupReferencePanel";
import { StepResidualReviewPanel } from "@/components/constructor/StepResidualReviewPanel";
import { StepToolAccessResult } from "@/components/constructor/StepToolAccessPanel";
import { ChargeDetails, formatCharge } from "@/components/constructor/ChargeDetails";
import type { CostLine } from "@/lib/separate-cost";
import { ShaftRouteEditor } from "@/components/constructor/ShaftRouteEditor";
import { ShaftCostNormsEditor } from "@/components/constructor/ShaftCostNormsEditor";
import { QuoteCapacityLoad } from "@/components/quotes/QuoteCapacityLoad";
import { QuoteCostLedger, SeparateCostLevels } from "@/components/quotes/QuoteCostLedger";
import { WhatIfPanel } from "@/components/constructor/WhatIfPanel";
import {
  featureIdsForOperation,
  operationsForFeature,
} from "@/lib/feature-links";
import {
  deltaTone,
  formatDelta,
  moneyDelta,
  numDelta,
  type Delta,
} from "@/lib/what-if";
import { useConstructorStore } from "@/stores/constructor";
import { hasUnverifiedMachiningNorms } from "@/lib/time-norms";

const TONE_CLASS: Record<ReturnType<typeof deltaTone>, string> = {
  up: "text-red-600",
  down: "text-emerald-600",
  flat: "text-zinc-400",
};

function DeltaText({ d, unit }: { d: Delta; unit: "₽" | "мин" }) {
  const tone = deltaTone(d);
  if (tone === "flat") return null;
  return (
    <span className={`text-[11px] tabular-nums ${TONE_CLASS[tone]}`}>
      Δ {formatDelta(d, unit)}
    </span>
  );
}

function Row({
  label,
  value,
  delta,
  deltaUnit,
}: {
  label: string;
  value: string;
  delta?: Delta;
  deltaUnit?: "₽" | "мин";
}) {
  return (
    <div className="flex items-baseline justify-between gap-2 text-sm">
      <span className="text-zinc-500">{label}</span>
      <span className="flex items-baseline gap-1.5">
        {delta && deltaUnit && <DeltaText d={delta} unit={deltaUnit} />}
        <span className="font-medium tabular-nums">{value}</span>
      </span>
    </div>
  );
}

/**
 * Вкладка «Смета» правого дока (цена/партия/риски — в KPI-хедере и
 * топ-баре): пооперационный маршрут с долями трудоёмкости и двусторонней
 * подсветкой «фича ↔ операция» (selected + hovered).
 */
export function CostBreakdown({
  result,
  loading,
  error,
  ladder,
  batchSize,
  request,
  baseline,
  onRecalculate,
}: {
  result: CalculationResult | null;
  loading: boolean;
  error: string | null;
  ladder: BatchPrice[];
  batchSize: number;
  request: CalculateRequest | null;
  baseline: BaselineSnapshot | null;
  onRecalculate: () => void;
}) {
  // P3: связка «выбранная фича ↔ операции маршрута ↔ дерево/вьюпорт»
  const features = useConstructorStore((s) => s.features);
  const selectedFeatureId = useConstructorStore((s) => s.selectedFeatureId);
  const setSelectedFeatureId = useConstructorStore(
    (s) => s.setSelectedFeatureId,
  );
  const hoveredFeatureId = useConstructorStore((s) => s.hoveredFeatureId);
  const setHoveredFeature = useConstructorStore((s) => s.setHoveredFeature);
  const suggestedRoute = useConstructorStore((s) => s.suggestedRoute);
  const view = useConstructorStore((s) => s.calculationView);
  const setView = useConstructorStore((s) => s.setCalculationView);
  const [expandedOpKey, setExpandedOpKey] = useState<string | null>(null);
  const [linkedSteps, setLinkedSteps] = useState<readonly string[]>([]);
  const targetCharge = useRef<string | null>(null);
  useEffect(() => {
    if (view !== "charges" || !targetCharge.current) return;
    const target = document.getElementById(`charge-${targetCharge.current}`);
    targetCharge.current = null;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest" });
  }, [view, expandedOpKey]);
  const routeOps = result?.operations ?? [];
  const selectedFeature =
    features.find((f) => f.id === selectedFeatureId) ?? null;
  const linkedOps = selectedFeature
    ? operationsForFeature(selectedFeature, routeOps)
    : [];
  // Дельты «что-если» к зафиксированному базовому варианту (P2)
  const baseResult = baseline?.result ?? null;
  const separate = result?.report?.separate_cost;
  const shaft = result?.report?.stepped_shaft;
  const separateGroups = new Map<string, CostLine[]>();
  for (const line of separate?.lines ?? []) {
    const group = line.is_setup
      ? `setup-${line.setup_number}`
      : line.step_id ? `step-${line.step_id}` : `article-${line.code}`;
    const lines = separateGroups.get(group) ?? [];
    lines.push(line);
    separateGroups.set(group, lines);
  }
  const chargesForStep = (id: string): RouteChargeLink[] => {
    if (separate) {
      return [...separateGroups].flatMap(([key, lines]) =>
        lines.some((line) => line.step_id === id)
          ? [{ key, title: lines[0].is_setup ? "Наладка" : "Начисления перехода",
              pending: lines.some((line) => line.missing_reason != null) }]
          : [],
      );
    }
    return routeOps.flatMap((op, index) =>
      op.route_step_ids?.includes(id)
        ? [{ key: `${op.code}#${index}`, title: op.name, pending: Boolean(op.pending_reason) }]
        : [],
    );
  };
  const activeStepIds = new Set(suggestedRoute?.route_source === "calculation"
    ? suggestedRoute.features.map((step) => step.plan_step_id ?? step.feature_id)
    : []);
  const residualStep = suggestedRoute?.route_source === "calculation" && suggestedRoute.cut_ref
    ? suggestedRoute.features.find((step) => step.operation_code === "review" && Number(step.exact_volume_mm3) > 0)
    : undefined;
  const setupReport = result?.report?.setup_reference;
  const residualReview = result?.report?.step_residual_review;
  const residualPct = result?.report?.recognition?.volume_balance?.residual_ratio_pct;
  const setupResidualStep = setupReport?.status === "compared"
    && result?.report?.mesh_route?.cut_ref === suggestedRoute?.cut_ref ? residualStep : undefined;
  const csgIds = new Map(features.flatMap((feature) =>
    feature.type === "CSG_FEATURE" && feature.enabled ? [[feature.feature_id, feature.id] as const] : [],
  ));
  const showSteps = (ids: readonly string[]) => {
    const state = useConstructorStore.getState();
    const route = state.suggestedRoute;
    const first = route?.features.find((step) =>
      ids.includes(step.plan_step_id ?? step.feature_id ?? ""),
    );
    if (first && state.selectedRouteFeature !== first) state.toggleRouteFeatureSelection(first);
    setLinkedSteps(ids);
    setView("plan");
  };
  const incomplete = Boolean(separate?.missing.length || result?.missing_normatives?.length);
  const knownCost = separate?.full.unit ?? result?.production_cost_per_part;
  const reasons = [...new Set([...(separate?.missing ?? []), ...(result?.missing_normatives ?? [])])];
  const warnings = result?.warnings?.filter((warning) => !reasons.includes(warning)) ?? [];
  const materialDelta =
    result?.material_cost != null && baseResult?.material_cost != null
      ? moneyDelta(result.material_cost, baseResult.material_cost)
      : undefined;
  const coopDelta =
    result && baseResult
      ? moneyDelta(
          result.cooperation_cost ?? "0",
          baseResult.cooperation_cost ?? "0",
        )
      : undefined;
  const timeDelta =
    result && baseResult
      ? numDelta(result.machine_time_min, baseResult.machine_time_min)
      : undefined;

  return (
    <section aria-label="Расчёт изготовления" className="space-y-3">
      <h3 className="text-sm font-semibold">Расчёт изготовления</h3>
      {residualStep && (
        <button type="button" className="rounded border px-2 py-1 text-xs font-medium text-blue-800"
          onClick={() => {
            useConstructorStore.getState().showRouteCut(residualStep);
            setView("plan");
          }}>
          Показать остаток
        </button>
      )}
      {request && result?.calculation_version && residualReview && residualPct != null && (
        <StepResidualReviewPanel key={result.calculation_version} request={request}
          version={result.calculation_version} review={residualReview} residualPct={residualPct} />
      )}
      {hasUnverifiedMachiningNorms(result?.rates_snapshot) && (
        <p className="text-xs text-zinc-600">Нормы требуют подтверждения производственными данными.</p>
      )}
      <div className="flex gap-2 border-b" aria-label="Представление расчёта">
        {(["charges", "plan"] as const).map((item) => (
          <button key={item} type="button" aria-pressed={view === item}
            className="border-b-2 border-transparent px-1 pb-1.5 text-xs text-muted-foreground aria-pressed:border-primary aria-pressed:font-semibold aria-pressed:text-foreground"
            onClick={() => { setLinkedSteps([]); setView(item); }}>
            {item === "charges" ? "Начисления" : "План обработки"}
          </button>
        ))}
      </div>
      {result?.report?.route_ledger && <RouteLedgerTable
        ledger={result.report.route_ledger}
        canSelect={(id) => activeStepIds.has(id) || csgIds.has(id)}
        onSelect={(id) => {
          const featureId = csgIds.get(id);
          if (featureId) setSelectedFeatureId(featureId);
          else showSteps([id]);
        }}
      />}
      {view === "plan" ? (
        <>
          {setupReport && (
            <SetupReferencePanel report={setupReport}
              canSelect={(id) => activeStepIds.has(id)} onSelect={showSteps}
              onShowResidual={setupResidualStep ? (id) =>
                useConstructorStore.getState().showRouteCut(setupResidualStep, id) : undefined} />
          )}
          {result?.report?.step_tool_access && (
            <StepToolAccessResult report={result.report.step_tool_access} />
          )}
          <RouteTimeline result={result} linkedSteps={linkedSteps} chargesForStep={chargesForStep}
            onOpenCharge={(key) => {
              targetCharge.current = key;
              setExpandedOpKey(key);
              setView("charges");
            }} />
          {shaft && <ShaftRouteEditor key={result?.calculation_version} shaft={shaft} />}
        </>
      ) : (
        <div className="space-y-3">
          {result && incomplete && (
            <section className="space-y-1 rounded-md border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
              <p className="font-semibold">Неполный расчёт</p>
              {result.price_per_part != null && (
                <p>Предварительная цена за деталь {formatCharge(result.price_per_part)}</p>
              )}
              {knownCost != null && (
                <p>Учтённые затраты на деталь {formatCharge(knownCost)}</p>
              )}
              {reasons.map((reason) => (
                <p key={reason}>{reason}</p>
              ))}
            </section>
          )}
          <WhatIfPanel request={request} result={result} />
          {separate && (
            <div className="space-y-3">
              {shaft && (
                <ShaftCostNormsEditor key={result?.calculation_version} shaft={shaft}
                  report={separate} materialIsoGroup={request?.material.iso_group} onSave={onRecalculate} />
              )}
              <SeparateCostLevels report={separate} />
              {[...separateGroups].map(([key, lines]) => {
                const first = lines[0];
                const stepId = first.step_id;
                const time = separate.time.find((row) => row.step_id === stepId && row.is_setup === first.is_setup);
                const known = lines.filter((line) => line.amount.unit != null);
                const cents = known.reduce((sum, line) => sum + Math.round(100 * Number(line.amount.unit)), 0);
                const title = time?.title ?? first.title;
                const open = expandedOpKey === key;
                return (
                  <div key={key} className="space-y-1 border-b pb-1">
                    <button id={`charge-${key}`} type="button" aria-expanded={open}
                      className="flex w-full items-start justify-between gap-2 rounded px-1 py-1 text-left text-xs hover:bg-muted"
                      onClick={() => setExpandedOpKey(open ? null : key)}>
                      <span>{open ? "▾ " : "▸ "}{title}
                        {time && (time.minutes_per_part != null || time.minutes_per_batch != null) && (
                          <span className="block text-muted-foreground">
                            {time.minutes_per_part != null ? `${time.minutes_per_part} мин/дет` : `${time.minutes_per_batch} мин/партия`}
                          </span>
                        )}
                      </span>
                      <span className="shrink-0 text-right">
                        {formatCharge(known.length ? cents / 100 : null)}
                        {known.length < lines.length && <span className="block text-amber-800">Ожидает данных</span>}
                      </span>
                    </button>
                    {open && (
                      <>
                        <ChargeDetails
                          charges={lines.map((line) => ({ ...line, amount: line.amount.unit }))}
                          times={time && (time.minutes_per_part != null || time.minutes_per_batch != null) ? [{
                            title: `Нормы маршрута${separate.norms ? ` №${separate.norms.version}` : ""}${time.is_setup ? " · на партию" : " · на деталь"}`,
                            minutes: Number(time.minutes_per_part ?? time.minutes_per_batch),
                          }] : null}
                        />
                        {stepId && activeStepIds.has(stepId) && (
                          <button type="button" onClick={() => showSteps([stepId])} className="px-1 text-xs text-blue-800 underline">
                            Показать переход
                          </button>
                        )}
                      </>
                    )}
                  </div>
                );
              })}
              <details className="rounded border p-2">
                <summary className="cursor-pointer text-sm font-medium">Ведомость начислений</summary>
                <div className="mt-3"><QuoteCostLedger report={separate} /></div>
              </details>
            </div>
          )}
          {error && (
            <p className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </p>
          )}
          {warnings.length > 0 && (
            <div className="space-y-1 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              {warnings.map((warning) => (
                <p key={warning}>⚠ {warning}</p>
              ))}
            </div>
          )}
          {!result && !error && !loading && (
            <p className="text-sm text-zinc-500">
              Выберите материал — расчёт обновляется автоматически при любом
              изменении.
            </p>
          )}
          {result && !separate && (
            <div className="space-y-2">
              {result.floor_price_per_part != null && (
                <Row
                  label="Пол цены (переменные)"
                  value={`${result.floor_price_per_part} ₽`}
                />
              )}
              {result.floor_price_per_part != null &&
                result.price_per_part != null &&
                parseFloat(result.price_per_part) <
                  parseFloat(result.floor_price_per_part) && (
                  <p className="rounded-md bg-red-50 px-2 py-1 text-xs text-red-700">
                    Цена ниже пола переменных издержек (демпинг) — согласуйте
                    пересмотр условий
                  </p>
                )}
              {result.margin_multiplier !== undefined &&
                result.margin_multiplier !== 1 && (
                  <p className="rounded-md bg-amber-50 px-2 py-1 text-xs text-amber-700">
                    Динамическая маржа: Kmargin ×{result.margin_multiplier} · загрузка
                    {result.bottleneck_group ? ` ${result.bottleneck_group}` : " группы"}{" "}
                    {result.capacity_utilization_percent?.toFixed(1) ?? "?"}% (APS)
                  </p>
                )}
              {result.detected_morphology != null && (
                <p className="rounded-md bg-blue-50 px-2 py-1 text-xs text-blue-700">
                  Морфология:{" "}
                  {result.detected_morphology === "ROTATIONAL_TURNING"
                    ? "тело вращения (токарная)"
                    : "корпусная (фрезерная)"}
                  {" · установов: "}
                  {result.required_setups_count ?? 1}
                  {result.requires_5axis ? " · нужна 4/5-я ось (или синусные тиски)" : ""}
                </p>
              )}
              <div className="my-2 border-t" />
              <div id="cb-material" className="space-y-2 scroll-mt-2">
                <Row label="Чистая масса" value={`${result.m_net_kg} кг`} />
                <Row label="Масса заготовки" value={`${result.m_gross_kg} кг`} />
                <Row label="Съём Vrem" value={`${result.v_removed_cm3} см³`} />
                {result.material_charges?.length ? (
                  <details className="text-sm">
                    <summary className="cursor-pointer">
                      Материал · {formatCharge(result.material_cost)}
                      {materialDelta && <DeltaText d={materialDelta} unit="₽" />}
                    </summary>
                    <ChargeDetails charges={result.material_charges} />
                  </details>
                ) : <Row label="Материал" value={formatCharge(result.material_cost)} delta={materialDelta} deltaUnit="₽" />}
                {result.tool_cost && parseFloat(result.tool_cost) > 0 && (
                  <Row label="Инструмент" value={`${result.tool_cost} ₽`} />
                )}
                {result.cooperation_cost &&
                  parseFloat(result.cooperation_cost) > 0 && (
                    <Row
                      label="Кооперация"
                      value={`${result.cooperation_cost} ₽`}
                      delta={coopDelta}
                      deltaUnit="₽"
                    />
                  )}
                <Row
                  label="Машинное время Tшт"
                  value={`${result.machine_time_min} мин`}
                  delta={timeDelta}
                  deltaUnit="мин"
                />
                <Row label="Наладка Tпз (на партию)" value={`${result.setup_time_min} мин`} />
                {result.production_cycle_working_days != null && (
                  <Row label="Расчётный цикл партии" value={`${result.production_cycle_working_days} раб. дн.`} />
                )}
              </div>
              {result.report?.capacity_load && (
                <details className="text-sm">
                  <summary className="cursor-pointer">Загрузка с учётом партии</summary>
                  <QuoteCapacityLoad load={result.report.capacity_load} />
                </details>
              )}
              {result.operations && result.operations.length > 0 && (
                <div className="pt-1">
                  <div className="mb-1 border-t" />
                  <div
                    id="cb-route"
                    className="mb-1 scroll-mt-2 text-xs font-medium text-zinc-500"
                  >Работы в смете</div>
                  {result.operations.map((operation, index) => {
                    const opKey = `${operation.code}#${index}`;
                    const isExpanded = expandedOpKey === opKey;
                    const isLinked = linkedOps.includes(operation);
                    const relatedIds = featureIdsForOperation(
                      operation,
                      features,
                    );
                    const isHoverLinked =
                      hoveredFeatureId != null &&
                      relatedIds.includes(hoveredFeatureId);
                    const stepIds = (operation.route_step_ids ?? []).filter((id) => activeStepIds.has(id));
                    const unpriced = operation.pending_reason && operation.machine_rate_per_min == null;
                    return (
                      <div key={opKey} className="space-y-1 border-b pb-1">
                        <button
                          id={`charge-${opKey}`}
                          type="button"
                          aria-expanded={isExpanded}
                          className={`flex w-full items-start justify-between gap-2 rounded px-1 py-1 text-left text-xs hover:bg-muted ${isLinked || isHoverLinked ? "bg-amber-50" : ""}`}
                          onClick={() => {
                            if (!isExpanded && relatedIds.length) setSelectedFeatureId(relatedIds[0]);
                            setExpandedOpKey(isExpanded ? null : opKey);
                          }}
                          onMouseEnter={() => setHoveredFeature(relatedIds[0] ?? null)}
                          onMouseLeave={() => setHoveredFeature(null)}
                        >
                          <span>
                            {isExpanded ? "▾ " : "▸ "}{operation.name}
                            {!unpriced && <span className="block text-muted-foreground">{operation.machine_time_min} мин/дет</span>}
                          </span>
                          <span className="shrink-0 text-right">
                            {formatCharge(unpriced ? null : (Math.round(Number(operation.cost) * 100)
                              + Math.round(Number(operation.tool_cost ?? 0) * 100)) / 100)}
                            {operation.pending_reason && <span className="block text-amber-800">Ожидает данных</span>}
                          </span>
                        </button>
                        {isExpanded && (
                          <>
                            {operation.pending_reason && <p className="px-1 text-xs text-amber-800">{operation.pending_reason}</p>}
                            {operation.charges ? (
                              <ChargeDetails charges={operation.charges} times={operation.time_lines} />
                            ) : !unpriced && (
                              <dl className="space-y-1 bg-muted/50 p-2 text-xs">
                                <div className="flex justify-between gap-2"><dt>Оборудование</dt><dd>{formatCharge(operation.cost)}</dd></div>
                                <div className="flex justify-between gap-2"><dt>Наладка на партию</dt><dd>{operation.setup_time_min} мин</dd></div>
                                {Number(operation.tool_cost) > 0 && <div className="flex justify-between gap-2"><dt>Инструмент</dt><dd>{formatCharge(operation.tool_cost ?? null)}</dd></div>}
                              </dl>
                            )}
                            {!!stepIds.length && (
                              <button type="button" className="px-1 text-xs text-blue-800 underline" onClick={() => showSteps(stepIds)}>
                                {stepIds.length > 1 ? "Показать переходы" : "Показать переход"}
                              </button>
                            )}
                          </>
                        )}
                      </div>
                    );
                  })}
                  {selectedFeature && linkedOps.length === 0 && (
                    <p className="mt-1 text-[11px] text-zinc-400">
                      Выбранная фича не добавляет отдельных операций маршрута
                      (входит в базовую геометрию)
                    </p>
                  )}
                </div>
              )}
              {result.cooperations && result.cooperations.length > 0 && (
                <div className="pt-1">
                  <div className="mb-1 border-t" />
                  <div
                    id="cb-coop"
                    className="mb-1 scroll-mt-2 text-xs font-medium text-zinc-500"
                  >
                    Кооперация
                  </div>
                  {result.cooperations.map((line, index) => (
                    <div
                      key={`${line.name}-${index}`}
                      className="flex items-baseline justify-between gap-2 py-0.5 text-xs"
                    >
                      <span className="text-zinc-600">{line.name}</span>
                      <span className="tabular-nums text-zinc-800">
                        {line.qty} {line.unit} · {line.cost} ₽
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {result && ladder.length > 0 && (
            <div className="border-t pt-2">
              <div className="mb-1 text-xs font-medium text-zinc-500">Цены по тиражам (за деталь)</div>
              {ladder.map((rung) => {
                const current = rung.batch_size === batchSize;
                return (
                  <div key={rung.batch_size}
                    className={`flex justify-between gap-2 py-0.5 text-xs ${current ? "font-semibold" : "text-zinc-600"}`}>
                    <span>{rung.batch_size} шт.
                      {current && <span className="ml-1 text-[10px] text-emerald-600">текущая</span>}
                    </span>
                    <span className="tabular-nums">
                      {rung.price_per_part == null ? "—" : `${rung.price_per_part} ₽`}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
