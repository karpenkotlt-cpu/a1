import type { AdemBinding, AdemDifference, AdemSource } from "@/lib/types";

/** Подписи полей карточки, которые сверяются с данными ADEM. */
export const ADEM_FIELD_LABELS: Record<string, string> = {
  density_g_cm3: "Плотность, г/см³",
  gost: "ГОСТ",
  iso_group: "Группа ISO",
  machinability_factor: "Kmach",
  PROCHNOST: "Предел прочности",
  TVERDOST: "Твёрдость",
  spindle_power_kw: "Мощность шпинделя, кВт",
  max_turning_diameter_mm: "Проходной Ø, мм",
  max_rpm: "Макс. об/мин",
  D_MAX_SUP: "Ø над суппортом, мм",
  grade: "Марка",
  model: "Модель",
};

export const ADEM_STATUS_LABELS: Record<AdemDifference["status"], string> = {
  conflict: "конфликт",
  match: "совпадает",
  adem_only: "только в ADEM",
  project_only: "только в проекте",
};

interface Measured {
  value?: string | null;
  unit?: string | null;
}

interface Series {
  min?: string | null;
  max?: string | null;
  unit?: string | null;
  stepped?: boolean;
  steps?: string[];
}

interface Axes {
  x?: unknown;
  y?: unknown;
  z?: unknown;
}

function measured(node: unknown): Measured | null {
  return node && typeof node === "object" ? (node as Measured) : null;
}

function axes(node: unknown): Axes | null {
  return node && typeof node === "object" ? (node as Axes) : null;
}

function series(node: unknown): Series | null {
  return node && typeof node === "object" ? (node as Series) : null;
}

function text(node: unknown): string | null {
  return typeof node === "string" && node.trim() ? node.trim() : null;
}

/** Величина с единицей: «400 мм»; пустое значение — null. */
export function measuredLabel(node: unknown): string | null {
  const item = measured(node);
  if (!item?.value) return null;
  return item.unit ? `${item.value} ${item.unit}` : String(item.value);
}

/** Ряд оборотов или подач: границы, число ступеней и единица. */
export function seriesLabel(node: unknown): string | null {
  const item = series(node);
  if (!item?.min || !item.max) return null;
  const span = item.min === item.max ? item.min : `${item.min}…${item.max}`;
  const steps = item.stepped && item.steps ? ` (${item.steps.length} ст.)` : "";
  return item.unit ? `${span}${steps} ${item.unit}` : `${span}${steps}`;
}

/** Ключевые технические поля привязки: подпись и значение с единицей. */
export function bindingRows(binding: AdemBinding): Array<[string, string]> {
  const fields = binding.fields ?? {};
  const rows: Array<[string, string]> = [];
  const push = (label: string, value: string | null) => {
    if (value) rows.push([label, value]);
  };
  push("Марка / модель", text(fields.marka) ?? text(fields.model));
  push("Группа", text(fields.group));
  push("ГОСТ", (Array.isArray(fields.standards) ? fields.standards : []).join("; ") || null);
  push(ADEM_FIELD_LABELS.density_g_cm3, measuredLabel(fields.density_g_cm3));
  push(ADEM_FIELD_LABELS.PROCHNOST, measuredLabel(fields.strength));
  push(ADEM_FIELD_LABELS.TVERDOST, measuredLabel(fields.hardness));
  push("Мощность, кВт", measuredLabel(fields.power_kw));
  push("Обороты", seriesLabel(fields.rpm));
  push("Ø над станиной, мм", measuredLabel(fields.max_part_diameter_mm));
  push("Ø над суппортом, мм", measuredLabel(fields.max_part_diameter_support_mm));
  push("Длина обработки, мм", measuredLabel(fields.max_part_length_mm));
  const workspace = axes(fields.workspace_mm);
  push("Ход X, мм", measuredLabel(workspace?.x));
  push("Ход Y, мм", measuredLabel(workspace?.y));
  push("Ход Z, мм", measuredLabel(workspace?.z));
  return rows;
}

/** Отличия, о которых стоит знать до назначения: конфликты и данные только в ADEM. */
export function notableDifferences(source: AdemSource | null | undefined): AdemDifference[] {
  return (source?.differences ?? []).filter(
    (item) => item.status === "conflict" || item.status === "adem_only",
  );
}

/** Значение поля карточки станка из привязанного паспорта ADEM, если оно есть. */
export function passportLimit(
  source: AdemSource | null | undefined,
  field: string,
): string | null {
  const fields = source?.bindings[0]?.fields ?? {};
  switch (field) {
    case "max_turning_diameter_mm":
      return measuredLabel(fields.max_part_diameter_mm);
    case "max_rpm":
      return seriesLabel(fields.rpm);
    case "spindle_power_kw":
      return measuredLabel(fields.power_kw);
    case "workspace_x_mm":
      return measuredLabel(axes(fields.workspace_mm)?.x);
    case "workspace_y_mm":
      return measuredLabel(axes(fields.workspace_mm)?.y);
    case "workspace_z_mm":
      return measuredLabel(axes(fields.workspace_mm)?.z);
    default:
      return null;
  }
}

/** Дата публикации версии пакета в формате ДД.ММ.ГГГГ. */
export function publishedLabel(source: AdemSource | null | undefined): string {
  const date = source?.published_at ? new Date(source.published_at) : null;
  return date && !Number.isNaN(date.getTime())
    ? date.toLocaleDateString("ru-RU")
    : "не опубликована";
}
