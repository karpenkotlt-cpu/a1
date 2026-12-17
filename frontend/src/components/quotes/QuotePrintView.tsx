"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { DrawingRequirementsSummary } from "@/components/quotes/DrawingRequirementsSummary";
import { QuoteCapacityLoad } from "@/components/quotes/QuoteCapacityLoad";
import { QuoteCostLedger, SeparateCostLevels, SeparateCostTimes } from "@/components/quotes/QuoteCostLedger";
import { QuoteCuttingModes } from "@/components/quotes/QuoteCuttingModes";
import { useSavedQuote } from "@/components/quotes/use-saved-quote";
import { QuoteShaftRoute } from "@/components/quotes/QuoteShaftRoute";
import { QuoteTimePlan } from "@/components/quotes/QuoteTimePlan";
import { StockComparison } from "@/components/quotes/StockComparison";
import { StockProcurement } from "@/components/quotes/StockProcurement";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type {
  CalculateRequest,
  T1Dimensions,
  T2Dimensions,
  T3Dimensions,
  T4Dimensions,
  T5Dimensions,
} from "@/lib/constructor-types";
import { KIM_BADGE, scrapLossPerUnit } from "@/lib/go-no-go";
import { formatDate, formatMoney, quoteReportSections, reportNumber } from "@/lib/quote-format";
import { formatDelta, moneyDelta, numDelta } from "@/lib/what-if";
import type { QuoteDecision, QuoteDetail } from "@/lib/types";

const cellBorder = "border border-zinc-400 px-2 py-1";

const VERDICT_STYLES: Record<QuoteDecision["code"], string> = {
  GO: "border-emerald-700 bg-emerald-50 text-emerald-900 print:bg-white",
  ATTENTION: "border-amber-600 bg-amber-50 text-amber-900 print:bg-white",
  NO_GO: "border-red-700 bg-red-50 text-red-900 print:bg-white",
};

function scadEnvelope(request: CalculateRequest): string {
  // MODEL-КП: габариты берём из модели (печатаются в блоке модели)
  if (!request.base_template) return "3D-модель";
  // base_template.type/dimensions — не discriminated union: сужаем кастом
  const { type, dimensions } = request.base_template;
  if (type === "T1_STEPPED_SHAFT" || type === "T2_BUSHING") {
    const steps =
      type === "T1_STEPPED_SHAFT"
        ? (dimensions as T1Dimensions).steps
        : (dimensions as T2Dimensions).outer_steps;
    const d = Math.max(...steps.map((s) => s.diameter));
    const l = steps.reduce((acc, s) => acc + s.length, 0);
    return `Ø${Math.round(d)} × ${Math.round(l)} мм`;
  }
  if (type === "T3_FLANGE") {
    const flange = dimensions as T3Dimensions;
    return `Ø${flange.outer_diameter} × ${flange.thickness} мм`;
  }
  const box = dimensions as T4Dimensions | T5Dimensions;
  return `${box.length} × ${box.width} × ${box.height} мм`;
}

function scadCodePreview(code: string, maxLines: number): string {
  const lines = code.split(/\r?\n/);
  const head = lines.slice(0, maxLines).join("\n");
  return lines.length > maxLines
    ? `${head}\n… всего ${lines.length} строк (модель сохранена в КП полностью)`
    : head;
}

/** P2 «Что-если»: строка дельты для печатного блока сравнения. */
function printDelta(
  current: string | null,
  base: string | null,
  unit: "₽" | "мин" | "шт",
): string {
  if (current == null || base == null) return "—";
  const d =
    unit === "₽"
      ? moneyDelta(current, base)
      : numDelta(Number(current), Number(base));
  return formatDelta(d, unit);
}

/** Блок 3: компактный SVG-эскиз детали с габаритными размерами. */
function PartSketch({ request }: { request: CalculateRequest }) {
  const template = request.base_template;
  if (!template) {
    return (
      <div className="flex h-40 items-center justify-center rounded border border-dashed border-zinc-300 text-xs text-zinc-500">
        3D-модель (MODEL-режим) · {scadEnvelope(request)}
      </div>
    );
  }
  const { type, dimensions } = template;
  let profile: { width: number; height: number; steps: number[][] } | null =
    null;
  let caption = "";
  if (type === "T1_STEPPED_SHAFT" || type === "T2_BUSHING") {
    const steps =
      type === "T1_STEPPED_SHAFT"
        ? (dimensions as T1Dimensions).steps
        : (dimensions as T2Dimensions).outer_steps;
    const totalL = steps.reduce((acc, s) => acc + s.length, 0);
    const dMax = Math.max(...steps.map((s) => s.diameter));
    profile = {
      width: totalL,
      height: dMax,
      steps: steps.map((s) => [s.diameter, s.length]),
    };
    caption = `Ø${Math.round(dMax)} × ${Math.round(totalL)} мм`;
  } else if (type === "T3_FLANGE") {
    const flange = dimensions as T3Dimensions;
    profile = { width: flange.thickness, height: flange.outer_diameter, steps: [[flange.outer_diameter, flange.thickness]] };
    caption = `Ø${flange.outer_diameter} × ${flange.thickness} мм`;
  } else {
    const box = dimensions as T4Dimensions | T5Dimensions;
    profile = { width: box.length, height: box.height, steps: [[box.height, box.length]] };
    caption = `${box.length} × ${box.width} × ${box.height} мм`;
  }
  const W = 340;
  const H = 130;
  const pad = 26;
  const scale = Math.min(
    (W - 2 * pad) / profile.width,
    (H - 2 * pad) / profile.height,
  );
  const originY = H / 2;
  let x = pad;
  const rects: React.ReactNode[] = [];
  profile.steps.forEach(([d, len], i) => {
    const r = (d * scale) / 2;
    const w = len * scale;
    rects.push(
      <rect
        key={i}
        x={x}
        y={originY - r}
        width={w}
        height={2 * r}
        fill="url(#hatch)"
        stroke="black"
        strokeWidth={1}
      />,
    );
    x += w;
  });
  const totalW = profile.width * scale;
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      className="w-full"
      role="img"
      aria-label={`Эскиз: ${caption}`}
    >
      <defs>
        <pattern
          id="hatch"
          width="6"
          height="6"
          patternTransform="rotate(45)"
          patternUnits="userSpaceOnUse"
        >
          <line x1="0" y1="0" x2="0" y2="6" stroke="#a1a1aa" strokeWidth="1" />
        </pattern>
      </defs>
      {rects}
      {/* ось вращения / база */}
      <line
        x1={pad - 8}
        y1={originY}
        x2={pad + totalW + 8}
        y2={originY}
        stroke="#71717a"
        strokeDasharray="8 3"
        strokeWidth={0.8}
      />
      {/* габаритная длина */}
      <line
        x1={pad}
        y1={H - 8}
        x2={pad + totalW}
        y2={H - 8}
        stroke="black"
        strokeWidth={0.8}
        markerStart=""
      />
      <text x={pad + totalW / 2} y={H - 12} textAnchor="middle" fontSize={9}>
        {caption}
      </text>
    </svg>
  );
}

/** Блок 1: баннер-вердикт + ключевые реквизиты. */
function VerdictBanner({
  detail,
  verdict,
}: {
  detail: QuoteDetail;
  verdict: QuoteDecision;
}) {
  const { request } = detail;
  return (
    <section
      className={`mt-4 rounded-md border-2 p-4 print:break-inside-avoid ${VERDICT_STYLES[verdict.code]}`}
    >
      <div className="flex items-baseline justify-between gap-4">
        <span className="text-lg font-extrabold tracking-wide">
          {verdict.title}
        </span>
        <span className="text-xs">
          Лист принятия решения Go / No-Go · совещание руководства
        </span>
      </div>
      {verdict.reasons.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs">
          {verdict.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      <table className="mt-3 w-full border-collapse text-xs">
        <tbody>
          <tr>
            <td className={`${cellBorder} w-32 bg-zinc-50 print:bg-white`}>
              № расчёта
            </td>
            <td className={cellBorder}>
              КП-{detail.id} · проект {detail.project_id}
            </td>
            <td className={`${cellBorder} w-24 bg-zinc-50 print:bg-white`}>
              Дата
            </td>
            <td className={cellBorder}>{formatDate(detail.created_at)}</td>
          </tr>
          <tr>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Деталь
            </td>
            <td className={cellBorder}>{detail.name}</td>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Материал
            </td>
            <td className={cellBorder}>
              ISO {request.material.iso_group} ·{" "}
              {formatMoney(request.material.cost_per_kg)} ₽/кг
            </td>
          </tr>
          <tr>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Партия
            </td>
            <td className={cellBorder}>{detail.batch_size} шт.</td>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Габарит
            </td>
            <td className={cellBorder}>{scadEnvelope(request)}</td>
          </tr>
        </tbody>
      </table>
    </section>
  );
}

/** Блок 2: экономическая матрица решения (4 карточки + интерактив маржи). */
function EconomicsMatrix({
  detail,
  production,
  marginPct,
  customerPrice,
  onMarginChange,
  onPriceChange,
}: {
  detail: QuoteDetail;
  production: number;
  marginPct: number;
  customerPrice: string;
  onMarginChange: (margin: number) => void;
  onPriceChange: (price: string) => void;
}) {
  const { request, result } = detail;
  const machineCost = (result.operations ?? []).reduce(
    (acc, op) => acc + parseFloat(op.cost),
    0,
  );
  const floor =
    result.floor_price_per_part != null
      ? parseFloat(result.floor_price_per_part)
      : null;
  const targetPrice = production * (1 + marginPct / 100);
  const customer = parseFloat(customerPrice);
  const hasCustomer = customerPrice.trim() !== "" && Number.isFinite(customer);
  const profit = hasCustomer ? customer - production : null;
  const loss = profit != null && floor != null && customer < floor;
  const n = detail.batch_size;

  const card =
    "rounded-md border border-zinc-400 p-3 text-xs print:break-inside-avoid";
  return (
    <section className="mt-6">
      <h2 className="mb-1 font-semibold">
        Экономическая матрица решения (на 1 шт / на партию {n} шт.)
      </h2>
      <div className="grid grid-cols-2 gap-3">
        <div className={card}>
          <p className="mb-1 font-semibold">
            1. Прямая цеховая себестоимость
          </p>
          <table className="w-full">
            <tbody>
              <tr>
                <td>Материал (с учётом стружки)</td>
                <td className="text-right tabular-nums">
                  {formatMoney(result.material_cost)}
                </td>
              </tr>
              <tr>
                <td>Машинное время (маршрут)</td>
                <td className="text-right tabular-nums">
                  {formatMoney(String(machineCost.toFixed(2)))}
                </td>
              </tr>
              <tr>
                <td>Инструмент (корзины)</td>
                <td className="text-right tabular-nums">
                  {formatMoney(result.tool_cost ?? "0")}
                </td>
              </tr>
              <tr>
                <td>Кооперация</td>
                <td className="text-right tabular-nums">
                  {formatMoney(result.cooperation_cost ?? "0")}
                </td>
              </tr>
              <tr className="border-t border-zinc-400 font-semibold">
                <td>Итого / на партию, ₽</td>
                <td className="text-right tabular-nums">
                  {formatMoney(String(production.toFixed(2)))} /{" "}
                  {formatMoney(String((production * n).toFixed(2)))}
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div className={card}>
          <p className="mb-1 font-semibold">2. Стоимость наладки (ПЗВ)</p>
          <table className="w-full">
            <tbody>
              <tr>
                <td>Установов, шт.</td>
                <td className="text-right tabular-nums">
                  {result.setup_count ?? 1}
                </td>
              </tr>
              <tr>
                <td>Tпз на партию, мин</td>
                <td className="text-right tabular-nums">
                  {result.setup_time_total_min ?? result.setup_time_min}
                </td>
              </tr>
              <tr>
                <td>Доля наладки в 1 детали, ₽</td>
                <td className="text-right tabular-nums">
                  {formatMoney(result.setup_cost_share_per_unit ?? "0")}
                </td>
              </tr>
              <tr>
                <td>Переустановки, мин/шт</td>
                <td className="text-right tabular-nums">
                  {result.aux_setup_time_per_unit_min ?? 0}
                </td>
              </tr>
            </tbody>
          </table>
          <p className="mt-1 text-[10px] text-zinc-600">
            Малая партия дорогая из-за ПЗВ: наладка делится на {n} шт.
          </p>
        </div>

        <div className={`${card} ${floor != null ? "" : "opacity-60"}`}>
          <p className="mb-1 font-semibold">
            3. Цена отсечения (точка безубыточности)
          </p>
          {floor != null ? (
            <table className="w-full">
              <tbody>
                <tr>
                  <td>Ниже этой цены — убыток, ₽/шт</td>
                  <td className="text-right font-bold tabular-nums">
                    {formatMoney(String(floor.toFixed(2)))}
                  </td>
                </tr>
                <tr>
                  <td>На партию, ₽</td>
                  <td className="text-right tabular-nums">
                    {formatMoney(String((floor * n).toFixed(2)))}
                  </td>
                </tr>
              </tbody>
            </table>
          ) : (
            <p>Пол переменных издержек не рассчитан</p>
          )}
        </div>

        <div className={card}>
          <p className="mb-1 font-semibold">
            4. Цена с целевой рентабельностью и маржа
          </p>
          <label className="block">
            <span className="text-[10px] text-zinc-600">
              Целевая маржа: {marginPct}%
            </span>
            <input
              type="range"
              min={0}
              max={200}
              step={0.01}
              value={marginPct}
              onChange={(event) => onMarginChange(Number(event.target.value))}
              className="w-full print:hidden"
            />
          </label>
          <table className="w-full">
            <tbody>
              <tr>
                <td>Цена при марже {marginPct}%, ₽/шт</td>
                <td className="text-right font-semibold tabular-nums">
                  {formatMoney(String(targetPrice.toFixed(2)))}
                </td>
              </tr>
              <tr>
                <td>
                  Проходная цена клиента, ₽/шт{" "}
                  <input
                    type="number"
                    min={0}
                    step={0.01}
                    value={customerPrice}
                    onChange={(event) => onPriceChange(event.target.value)}
                    placeholder="—"
                    className="w-24 rounded border border-zinc-300 px-1 print:hidden"
                  />
                </td>
                <td className="text-right tabular-nums">
                  {hasCustomer ? formatMoney(customer.toFixed(2)) : "—"}
                </td>
              </tr>
              {hasCustomer && profit != null && (
                <tr
                  className={`font-bold ${loss ? "text-red-700" : profit >= 0 ? "text-emerald-700" : "text-red-700"}`}
                >
                  <td>
                    {loss ? "УБЫТОК" : "Маржинальная прибыль"} / на партию, ₽
                  </td>
                  <td className="text-right tabular-nums">
                    {formatMoney(String(profit.toFixed(2)))} /{" "}
                    {formatMoney(String((profit * n).toFixed(2)))}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
      <p className="mt-2 text-[10px] text-zinc-600">
        Расчётная цена КП {formatMoney(result.price_per_part)} ₽/шт (маржа
        расчёта {String(request.margin_percent)}%) · норма-часы и цены
        зафиксированы снапшотом ставок на дату КП.
      </p>
    </section>
  );
}

/** Блок 3: эскиз + материальный баланс (КИМ). */
function MaterialBalance({ detail }: { detail: QuoteDetail }) {
  const { request, result } = detail;
  const scrap = scrapLossPerUnit(request, result);
  const kim = result.kim ?? null;
  const stock =
    result.standard_stock_diameter_mm != null && result.blank_length_mm != null
      ? `Круг Ø${result.standard_stock_diameter_mm} мм, L=${result.blank_length_mm} мм`
      : "Плита / заготовка по припуску";
  const rows: [string, string][] = [
    ["Выбранный прокат (ГОСТ)", stock],
    ["Масса заготовки, кг", String(result.blank_weight_kg ?? result.m_gross_kg)],
    ["Чистая масса детали, кг", String(result.net_weight_kg ?? result.m_net_kg)],
    [
      "Отход в стружку, кг / ₽",
      scrap != null
        ? `${result.chip_weight_kg ?? (result.m_gross_kg - result.m_net_kg).toFixed(3)} кг / ${formatMoney(String(scrap.toFixed(2)))} ₽`
        : String(result.chip_weight_kg ?? "—"),
    ],
  ];
  return (
    <section className="mt-6 print:break-inside-avoid">
      <h2 className="mb-1 font-semibold">
        Эскиз детали и материальный баланс (КИМ)
      </h2>
      <div className="grid grid-cols-2 gap-3">
        <div className="rounded-md border border-zinc-400 p-2">
          <PartSketch request={request} />
        </div>
        <table className="h-fit w-full border-collapse text-sm">
          <tbody>
            {rows.map(([label, value]) => (
              <tr key={label}>
                <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
                  {label}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {value}
                </td>
              </tr>
            ))}
            <tr className="font-bold">
              <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
                КИМ (использование металла)
              </td>
              <td className={cellBorder}>
                <span className="tabular-nums">
                  {kim != null ? `${Math.round(kim * 100)}%` : "—"}
                </span>
                {kim != null && kim < KIM_BADGE && (
                  <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 print:bg-white print:border print:border-amber-600">
                    Повышенный расход металла в стружку
                  </span>
                )}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Блок 4: реализуемость, сроки (APS), смета, риски, решение совещания. */
function Feasibility({ detail }: { detail: QuoteDetail }) {
  const { result } = detail;
  const operations = result.operations ?? [];
  const totalCost = operations.reduce(
    (acc, op) => acc + parseFloat(op.cost),
    0,
  );
  const util = result.capacity_utilization_percent;
  return (
    <section className="mt-6">
      <h2 className="mb-1 font-semibold">
        Производственная реализуемость и сроки (APS)
      </h2>
      <table className="w-full border-collapse text-sm print:break-inside-avoid">
        <tbody>
          <tr>
            <td className={`${cellBorder} w-64 bg-zinc-50 print:bg-white`}>
              Машинное время, мин/шт
            </td>
            <td className={cellBorder}>
              {reportNumber(result.machine_time_per_unit_min ?? result.machine_time_min)}
            </td>
          </tr>
          <tr>
            <td className={`${cellBorder} w-64 bg-zinc-50 print:bg-white`}>
              Узкое место маршрута
            </td>
            <td className={cellBorder}>
              {result.bottleneck_group ?? "—"}
              {util != null &&
                ` · загрузка ${util.toFixed(1)}% · ${result.capacity_zone_title ?? ""}`}
            </td>
          </tr>
          <tr>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Межоперационное пролеживание
            </td>
            <td className={cellBorder}>
              +{result.inter_operation_hours ?? 0} раб. ч на партию
            </td>
          </tr>
          <tr>
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Плечо кооперации
            </td>
            <td className={cellBorder}>
              {result.cooperation_lead_days ?? 0} раб. дн.
            </td>
          </tr>
          <tr className="font-semibold">
            <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
              Производственный цикл партии
            </td>
            <td className={cellBorder}>
              ≈ {result.production_cycle_working_days ?? "—"} раб. дн. (1
              смена)
            </td>
          </tr>
        </tbody>
      </table>

      {operations.length > 0 && (
        <table className="mt-4 w-full border-collapse text-sm print:break-inside-avoid">
          <thead>
            <tr>
              <th className={`${cellBorder} text-left`}>Строка сметы</th>
              <th className={cellBorder}>Tшт, мин</th>
              <th className={cellBorder}>Tпз, мин</th>
              <th className={cellBorder}>Инстр., ₽</th>
              <th className={cellBorder}>Стоимость, ₽</th>
              <th className={cellBorder}>Доля, %</th>
            </tr>
          </thead>
          <tbody>
            {operations.map((op, index) => (
              <tr key={`${op.code}-${index}`}>
                <td className={cellBorder}>
                  {op.name}
                  {op.pending_reason && <span className="block text-xs">{op.pending_reason}</span>}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {op.machine_time_min}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {op.setup_time_min}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {formatMoney(op.tool_cost ?? "0")}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {op.pending_reason && op.machine_rate_per_min == null ? "—" : formatMoney(op.cost)}
                </td>
                <td className={`${cellBorder} text-right tabular-nums`}>
                  {totalCost > 0
                    ? ((parseFloat(op.cost) / totalCost) * 100).toFixed(1)
                    : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function DecisionBlock({ verdict }: { verdict: QuoteDecision }) {
  const box = "mr-1 inline-block h-3 w-3 border border-black align-middle";
  return (
    <section className="mt-6 rounded-md border-2 border-zinc-600 p-3 text-sm print:break-inside-avoid">
      <p className="font-semibold">
        Решение совещания:{" "}
        <span className="ml-2 font-normal">
          <span className={box} /> Взять в работу
        </span>
        <span className="ml-4 font-normal">
          <span className={box} /> Согласовать спецоснастку
        </span>
        <span className="ml-4 font-normal">
          <span className={box} /> Отклонить
        </span>
      </p>
      <div className="mt-4 flex gap-8 text-xs">
        <span>Подпись руководителя: ______________________</span>
        <span>Дата: «____» ______________ {new Date().getFullYear()} г.</span>
      </div>
      <p className="mt-2 text-[10px] text-zinc-600">
        Рекомендация системы: {verdict.title}
      </p>
    </section>
  );
}

function ComparisonSection({ detail }: { detail: QuoteDetail }) {
  const baseline = detail.baseline;
  if (!baseline) return null;
  const { request, result } = detail;
  const rows: [string, string, string, string][] = [
    [
      "Партия, шт",
      String(baseline.request.batch_size),
      String(request.batch_size),
      printDelta(
        String(request.batch_size),
        String(baseline.request.batch_size),
        "шт",
      ),
    ],
    [
      "Цена за деталь, ₽",
      formatMoney(baseline.result.price_per_part),
      formatMoney(result.price_per_part),
      printDelta(result.price_per_part, baseline.result.price_per_part, "₽"),
    ],
    [
      "Итого за партию, ₽",
      formatMoney(baseline.result.batch_total_price),
      formatMoney(result.batch_total_price),
      printDelta(
        result.batch_total_price,
        baseline.result.batch_total_price,
        "₽",
      ),
    ],
    [
      "Материал, ₽/дет",
      formatMoney(baseline.result.material_cost),
      formatMoney(result.material_cost),
      printDelta(result.material_cost, baseline.result.material_cost, "₽"),
    ],
    [
      "Машинное время Tшт, мин",
      String(baseline.result.machine_time_min),
      String(result.machine_time_min),
      printDelta(
        String(result.machine_time_min),
        String(baseline.result.machine_time_min),
        "мин",
      ),
    ],
    [
      "Кооперация, ₽/дет",
      formatMoney(baseline.result.cooperation_cost ?? "0"),
      formatMoney(result.cooperation_cost ?? "0"),
      printDelta(
        result.cooperation_cost ?? "0",
        baseline.result.cooperation_cost ?? "0",
        "₽",
      ),
    ],
  ];
  return (
    <section className="mt-6 print:break-inside-avoid">
      <h2 className="mb-1 font-semibold">
        Сравнение вариантов (что-если)
      </h2>
      <p className="mb-1 text-xs text-zinc-600">
        Базовый вариант: {baseline.name} · зафиксирован{" "}
        {formatDate(baseline.created_at)}
      </p>
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr>
            <th className={`${cellBorder} text-left`}>Показатель</th>
            <th className={cellBorder}>Базовый</th>
            <th className={cellBorder}>Текущий</th>
            <th className={cellBorder}>Δ</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, base, current, delta]) => (
            <tr key={label}>
              <td className={`${cellBorder} bg-zinc-50 print:bg-white`}>
                {label}
              </td>
              <td className={`${cellBorder} text-right tabular-nums`}>
                {base}
              </td>
              <td className={`${cellBorder} text-right tabular-nums`}>
                {current}
              </td>
              <td className={`${cellBorder} text-right tabular-nums`}>
                {delta}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Section({
  title,
  rows,
}: {
  title: string;
  rows: [string, string][];
}) {
  return (
    <section className="mt-6 print:break-inside-avoid">
      <h2 className="mb-1 font-semibold">{title}</h2>
      <table className="w-full border-collapse text-sm">
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <td className={`${cellBorder} w-64 bg-zinc-50 print:bg-white`}>
                {label}
              </td>
              <td className={cellBorder}>{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export default function QuotePrintView({ id }: { id: string }) {
  const router = useRouter();
  const includeStockOptions = useSearchParams().get("include_stock_options") === "1";
  const { detail, error, token } = useSavedQuote(id, "print");

  if (error) {
    return (
      <div className="min-h-screen bg-zinc-50 p-8">
        <p role="alert" className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">
          {error}
        </p>
      </div>
    );
  }

  if (!detail || !token) {
    return (
      <div role="status" className="min-h-screen bg-zinc-50 p-8 text-sm text-zinc-500">
        Загрузка…
      </div>
    );
  }

  return (
    <QuoteDocument
      key={detail.id}
      detail={detail}
      token={token}
      includeStockOptions={includeStockOptions}
      onBack={() => router.push("/quotes")}
    />
  );
}

function QuoteDocument({ detail, token, includeStockOptions, onBack }: {
  detail: QuoteDetail;
  token: string;
  includeStockOptions: boolean;
  onBack: () => void;
}) {
  const [marginPct, setMarginPct] = useState(() => Number(detail.margin_pct));
  const [customerPrice, setCustomerPrice] = useState(() => detail.target_price_per_unit ?? "");
  const [preview, setPreview] = useState<{
    key: string;
    decision: QuoteDecision | null;
    error: string | null;
  } | null>(null);
  const validPrice = customerPrice === "" || /^\d{1,10}(\.\d{1,2})?$/.test(customerPrice);
  const targetPrice = customerPrice === "" ? null : Number(customerPrice);
  const savedPrice = detail.target_price_per_unit === null ? null : Number(detail.target_price_per_unit);
  const changed = targetPrice !== savedPrice || marginPct !== Number(detail.margin_pct);
  const previewKey = validPrice && changed ? JSON.stringify([customerPrice, marginPct]) : null;
  const currentPreview = preview?.key === previewKey ? preview : null;
  const verdict = validPrice ? (changed ? currentPreview?.decision ?? null : detail.decision) : null;

  useEffect(() => {
    if (!previewKey) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      apiFetch<QuoteDecision>(`/quotes/${detail.id}/decision`, token, {
        method: "POST",
        body: { target_price_per_unit: customerPrice || null, margin_pct: marginPct },
        signal: controller.signal,
      })
        .then((decision) => {
          if (controller.signal.aborted) return;
          setPreview({ key: previewKey, decision, error: null });
        })
        .catch((err: unknown) => {
          if (controller.signal.aborted) return;
          setPreview({
            key: previewKey,
            decision: null,
            error: err instanceof Error ? err.message : "Ошибка расчёта вердикта",
          });
        });
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [previewKey, detail.id, token, customerPrice, marginPct]);

  const { request, result } = detail;
  const report = quoteReportSections(detail);
  const separate = result.report?.separate_cost;
  const shaft = result.report?.stepped_shaft;

  return (
    <div className="min-h-screen bg-zinc-100 print:bg-white">
      <div className="flex items-center justify-between px-6 py-3 print:hidden">
        <Button
          variant="outline"
          size="sm"
          onClick={onBack}
        >
          ← К расчётам
        </Button>
        <Button size="sm" disabled={!verdict} onClick={() => window.print()}>
          Печать / PDF
        </Button>
      </div>
      <div className="mx-auto mb-8 w-full max-w-[794px] bg-white p-10 text-black shadow print:max-w-none print:p-6 print:shadow-none">
        <header className="border-b-2 border-black pb-3">
          <h1 className="text-xl font-bold tracking-wide">
            {detail.status === "draft"
              ? "ЧЕРНОВИК РАСЧЁТА"
              : "ТЕХНИКО-ЭКОНОМИЧЕСКОЕ ОБОСНОВАНИЕ ЗАКАЗА"}
          </h1>
          <p className="mt-1 text-sm font-semibold">
            {detail.name} · паспорт принятия решения (Go / No-Go)
          </p>
          <p className="mt-1 text-sm">
            № КП-{detail.id} · от {formatDate(detail.created_at)} · партия{" "}
            {detail.batch_size} шт.
          </p>
          {result.calculation_version && (
            <p className="mt-1 text-xs text-zinc-600" title={result.calculation_version}>
              Версия расчёта {result.calculation_version.slice(0, 12)}
            </p>
          )}
          {result.report && (
            <p className="mt-1 text-xs text-zinc-600">
              {separate ? "Раздельный расчёт" : `Детализация отчёта, версия ${result.report.schema_version}`}
            </p>
          )}
        </header>

        <Section title="Сохранённая цена КП" rows={report.prices} />

        {verdict ? (
          <VerdictBanner detail={detail} verdict={verdict} />
        ) : (
          <p role="status" className="mt-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm">
            {!validPrice
              ? "Укажите неотрицательную цену с точностью до копеек."
              : currentPreview?.error ?? "Обновляем вердикт…"}
          </p>
        )}

        {separate ? (
          <section className="mt-6 space-y-3">
            <h2 className="font-semibold">Раздельная ведомость затрат</h2>
            <div className="flex flex-wrap items-end gap-4 text-xs print:hidden">
              <label className="grid gap-1">
                Цена заказчика, ₽/шт
                <input
                  className="rounded border border-zinc-400 px-2 py-1"
                  inputMode="decimal"
                  value={customerPrice}
                  onChange={(event) => setCustomerPrice(event.target.value)}
                />
              </label>
              <label className="grid gap-1">
                Целевая наценка, %
                <input
                  className="w-24 rounded border border-zinc-400 px-2 py-1"
                  type="number"
                  min={0}
                  max={300}
                  value={marginPct}
                  onChange={(event) => setMarginPct(event.target.valueAsNumber || 0)}
                />
              </label>
            </div>
            <p className="hidden text-xs print:block">
              Цена заказчика {formatMoney(customerPrice || null)} ₽/шт · целевая наценка {marginPct}%
            </p>
            <SeparateCostLevels report={separate} />
            <QuoteCostLedger report={separate} />
          </section>
        ) : (
          <EconomicsMatrix
            detail={detail}
            production={Number(detail.decision.production_cost_per_unit)}
            marginPct={marginPct}
            customerPrice={customerPrice}
            onMarginChange={setMarginPct}
            onPriceChange={setCustomerPrice}
          />
        )}

        <MaterialBalance detail={detail} />

        {result.report?.stock_procurement && (
          <section className="mt-6 space-y-2">
            <h2 className="font-semibold">Раскрой и закупка</h2>
            <StockProcurement report={result.report.stock_procurement} />
          </section>
        )}

        {includeStockOptions && result.report?.stock_comparison && (
          <section className="mt-6 space-y-2">
            <h2 className="font-semibold">Варианты заготовки</h2>
            <StockComparison comparison={result.report.stock_comparison} />
          </section>
        )}

        {detail.drawing && (
          <section className="mt-6 space-y-2">
            <h2 className="font-semibold">Требования чертежа</h2>
            <p className="break-all text-xs text-zinc-600">{detail.drawing.filename}</p>
            <DrawingRequirementsSummary requirements={detail.drawing.confirmed_requirements} />
          </section>
        )}

        {separate ? (
          <section className="mt-6 space-y-3 print:[&_[data-slot=table-container]]:overflow-visible">
            <h2 className="font-semibold">Время переходов и наладок</h2>
            <QuoteTimePlan plan={separate.time_plan} />
            <SeparateCostTimes report={separate} batchSize={detail.batch_size} />
          </section>
        ) : <Feasibility detail={detail} />}

        {result.report?.capacity_load && (
          <section className="mt-6 space-y-2">
            <h2 className="font-semibold">Загрузка оборудования</h2>
            <QuoteCapacityLoad load={result.report.capacity_load} />
          </section>
        )}

        {shaft && (
          <section className="mt-6">
            <h2 className="mb-2 font-semibold">Предварительный техмаршрут вала</h2>
            <QuoteShaftRoute shaft={shaft} />
          </section>
        )}

        {separate && shaft?.steps.some((step) => step.cutting_mode_check) && (
          <section className="mt-6">
            <h2 className="mb-2 font-semibold">Режимы резания</h2>
            <QuoteCuttingModes shaft={shaft} report={separate} />
          </section>
        )}

        {verdict && verdict.reasons.length > 0 && (
          <Section
            title="Выявленные технологические и экономические риски"
            rows={verdict.reasons.map((reason, index) => [
              `${index + 1}`,
              reason,
            ])}
          />
        )}

        {verdict && <DecisionBlock verdict={verdict} />}

        <Section
          title="Деталь"
          rows={report.part}
        />

        {request.scad_code && (
          <section className="mt-6 print:break-inside-avoid">
            <h2 className="mb-1 font-semibold">Модель OpenSCAD</h2>
            <table className="w-full border-collapse text-sm">
              <tbody>
                <tr>
                  <td
                    className={`${cellBorder} w-64 bg-zinc-50 print:bg-white`}
                  >
                    Габариты модели
                  </td>
                  <td className={cellBorder}>{scadEnvelope(request)}</td>
                </tr>
                <tr>
                  <td
                    className={`${cellBorder} bg-zinc-50 print:bg-white`}
                  >
                    V нетто по сетке, см³
                  </td>
                  <td className={cellBorder}>{result.v_net_cm3}</td>
                </tr>
              </tbody>
            </table>
            <pre className="mt-2 overflow-hidden rounded border border-zinc-300 bg-zinc-50 p-2 font-mono text-[10px] leading-tight text-zinc-700">
              {scadCodePreview(request.scad_code, 10)}
            </pre>
          </section>
        )}

        <Section
          title="Материал"
          rows={report.material}
        />

        {(result.cooperations ?? []).length > 0 && (
          <Section
            title="Кооперация"
            rows={(result.cooperations ?? []).map((line) => [
              line.name,
              `${line.qty} ${line.unit} × ${formatMoney(line.unit_price)} = ${formatMoney(line.cost)} ₽`,
            ])}
          />
        )}

        <ComparisonSection detail={detail} />

        <p className="mt-6 border-t border-zinc-300 pt-2 text-[10px] text-zinc-600">
          Предложение действительно 15 календарных дней. Ставки и нормативы
          зафиксированы снапшотом на дату КП — обновление справочников /rates
          не меняет цифры этого документа.
        </p>
      </div>
    </div>
  );
}
