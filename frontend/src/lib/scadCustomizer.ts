/**
 * Разбор и правка переменных кастомайзера OpenSCAD.
 *
 * Два поддерживаемых формата лейбла/диапазона (приоритет сверху вниз):
 * 1. Trailing-комментарий: `name = value; // [min:step:max] Русский лейбл`
 * 2. Комментарий строкой выше:
 *      `// [min:step:max] Русский лейбл`
 *      `name = value;`
 *
 * Если лейбла нет ни там, ни там — fallback на имя переменной.
 * Регэксп исправлен относительно исходного материала: корректный символьный
 * класс скобки и поддержка отрицательных/дробных значений.
 */

export interface CustomizerParam {
  name: string;
  value: number;
  label: string;
  min: number | null;
  max: number | null;
  step: number | null;
}

const PARAM_LINE =
  /^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(-?\d+(?:\.\d+)?)[ \t]*;[ \t]*\/\/[ \t]*(?:\[([^\]]*)\][ \t]*)?(.*)$/;

/** Числовая декларация без trailing-комментария: ползунок только при лейбле/диапазоне строкой выше. */
const BARE_DECL =
  /^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*(-?\d+(?:\.\d+)?)[ \t]*;[ \t]*$/;

/** Строка-комментарий целиком: `// [min:step:max] Лейбл` (диапазон опционален). */
const COMMENT_LINE = /^[ \t]*\/\/[ \t]*(?:\[([^\]]*)\][ \t]*)?(.*)$/;

interface ParsedRange {
  min: number;
  max: number;
  step: number | null;
}

function parseRange(raw: string | undefined): ParsedRange | null {
  if (!raw) return null;
  const parts = raw.split(":").map((p) => Number.parseFloat(p.trim()));
  if (parts.length === 2 && parts.every((p) => Number.isFinite(p))) {
    return { min: parts[0], max: parts[1], step: null };
  }
  if (parts.length === 3 && parts.every((p) => Number.isFinite(p))) {
    return { min: parts[0], step: parts[1], max: parts[2] };
  }
  return null;
}

export function extractCustomizerParams(code: string): CustomizerParam[] {
  const params: CustomizerParam[] = [];
  const seen = new Set<string>();
  // Последний комментарий над строкой — кандидат в лейбл/диапазон следующей
  // числовой переменной; сбрасывается кодом, блочным комментарием или пустой строкой.
  let pendingLabel: string | null = null;
  let pendingRange: ParsedRange | null = null;
  const dropPending = () => {
    pendingLabel = null;
    pendingRange = null;
  };

  for (const line of code.split(/\r?\n/)) {
    const match = PARAM_LINE.exec(line);
    if (match) {
      const [, name, rawValue, rawRange, rawLabel] = match;
      if (!seen.has(name)) {
        seen.add(name);
        const range = parseRange(rawRange) ?? pendingRange;
        params.push({
          name,
          value: Number.parseFloat(rawValue),
          label: (rawLabel ?? "").trim() || pendingLabel || name,
          min: range ? range.min : null,
          max: range ? range.max : null,
          step: range ? range.step : null,
        });
      }
      dropPending();
      continue;
    }
    // Голая переменная без trailing-комментария: ползунок, только если
    // строкой выше есть комментарий (лейбл/диапазон); иначе — обычный код.
    const bare = BARE_DECL.exec(line);
    if (bare) {
      const [, name, rawValue] = bare;
      if (pendingLabel !== null || pendingRange !== null) {
        if (!seen.has(name)) {
          seen.add(name);
          params.push({
            name,
            value: Number.parseFloat(rawValue),
            label: pendingLabel ?? name,
            min: pendingRange ? pendingRange.min : null,
            max: pendingRange ? pendingRange.max : null,
            step: pendingRange ? pendingRange.step : null,
          });
        }
      }
      dropPending();
      continue;
    }
    const comment = COMMENT_LINE.exec(line);
    if (comment) {
      const [, rawRange, rawLabel] = comment;
      pendingRange = parseRange(rawRange);
      pendingLabel = (rawLabel ?? "").trim() || null;
      continue;
    }
    if (line.trim() !== "") dropPending();
  }
  return params;
}

/** Заменяет присваивание переменной, сохраняя кастомайзер-комментарий. */
export function updateScadVariable(
  code: string,
  name: string,
  value: number,
): string {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = new RegExp(
    `^([ \\t]*${escaped}[ \\t]*=[ \\t]*)(-?\\d+(?:\\.\\d+)?)([ \\t]*;.*)$`,
    "m",
  );
  const formatted = Number.isInteger(value) ? String(value) : value.toFixed(2);
  return code.replace(pattern, `$1${formatted}$3`);
}
