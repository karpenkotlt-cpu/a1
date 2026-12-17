"use client";

import type {
  BaselineSnapshot,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";

interface Segment {
  label: string;
  value: number;
  color: string;
  /** Доп. подпись: у маржи показываем и наценку, и долю в цене. */
  note?: string;
}

interface Structure {
  segments: Segment[];
  total: number;
}

/** Структура цены: сегменты себестоимости + маржа (docx: Live Cost
 * Breakdown). Один и тот же расчёт — для текущего и базового вариантов
 * «что-если» (P2). */
function buildStructure(
  result: CalculationResult,
  request: CalculateRequest,
): Structure {
  const separate = result.report?.separate_cost;
  if (separate) {
    const palette = [
      "#3b82f6", "#0f766e", "#667385", "#5355b8", "#c88c12", "#9768c0",
      "#a14665", "#318aa4", "#b15a36", "#636c38", "#258354",
    ];
    const segments = separate.structure.map(({ title, amount }, index) => ({
      label: title, value: Number(amount.batch ?? 0), color: palette[index % palette.length],
    }));
    return { segments, total: Number(separate.price.batch ?? 0) };
  }
  const batch = request.batch_size;
  const segments: Segment[] = [
    {
      label: "Материал",
      value: Number(result.material_cost),
      color: "#3b82f6",
    },
    {
      label: "Обработка",
      value: (result.operations ?? []).reduce(
        (sum, op) => sum + parseFloat(op.cost),
        0,
      ),
      color: "#a1a1aa",
    },
    {
      label: "Инструмент",
      value: parseFloat(result.tool_cost ?? "0"),
      color: "#f59e0b",
    },
  ];
  const coop = parseFloat(result.cooperation_cost ?? "0");
  if (coop > 0) {
    segments.push({ label: "Кооперация", value: coop, color: "#8b5cf6" });
  }
  const special = parseFloat(request.special_tool_cost || "0") / batch;
  if (special > 0) {
    segments.push({ label: "Спец-оснастка", value: special, color: "#ec4899" });
  }
  const production = segments.reduce((sum, s) => sum + s.value, 0);
  const margin = Math.max(Number(result.price_per_part) - production, 0);
  // Движок применяет margin_percent как НАЦЕНКУ (price = cost·(1+k)),
  // а доля в круге — от ЦЕНЫ: наценка 20% ↔ маржа 0.2/1.2 ≈ 16.7%.
  // Показываем оба числа, чтобы не путать с введённой маржей.
  const markupPercent = production > 0 ? (margin / production) * 100 : 0;
  segments.push({
    label: "Маржа",
    value: margin,
    color: "#10b981",
    note: `наценка ${markupPercent.toFixed(1)}%`,
  });

  const total = segments.reduce((sum, s) => sum + s.value, 0);
  return { segments, total };
}

function stopsOf(structure: Structure): string[] {
  let acc = 0;
  return structure.segments
    .filter((s) => s.value > 0)
    .map((s) => {
      const from = (acc / structure.total) * 100;
      acc += s.value;
      const to = (acc / structure.total) * 100;
      return `${s.color} ${from.toFixed(2)}% ${to.toFixed(2)}%`;
    });
}

function Pie({
  structure,
  size,
  faded,
  label,
  ring,
}: {
  structure: Structure;
  size: string;
  faded?: boolean;
  label: string;
  ring: boolean;
}) {
  return (
    <div className="flex flex-col items-center gap-1">
      <div
        className={`${size} shrink-0 rounded-full ${faded ? "opacity-50" : ""}`}
        style={{
          background: `conic-gradient(${stopsOf(structure).join(", ")})`,
          maskImage: ring ? "radial-gradient(transparent 52%, black 54%)" : undefined,
        }}
        role="img"
        aria-label={`Структура цены: ${label}`}
      />
      <span className="text-[10px] text-zinc-400">{label}</span>
    </div>
  );
}

export function PriceStructurePie({
  result,
  request,
  baseline,
}: {
  result: CalculationResult;
  request: CalculateRequest;
  baseline?: BaselineSnapshot | null;
}) {
  const current = buildStructure(result, request);
  if (current.total <= 0 || current.segments.some((item) => item.value < 0)) return null;
  const separate = result.report?.separate_cost;
  const comparable = Boolean(separate) === Boolean(baseline?.result.report?.separate_cost);
  const base = baseline && comparable ? buildStructure(baseline.result, baseline.request) : null;

  const baseShare = (label: string): number | null => {
    if (!base || base.total <= 0) return null;
    const segment = base.segments.find((s) => s.label === label);
    return segment ? (segment.value / base.total) * 100 : 0;
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-3">
        {base && base.total > 0 && (
          <Pie structure={base} size="h-14 w-14" faded label="база" ring={Boolean(separate)} />
        )}
        <Pie structure={current} size="h-20 w-20" label={separate ? "партия" : "текущий"} ring={Boolean(separate)} />
        <div className="min-w-0 flex-1 space-y-0.5">
          {current.segments
            .filter((s) => s.value > 0)
            .map((s) => {
              const share = (s.value / current.total) * 100;
              const basePct = baseShare(s.label);
              const pp =
                basePct === null ? null : Math.abs(share - basePct) < 0.05
                  ? null
                  : share - basePct;
              return (
                <div
                  key={s.label}
                  className="flex items-baseline justify-between gap-2 text-xs"
                >
                  <span className="flex items-center gap-1.5 text-zinc-600">
                    <span
                      className="inline-block h-2 w-2 rounded-full"
                      style={{ background: s.color }}
                    />
                    {s.label}
                  </span>
                  <span className="tabular-nums text-zinc-800">
                    {s.value.toFixed(2)} ₽ ·{" "}
                    {s.note ? (
                      <span>
                        {s.note} / {share.toFixed(0)}% цены
                      </span>
                    ) : (
                      <span>{share.toFixed(0)}%</span>
                    )}
                    {pp !== null && (
                      <span
                        className={
                          pp > 0 ? "text-red-600" : "text-emerald-600"
                        }
                      >
                        {" "}
                        ({pp > 0 ? "+" : "−"}
                        {Math.abs(pp).toFixed(1)} п.п.)
                      </span>
                    )}
                  </span>
                </div>
              );
            })}
        </div>
      </div>
    </div>
  );
}
