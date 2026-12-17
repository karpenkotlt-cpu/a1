"use client";

import type {
  BaselineSnapshot,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";
import { formatMoney } from "@/lib/quote-format";
import { whatIfChanges } from "@/lib/what-if";
import { useConstructorStore } from "@/stores/constructor";

function formatPinnedAt(iso: string): string {
  const date = new Date(iso);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getDate())}.${pad(date.getMonth() + 1)} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** P2 «Что-если»: фиксация текущего расчёта как базового варианта и
 * снятие фиксации. Дельты показывают CostBreakdown/RiskLight/Pie. */
export function WhatIfPanel({
  request,
  result,
}: {
  request: CalculateRequest | null;
  result: CalculationResult | null;
}) {
  const baseline = useConstructorStore((s) => s.baseline);
  const pinBaseline = useConstructorStore((s) => s.pinBaseline);
  const unpinBaseline = useConstructorStore((s) => s.unpinBaseline);

  if (!baseline) {
    const canPin = request != null && result != null;
    return (
      <button
        type="button"
        disabled={!canPin}
        title={
          canPin
            ? "Запомнить текущий расчёт как базу для сравнения «что-если»"
            : "Сначала выполните расчёт"
        }
        onClick={() => {
          if (!request || !result) return;
          const snapshot: BaselineSnapshot = {
            name: `База · партия ${request.batch_size} шт · маржа ${request.margin_percent}%`,
            request: structuredClone(request),
            result,
            created_at: new Date().toISOString(),
          };
          pinBaseline(snapshot);
        }}
        className="w-full rounded-md border border-dashed border-zinc-300 px-2 py-1.5 text-xs text-zinc-600 hover:bg-zinc-50 disabled:cursor-not-allowed disabled:opacity-50"
      >
        📌 Зафиксировать как базовый вариант
      </button>
    );
  }

  const changes = request
    ? whatIfChanges(request, baseline.request)
    : [];

  return (
    <div className="space-y-1 rounded-md border border-blue-100 bg-blue-50/60 px-2.5 py-2 text-xs">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="font-medium text-blue-900">
            📌 База: {baseline.name}
          </div>
          <div className="text-blue-700/70">
            зафиксировано {formatPinnedAt(baseline.created_at)} ·{" "}
            {formatMoney(baseline.result.price_per_part)} ₽/дет
          </div>
        </div>
        <button
          type="button"
          onClick={unpinBaseline}
          title="Снять фиксацию: сравнение исчезнет"
          className="shrink-0 rounded border border-blue-200 bg-white px-1.5 py-0.5 text-[11px] text-blue-700 hover:bg-blue-100"
        >
          Снять
        </button>
      </div>
      {changes.length > 0 && (
        <div className="text-blue-800/80">
          Изменения: {changes.join("; ")}
        </div>
      )}
    </div>
  );
}
