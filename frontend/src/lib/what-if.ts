import type { BaselineSnapshot } from "@/lib/constructor-types";

/** Дельта текущего значения к базовому (План улучшений 1.2 «Что-если»). */
export interface Delta {
  /** Текущее − базовое (в единицах значения). */
  abs: number;
  /** Относительное изменение в %; null — базовое = 0, % не определён. */
  pct: number | null;
}

export function delta(current: number, base: number): Delta {
  const abs = current - base;
  return {
    abs,
    pct: base !== 0 ? (abs / Math.abs(base)) * 100 : null,
  };
}

const fmtAbs = (value: number, digits: number) =>
  `${value >= 0 ? "+" : "−"}${Math.abs(value).toFixed(digits)}`;

/** Строка вида «+123.45 ₽ (−4.2%)» / «+1.20 мин» без повтора %, если
 * процент не определён (базовое = 0). */
export function formatDelta(
  d: Delta,
  unit: "₽" | "мин" | "кг" | "см³" | "шт",
): string {
  const digits = unit === "₽" ? 2 : 1;
  const head = `${fmtAbs(d.abs, digits)} ${unit}`;
  if (d.pct === null) return head;
  return `${head} (${fmtAbs(d.pct, 1)}%)`;
}

export function deltaTone(d: Delta): "up" | "down" | "flat" {
  if (Math.abs(d.abs) < 1e-9) return "flat";
  return d.abs > 0 ? "up" : "down";
}

/** Дельта денег: строки «1234.50» → Delta. */
export function moneyDelta(current: string, base: string): Delta {
  return delta(parseFloat(current), parseFloat(base));
}

/** Дельта числовых полей (минуты, кг и т.п.). */
export function numDelta(current: number, base: number): Delta {
  return delta(current, base);
}

/** Что изменилось между базовым и текущим запросом — короткие подписи
 * для панели «Что-если» (партия, маржа, материал, кооперация). */
export function whatIfChanges(
  current: BaselineSnapshot["request"],
  base: BaselineSnapshot["request"],
): string[] {
  const changes: string[] = [];
  if (current.batch_size !== base.batch_size) {
    changes.push(`партия ${base.batch_size} → ${current.batch_size} шт`);
  }
  if (current.margin_percent !== base.margin_percent) {
    changes.push(`маржа ${base.margin_percent}% → ${current.margin_percent}%`);
  }
  if (current.material.iso_group !== base.material.iso_group) {
    changes.push(
      `материал ISO ${base.material.iso_group} → ${current.material.iso_group}`,
    );
  }
  const coopNow = (current.cooperation ?? []).length;
  const coopBase = (base.cooperation ?? []).length;
  if (coopNow !== coopBase) {
    changes.push(`кооперация: услуг ${coopBase} → ${coopNow}`);
  }
  const featNow = current.features.length;
  const featBase = base.features.length;
  if (featNow !== featBase) {
    changes.push(`фич ${featBase} → ${featNow}`);
  }
  return changes;
}
