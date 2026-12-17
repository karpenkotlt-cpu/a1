import type {
  CalculateRequest,
  CalculationResult,
  CalculationSelection,
  Step,
  T1Dimensions,
  T2Dimensions,
  T3Dimensions,
  T4Dimensions,
  T5Dimensions,
  TemplateType,
} from "@/lib/constructor-types";

export const TEMPLATE_TITLES: Record<TemplateType, string> = {
  T1_STEPPED_SHAFT: "Вал ступенчатый (T1)",
  T2_BUSHING: "Втулка / стакан (T2)",
  T3_FLANGE: "Фланец / диск (T3)",
  T4_PLATE: "Плита / блок (T4)",
  T5_HOUSING: "Корпус (T5)",
};

export function calculationSelectionRows(selection: CalculationSelection): [string, string][] {
  const source = { template: "Шаблон", scad: "OpenSCAD", stl: "STL / CAD", step: "STEP" };
  const method = { template: "Аналитика шаблона", scad_override: "SCAD и шаблонные операции", model: "Геометрия по модели" };
  const strategies = { BAR_OR_PLATE: "Из проката", CASTING_FORGING: "Отливка / поковка", REWORK_ONLY: "Доработка детали заказчика" };
  const shape = selection.stock_shape === "ROUND" ? "круг" : selection.stock_shape === "PLATE" ? "плита" : null;
  const rows: [string, string][] = [
    ["Источник геометрии", source[selection.geometry_source]],
    ["Модель расчёта", method[selection.geometry_method]],
    ["Заготовка", [strategies[selection.stock_strategy], shape].filter(Boolean).join(" · ")],
    ["Начисление", selection.calculation_mode === "separate" ? "Раздельное" : "Интегральное"],
    ["Основание выбора", selection.reason],
  ];
  if (selection.operation_codes.length > 0) rows.push(["Операции", selection.operation_codes.join(", ")]);
  for (const reason of selection.review_reasons) rows.push(["Требует проверки", reason]);
  return rows;
}

export function formatMoney(value: string | number | null): string {
  if (value == null) return "—";
  const num = typeof value === "string" ? Number.parseFloat(value) : value;
  if (Number.isNaN(num)) return String(value);
  return num.toLocaleString("ru-RU", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function formatDate(iso: string): string {
  const date = new Date(iso);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getDate())}.${pad(date.getMonth() + 1)}.${date.getFullYear()} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function stepsText(steps: Step[]): string {
  return steps.map((s) => `Ø${s.diameter}×${s.length}`).join(" + ");
}

/** Строки секции «Деталь»: шаблон + габариты (зеркало quote_export.py). */
export function templateRows(request: CalculateRequest): [string, string][] {
  // MODEL-режим: 3D-модель без шаблона (зеркало quote_export.py)
  if (!request.base_template) {
    const strategy =
      request.blank_strategy === "REWORK_ONLY"
        ? "доработка детали заказчика"
        : request.blank_strategy === "CASTING_FORGING"
          ? "отливка/поковка"
          : "из проката";
    return [
      ["Источник геометрии", "3D-модель (MODEL-режим)"],
      ["Стратегия заготовки", strategy],
    ];
  }
  const { type, dimensions } = request.base_template;
  const rows: [string, string][] = [
    ["Шаблон", TEMPLATE_TITLES[type] ?? type],
  ];
  // dimensions — неразличимый union, сужаем вручную по типу шаблона.
  if (type === "T1_STEPPED_SHAFT") {
    const dims = dimensions as T1Dimensions;
    const label = request.scad_code ? "Размеры расчётного шаблона, мм" : "Ступени, мм";
    rows.push([label, stepsText(dims.steps)]);
  } else if (type === "T2_BUSHING") {
    const dims = dimensions as T2Dimensions;
    rows.push(["Наружные ступени, мм", stepsText(dims.outer_steps)]);
    if (dims.inner_steps.length > 0) {
      rows.push(["Расточка, мм", stepsText(dims.inner_steps)]);
    }
  } else if (type === "T3_FLANGE") {
    const dims = dimensions as T3Dimensions;
    rows.push([
      "Ø внешний × толщина, мм",
      `${dims.outer_diameter}×${dims.thickness}`,
    ]);
    rows.push(["Ø центральный, мм", String(dims.center_hole_diameter)]);
  } else if (type === "T5_HOUSING") {
    const dims = dimensions as T5Dimensions;
    rows.push([
      "Габариты, мм",
      `${dims.length}×${dims.width}×${dims.height}`,
    ]);
    rows.push(["Kвыб (доля в стружку)", String(dims.removal_ratio)]);
  } else {
    const dims = dimensions as T4Dimensions;
    rows.push([
      "Габариты, мм",
      `${dims.length}×${dims.width}×${dims.height}`,
    ]);
  }
  return rows;
}

/** Строки секции фич (зеркало quote_export.py). Пометки шаблонных элементов —
 * по сопоставлению с моделью: элемент вне модели исключён из расчёта. */
export function featureRows(
  request: CalculateRequest,
  result?: Pick<CalculationResult, "template_elements"> | null,
): [string, string][] {
  const rows: [string, string][] = [];
  const matches = result?.template_elements ?? [];
  let matched = 0;
  const mark = () => {
    const match = matches[matched++];
    if (!match || match.status === "matched") return "";
    return match.status === "outside_model"
      ? " — вне модели, исключено из расчёта"
      : ` — в модели ${match.found_count} из ${match.declared_count}`;
  };
  for (const feature of request.features) {
    if (feature.type === "HOLE_ARRAY") {
      const note = mark();
      const through = feature.is_through ? "сквозные" : `гл. ${feature.depth}`;
      const cb =
        feature.counterbore_diameter && feature.counterbore_depth
          ? `, цек. Ø${feature.counterbore_diameter}×${feature.counterbore_depth}`
          : "";
      const thread = feature.thread ? `, ${feature.thread}` : "";
      rows.push([
        "Группа отверстий",
        `${feature.count}×Ø${feature.diameter} ${through} · ${feature.tolerance}${thread}${cb}${note}`,
      ]);
    } else if (feature.type === "RECT_POCKET") {
      const note = mark();
      rows.push([
        "Карман",
        `${feature.count}× ${feature.length}×${feature.width}×${feature.depth} · ${feature.tolerance}${note}`,
      ]);
    } else if (feature.type === "CSG_FEATURE") {
      rows.push([
        feature.declare === "EXISTING" ? "Вырез (уже в модели)" : "Вырез (3D)",
        `${feature.pattern_count > 1 ? `${feature.pattern_count}× ` : ""}${feature.primitive} · ${feature.tolerance}${feature.thread ? `, ${feature.thread}` : ""}`,
      ]);
    } else if (feature.type === "PROFILE_ZONE") {
      rows.push([
        "Профильная зона",
        `${feature.area_dm2} дм²${feature.volume_cm3 ? ` · ${feature.volume_cm3} см³` : ""} · ${feature.operation_code} · ${feature.tolerance}`,
      ]);
    } else {
      rows.push([
        "Тег поверхности",
        `${feature.surface_kind}: ${feature.manual_area_dm2} дм² · ${feature.tolerance}`,
      ]);
    }
  }
  return rows;
}

export function reportNumber(value: number | null | undefined): string {
  return value == null ? "—" : value.toLocaleString("ru-RU", { maximumFractionDigits: 3 });
}

type ReportRow = [label: string, value: string];

export function quoteReportSections({
  request,
  result,
}: {
  request: CalculateRequest;
  result: CalculationResult;
}) {
  const selection = result.calculation_selection;
  const part: ReportRow[] = selection
    ? [...calculationSelectionRows(selection), ...(request.base_template ? templateRows(request) : [])]
    : templateRows(request);
  if (!selection && request.scad_code && request.base_template) {
    part.unshift(["Источник геометрии", "OpenSCAD"]);
  }
  part.push(...featureRows(request, result));
  if (request.surface_roughness_ra != null) {
    part.push(["Шероховатость Ra, мкм", reportNumber(request.surface_roughness_ra)]);
  }

  const prices: ReportRow[] = [
    ["Цена КП за деталь", result.price_per_part == null ? "—" : `${formatMoney(result.price_per_part)} ₽`],
    ["Цена КП за партию", result.batch_total_price == null ? "—" : `${formatMoney(result.batch_total_price)} ₽`],
  ];
  const material: ReportRow[] = [
    ["ISO-группа", request.material.iso_group],
    ["Плотность, г/см³", String(request.material.density_g_cm3)],
    ["Цена, ₽/кг", formatMoney(request.material.cost_per_kg)],
    ["Стружка, ₽/кг", formatMoney(request.material.scrap_price_per_kg)],
  ];
  const balance: ReportRow[] = [
    ["Диаметр проката, мм", reportNumber(result.standard_stock_diameter_mm)],
    ["Длина заготовки, мм", reportNumber(result.blank_length_mm)],
    ["Масса заготовки, кг", reportNumber(result.blank_weight_kg ?? result.m_gross_kg)],
    ["Масса детали, кг", reportNumber(result.net_weight_kg ?? result.m_net_kg)],
    ["Масса стружки, кг", reportNumber(result.chip_weight_kg)],
    ["Объём съёма, см³", reportNumber(result.v_removed_cm3)],
    ["КИМ, %", reportNumber(result.kim == null ? null : result.kim * 100)],
  ];
  const mass = result.mass_balance;
  if (mass) {
    const massText = (value: number) => value.toLocaleString("ru-RU", { maximumFractionDigits: 6 });
    balance.push(
      [mass.customer_part_kg > 0 ? "Исходная деталь заказчика, кг" : "Купленный материал на деталь, кг", massText(mass.customer_part_kg || mass.purchased_kg)],
      ["Масса перед мехобработкой, кг", massText(mass.before_machining_kg)],
      ["Масса пропила, кг", massText(mass.saw_kerf_kg)],
    );
  }

  const costs: ReportRow[] = [
    ["Материал с учётом стружки, ₽/шт", formatMoney(result.material_cost)],
    ["Инструмент, ₽/шт", result.tool_cost == null ? "—" : formatMoney(result.tool_cost)],
    ["Кооперация, ₽/шт", result.cooperation_cost == null ? "—" : formatMoney(result.cooperation_cost)],
  ];
  if (request.special_tool_cost != null) {
    costs.push(["Специнструмент, ₽/партия", formatMoney(request.special_tool_cost)]);
  }

  const time: ReportRow[] = [
    ["Машинное время, мин/шт", reportNumber(result.machine_time_per_unit_min ?? result.machine_time_min)],
    ["Подготовительно-заключительное время, мин/партия", reportNumber(result.setup_time_total_min ?? result.setup_time_min)],
    ["Производственный цикл партии, раб. дн.", reportNumber(result.production_cycle_working_days)],
  ];
  if (result.production_cycle_working_days != null) {
    time.push(
      ["Межоперационные паузы, раб. ч/партия", reportNumber(result.inter_operation_hours)],
      ["Срок кооперации, раб. дн.", reportNumber(result.cooperation_lead_days)],
    );
  }

  return { part, prices, material, balance, costs, time, operations: result.operations ?? [] };
}
