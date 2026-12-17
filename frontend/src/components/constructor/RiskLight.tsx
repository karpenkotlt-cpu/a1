"use client";

import type {
  BaselineSnapshot,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";

interface RiskState {
  level: "green" | "yellow" | "red";
  /** Баллы эвристики (P2: дельта к базовому варианту «что-если»). */
  score: number;
  reasons: string[];
}

/**
 * Экспресс-оценка риска КП (Контур А): маржа, жёсткие допуски,
 * экзотический материал, корпус с большим съёмом; при наличии результата —
 * ещё и цена ниже пола переменных издержек (демпинг).
 * 0 баллов — зелёный, 1-2 — жёлтый, 3+ — красный.
 */
export function assessRisk(
  request: CalculateRequest,
  result?: CalculationResult | null,
): RiskState {
  const reasons: string[] = [];
  let score = 0;

  const margin = parseFloat(request.margin_percent);
  if (margin < 15) {
    score += 2;
    reasons.push(`низкая маржа ${margin}%`);
  } else if (margin < 25) {
    score += 1;
    reasons.push(`маржа ${margin}%`);
  }

  const tolerances = request.features.map((f) => f.tolerance ?? "");
  if (tolerances.some((t) => t.startsWith("IT6"))) {
    score += 2;
    reasons.push("допуск IT6");
  } else if (tolerances.some((t) => t.startsWith("IT7"))) {
    score += 1;
    reasons.push("допуск IT7");
  }

  if (request.material.iso_group !== "P") {
    score += 1;
    reasons.push(`материал ISO ${request.material.iso_group}`);
  }

  if (
    request.base_template?.type === "T5_HOUSING" &&
    "removal_ratio" in request.base_template.dimensions &&
    request.base_template.dimensions.removal_ratio > 0.7
  ) {
    score += 1;
    reasons.push("корпус: съём >70%");
  }

  // MODEL-режим: стратегия REWORK без CSG-фич = нулевое машинное время —
  // верный признак незавершённого расчёта
  if (
    request.base_template === null &&
    request.blank_strategy === "REWORK_ONLY" &&
    !request.features.some((f) => f.type === "CSG_FEATURE")
  ) {
    score += 1;
    reasons.push("REWORK без вырезов: время = 0");
  }

  if (
    result?.floor_price_per_part != null &&
    result.price_per_part != null &&
    parseFloat(result.price_per_part) <
      parseFloat(result.floor_price_per_part)
  ) {
    score += 3;
    reasons.push("цена ниже пола издержек (демпинг)");
  }

  return { level: score >= 3 ? "red" : score >= 1 ? "yellow" : "green", score, reasons };
}

const LIGHTS: Record<RiskState["level"], { color: string; title: string }> = {
  green: { color: "#10b981", title: "Риск низкий" },
  yellow: { color: "#f59e0b", title: "Риск средний" },
  red: { color: "#ef4444", title: "Риск высокий" },
};

/** Дельта риска к базовому варианту: «+1 (средний → высокий)». */
function riskDeltaText(
  current: RiskState,
  base: RiskState,
): { text: string; tone: "up" | "down" | "flat" } {
  const diff = current.score - base.score;
  const baseTitle = LIGHTS[base.level].title.replace("Риск ", "");
  const currentTitle = LIGHTS[current.level].title.replace("Риск ", "");
  if (diff === 0) {
    return { text: "риск без изменений", tone: "flat" };
  }
  const sign = diff > 0 ? "+" : "−";
  const transition =
    current.level === base.level
      ? `(${baseTitle}, в пределах уровня)`
      : `(${baseTitle} → ${currentTitle})`;
  return { text: `${sign}${Math.abs(diff)} ${transition}`, tone: diff > 0 ? "up" : "down" };
}

export function RiskLight({
  request,
  result,
  baseline,
}: {
  request: CalculateRequest;
  result?: CalculationResult | null;
  baseline?: BaselineSnapshot | null;
}) {
  if (result?.report?.separate_cost?.missing.length) {
    return <p className="text-xs font-medium text-amber-800">Цена ожидает норм и ставок</p>;
  }
  const { level, reasons } = assessRisk(request, result);
  const active = LIGHTS[level];
  const delta = baseline
    ? riskDeltaText(
        assessRisk(request, result),
        assessRisk(baseline.request, baseline.result),
      )
    : null;
  return (
    <div className="flex items-center gap-2" title={reasons.join(", ")}>
      <span className="flex gap-1">
        {(["red", "yellow", "green"] as const).map((l) => (
          <span
            key={l}
            className="inline-block h-2.5 w-2.5 rounded-full"
            style={{
              background: l === level ? LIGHTS[l].color : "#e4e4e7",
              boxShadow: l === level ? `0 0 4px ${LIGHTS[l].color}` : undefined,
            }}
          />
        ))}
      </span>
      <span className="text-xs font-medium text-zinc-600">
        {active.title}
        {reasons.length > 0 && (
          <span className="font-normal text-zinc-400">: {reasons.join(", ")}</span>
        )}
        {delta && (
          <span
            className={`ml-1 font-semibold ${
              delta.tone === "up"
                ? "text-red-600"
                : delta.tone === "down"
                  ? "text-emerald-600"
                  : "text-zinc-400"
            }`}
          >
            Δ {delta.text}
          </span>
        )}
      </span>
    </div>
  );
}
