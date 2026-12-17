"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { AnaloguePanel } from "@/components/constructor/AnaloguePanel";
import { CooperationPicker } from "@/components/constructor/CooperationPicker";
import { CostBreakdown } from "@/components/constructor/CostBreakdown";
import { PriceStructurePie } from "@/components/constructor/PriceStructurePie";
import { QuoteReportPreview } from "@/components/quotes/QuoteReportPreview";
import { apiFetch } from "@/lib/api";
import { calculationSelectionRows } from "@/lib/quote-format";
import type {
  BaselineSnapshot,
  BatchPrice,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";
import { deltaTone, formatDelta, moneyDelta } from "@/lib/what-if";
import type { CooperationService } from "@/lib/types";
import { CALCULATION_MODE_LABELS, type CalculationMode, type CostPolicyVersion } from "@/lib/separate-cost";
import { useConstructorStore } from "@/stores/constructor";

const ZONE_BADGE: Record<string, string> = {
  GREEN: "bg-emerald-100 text-emerald-700",
  YELLOW: "bg-amber-100 text-amber-700",
  RED: "bg-red-100 text-red-700",
};

const TABS = [
  { value: "breakdown", label: "Смета" },
  { value: "structure", label: "Структура" },
  { value: "cooperation", label: "Кооперация" },
] as const;

/**
 * Правый док экономики (ТЗ CAD-Workbench, зона 4): фиксированный
 * KPI-хедер (цена/партия никогда не уезжают за экран) + вкладки
 * «Смета / Структура / Кооперация» с внутренним скроллом.
 */
export function EconomicsDock({
  result,
  loading,
  error,
  invalidRoughness,
  requiresGeometry,
  ladder,
  ladderError,
  batchSize,
  request,
  materialName,
  baseline,
  cooperationServices,
  token,
  onRecalculate,
}: {
  result: CalculationResult | null;
  loading: boolean;
  error: string | null;
  invalidRoughness: boolean;
  requiresGeometry: boolean;
  ladder: BatchPrice[];
  ladderError?: string | null;
  batchSize: number;
  request: CalculateRequest | null;
  materialName?: string;
  baseline: BaselineSnapshot | null;
  cooperationServices: CooperationService[];
  token: string | null;
  onRecalculate: () => void;
}) {
  const rightTab = useConstructorStore((s) => s.rightTab);
  const setRightTab = useConstructorStore((s) => s.setRightTab);
  const setLeftTab = useConstructorStore((s) => s.setLeftTab);
  const marginPercent = useConstructorStore((s) => s.marginPercent);
  const setMarginPercent = useConstructorStore((s) => s.setMarginPercent);
  const specialToolCost = useConstructorStore((s) => s.specialToolCost);
  const setSpecialToolCost = useConstructorStore((s) => s.setSpecialToolCost);
  const roughness = useConstructorStore((s) => s.surfaceRoughnessRa);
  const setRoughness = useConstructorStore((s) => s.setSurfaceRoughnessRa);
  const shaftRouteEdit = useConstructorStore((s) => s.shaftRouteEdit);
  const setShaftRouteEdit = useConstructorStore((s) => s.setShaftRouteEdit);
  const geometryMode = useConstructorStore((s) => s.mode);
  const setCalculationMode = useConstructorStore((s) => s.setCalculationMode);
  const costPolicyVersion = useConstructorStore((s) => s.costPolicyVersion);
  const setCostPolicyVersion = useConstructorStore((s) => s.setCostPolicyVersion);
  const capacityHorizonDays = useConstructorStore((s) => s.capacityHorizonDays);
  const setCapacityHorizonDays = useConstructorStore((s) => s.setCapacityHorizonDays);
  const [policies, setPolicies] = useState<CostPolicyVersion[] | null>(null);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const cooperationSelections = useConstructorStore(
    (s) => s.cooperationSelections,
  );
  const activeMode = request?.calculation_mode ?? "integral";

  useEffect(() => {
    if (!token || activeMode !== "separate") return;
    const controller = new AbortController();
    apiFetch<CostPolicyVersion[]>("/cost-policies", token, { signal: controller.signal })
      .then((rows) => { setPolicies(rows); setPolicyError(null); })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setPolicyError(err instanceof Error ? err.message : "Ошибка загрузки политики.");
      });
    return () => controller.abort();
  }, [token, activeMode]);
  const priceDelta =
    result?.price_per_part != null && baseline?.result.price_per_part != null
      ? moneyDelta(result.price_per_part, baseline.result.price_per_part)
      : undefined;
  const separate = result?.report?.separate_cost;
  const selection = result?.calculation_selection;
  const machineTime =
    separate ? result?.machine_time_per_unit_min ?? null
      : result?.machine_time_per_unit_min ?? result?.machine_time_min ?? null;
  const materialShare =
    result?.price_per_part != null &&
    parseFloat(result.price_per_part) > 0 &&
    result.material_cost != null
      ? (parseFloat(result.material_cost) /
          parseFloat(result.price_per_part)) *
        100
      : null;
  const coopCount = Object.keys(cooperationSelections).length;
  const separateAvailable = geometryMode !== "MODEL" && Boolean(result?.report?.stepped_shaft);

  return (
    <div className="flex h-full min-h-0 w-80 flex-col overflow-hidden border-l bg-background lg:w-96">
      {/* KPI Summary Header — нескроллящийся */}
      <div className="shrink-0 border-b bg-muted/30 p-4">
        {loading && (
          <p className="mb-1 text-[11px] text-zinc-400">пересчёт…</p>
        )}
        {error && (
          <p className="mb-2 rounded-md border border-red-200 bg-red-50 px-2 py-1 text-xs text-red-700">
            {error}
          </p>
        )}
        {ladderError && !error && (
          <p role="status" className="mb-2 text-xs text-amber-800">Лестница тиражей недоступна. {ladderError}</p>
        )}
        {error && shaftRouteEdit && !invalidRoughness && (
          <button type="button" className="mb-2 text-xs underline"
            onClick={() => setShaftRouteEdit(null)}>
            Восстановить автоматический маршрут
          </button>
        )}
        {!result && !loading && !error && (
          <p className="text-sm text-zinc-500">
            {requiresGeometry
                ? "Для расчёта нужна замкнутая модель детали."
              : "Выберите материал — расчёт обновляется автоматически."}
          </p>
        )}
        {selection && (
          <details className="mb-2 text-xs">
            <summary className="cursor-pointer font-medium">Модель расчёта</summary>
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1">
              {calculationSelectionRows(selection).map(([label, value], index) => (
                <div className="contents" key={`${label}-${index}`}>
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
          </details>
        )}
        {result && (
          <>
            <div className="text-[11px] text-zinc-500">
              {result.missing_normatives?.length && !separate ? "Предварительная цена КП за 1 шт" : "Цена КП за 1 шт"}
            </div>
            <div className="flex flex-wrap items-baseline gap-2">
              <span className="text-2xl font-bold tabular-nums">
                {result.price_per_part == null ? "—" : `${result.price_per_part} ₽`}
              </span>
              {priceDelta && deltaTone(priceDelta) !== "flat" && (
                <span
                  className={`text-xs tabular-nums ${
                    deltaTone(priceDelta) === "up"
                      ? "text-red-600"
                      : "text-emerald-600"
                  }`}
                >
                  Δ {formatDelta(priceDelta, "₽")}
                </span>
              )}
            </div>
            <div className="text-sm text-zinc-600">
              Итого за партию:{" "}
              <span className="font-semibold tabular-nums">
                {result.batch_total_price == null ? "—" : `${result.batch_total_price} ₽`}
              </span>
            </div>
            <div className="mt-2 grid grid-cols-3 gap-2 text-center">
              <div className="rounded-md bg-white p-1.5" title="Машинное время на деталь">
                <div className="text-[10px] text-zinc-400">Tшт, мин</div>
                <div className="text-sm font-semibold tabular-nums">
                  {machineTime != null ? machineTime.toFixed(1) : "—"}
                </div>
              </div>
              <div
                className="rounded-md bg-white p-1.5"
                title="Доля материала в цене"
              >
                <div className="text-[10px] text-zinc-400">Материал</div>
                <div className="text-sm font-semibold tabular-nums">
                  {materialShare != null
                    ? `${materialShare.toFixed(0)}%`
                    : "—"}
                </div>
              </div>
              <div
                className="rounded-md bg-white p-1.5"
                title="Производственный цикл и загрузка мощностей (APS)"
              >
                <div className="text-[10px] text-zinc-400">Цикл, р.дн.</div>
                <div className="flex items-center justify-center gap-1">
                  <span className="text-sm font-semibold tabular-nums">
                    {result.production_cycle_working_days ?? "—"}
                  </span>
                  {result.capacity_zone &&
                    ZONE_BADGE[result.capacity_zone] && (
                      <span
                        className={`rounded px-1 text-[9px] font-semibold ${ZONE_BADGE[result.capacity_zone]}`}
                        title={result.capacity_zone_title ?? result.capacity_zone}
                      >
                        {result.capacity_zone}
                      </span>
                    )}
                </div>
              </div>
            </div>
          </>
        )}
        <QuoteReportPreview
          request={request}
          result={result}
          material={materialName}
          loading={loading}
          error={error}
        />
        <div className="mt-2 space-y-1 text-xs">
          <label className="flex items-center justify-between gap-2">
            Режим расчёта
            <select value={activeMode} className="max-w-full rounded border bg-white px-2 py-1"
              onChange={(event) => setCalculationMode(event.target.value as CalculationMode)}>
              <option value="integral">{CALCULATION_MODE_LABELS.integral}</option>
              <option value="separate" disabled={!separateAvailable && activeMode !== "separate"}>
                {CALCULATION_MODE_LABELS.separate}
              </option>
            </select>
          </label>
          {!separateAvailable && activeMode === "integral" && (
            <div className="space-y-1 text-zinc-600">
              <p>Раздельный режим доступен для распознанного ступенчатого вала T1 без дополнительных элементов. Задайте геометрию на вкладке SCAD и выберите материал.</p>
              {geometryMode !== "MODEL" && Boolean(request?.features.length) && (
                <button type="button" className="text-sky-800 underline underline-offset-2" onClick={() => setLeftTab("tree")}>
                  Проверить дополнительные элементы в «Конструктиве»
                </button>
              )}
            </div>
          )}
          {activeMode === "separate" && (
            <>
              <label className="flex items-center justify-between gap-2">
                Политика
                <select value={costPolicyVersion ?? ""} className="max-w-48 rounded border bg-white px-2 py-1"
                  onChange={(event) => setCostPolicyVersion(event.target.value ? Number(event.target.value) : null)}>
                  <option value="">Последняя версия</option>
                  {costPolicyVersion != null && !policies?.some((policy) => policy.version === costPolicyVersion) && (
                    <option value={costPolicyVersion}>Версия №{costPolicyVersion}</option>
                  )}
                  {policies?.map((policy) => (
                    <option key={policy.version} value={policy.version}>№{policy.version} · {policy.name}</option>
                  ))}
                </select>
              </label>
              {policyError && <p role="alert" className="text-red-700">{policyError}</p>}
              {!policyError && policies?.length === 0 && (
                <p className="text-zinc-600">
                  Для итоговой цены администратор публикует{" "}
                  <Link href="/rates#cost-policies" className="text-sky-800 underline underline-offset-2">политику раздельного расчёта</Link>.
                </p>
              )}
              <label className="flex items-center justify-between gap-2">
                Горизонт APS, дней
                <input type="number" min={1} max={365} step={1} value={capacityHorizonDays}
                  className="w-20 rounded border bg-white px-2 py-1 text-right tabular-nums"
                  onChange={(event) => {
                    const value = event.currentTarget.valueAsNumber;
                    if (Number.isInteger(value) && value >= 1 && value <= 365) setCapacityHorizonDays(value);
                  }} />
              </label>
            </>
          )}
        </div>
        {/* Маржа и спец-инструмент: влияют на цену — рядом с KPI */}
        <div className="mt-2 grid grid-cols-2 gap-2">
          <label className="flex items-center gap-1.5 text-[11px] text-zinc-500">
            {activeMode === "separate" ? "Наценка, %" : "Маржа, %"}
            <input
              type="number"
              min={0}
              step={0.5}
              value={marginPercent}
              onChange={(event) => setMarginPercent(event.target.value)}
              className="h-8 w-16 rounded-md border border-input bg-transparent px-1.5 text-xs tabular-nums"
            />
          </label>
          <label className="flex items-center gap-1.5 text-[11px] text-zinc-500">
            Спец-инстр., ₽
            <input
              type="number"
              min={0}
              step={10}
              title="Уникальный специнструмент: 100% стоимости на партию"
              value={specialToolCost}
              onChange={(event) =>
                setSpecialToolCost(event.target.value || "0")
              }
              className="h-8 w-20 rounded-md border border-input bg-transparent px-1.5 text-xs tabular-nums"
            />
          </label>
          <label className="flex items-center gap-1.5 text-[11px] text-zinc-500">
            Ra, мкм
            <input
              type="number"
              min={0}
              max={25}
              step="any"
              value={roughness}
              aria-invalid={invalidRoughness}
              placeholder="—"
              onChange={(event) => setRoughness(event.target.value)}
              className="h-8 w-20 rounded-md border border-input bg-transparent px-1.5 text-xs tabular-nums"
            />
          </label>
        </div>
      </div>

      {/* Вкладки аналитики */}
      <div className="grid shrink-0 grid-cols-3 border-b">
        {TABS.map((tab) => (
          <button
            key={tab.value}
            type="button"
            onClick={() => setRightTab(tab.value)}
            className={`flex items-center justify-center gap-1 px-2 py-2 text-xs font-medium transition-colors ${
              rightTab === tab.value
                ? "border-b-2 border-zinc-900 text-zinc-900"
                : "text-zinc-500 hover:bg-zinc-50"
            }`}
          >
            {tab.label}
            {tab.value === "cooperation" && coopCount > 0 && (
              <span className="rounded bg-zinc-900 px-1 text-[10px] text-white">
                {coopCount}
              </span>
            )}
          </button>
        ))}
      </div>

      {/* Контент вкладки — единственный скролл правой панели */}
      <div className="min-h-0 flex-1 overflow-y-auto p-3">
        {rightTab === "breakdown" && (
          <CostBreakdown
            result={result}
            loading={loading}
            error={null}
            ladder={ladder}
            batchSize={batchSize}
            request={request}
            baseline={baseline}
            onRecalculate={onRecalculate}
          />
        )}
        {rightTab === "structure" && (
          <div className="space-y-3">
            {result && request ? (
              <PriceStructurePie
                result={result}
                request={request}
                baseline={baseline}
              />
            ) : (
              <p className="text-sm text-zinc-500">
                Структура цены появится после расчёта.
              </p>
            )}
            <section className="space-y-2 rounded-xl border bg-white p-3">
              <h3 className="text-sm font-semibold">Аналоги</h3>
              <AnaloguePanel request={request} token={token} />
            </section>
          </div>
        )}
        {rightTab === "cooperation" && (
          <section className="space-y-2 rounded-xl border bg-white p-3">
            <h3 className="text-sm font-semibold">
              Кооперация
              {coopCount > 0 && (
                <span className="ml-2 rounded bg-zinc-900 px-1.5 py-0.5 text-[10px] font-medium text-white">
                  {coopCount} на аутсорсе
                </span>
              )}
            </h3>
            <CooperationPicker services={cooperationServices} />
          </section>
        )}
      </div>
    </div>
  );
}
