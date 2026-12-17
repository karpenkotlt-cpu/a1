import { describe, expect, it } from "vitest";

import type { CalculateRequest, CalculationResult } from "@/lib/constructor-types";
import { quoteReportSections } from "@/lib/quote-format";

const request: CalculateRequest = {
  project_id: "123e4567-e89b-12d3-a456-426614174000",
  batch_size: 3,
  material: {
    iso_group: "P",
    density_g_cm3: "7.82",
    k_mach_rough: "1.00",
    k_mach_finish: "1.00",
    cost_per_kg: "120.50",
    scrap_price_per_kg: "15.00",
    tool_wear: "1.00",
  },
  base_template: {
    type: "T1_STEPPED_SHAFT",
    dimensions: { steps: [{ diameter: 40, length: 50 }] },
  },
  features: [],
  margin_percent: "0.00",
  special_tool_cost: "0.00",
};

const result: CalculationResult = {
  v_net_cm3: 50,
  v_gross_cm3: 100,
  v_removed_cm3: 50,
  m_net_kg: 0.391,
  m_gross_kg: 0.782,
  material_cost: "5.00",
  machine_time_min: 1.2,
  setup_time_min: 4,
  price_per_part: "10.01",
  batch_total_price: "30.02",
};

describe("quoteReportSections", () => {
  it("показывает сохранённую цену партии и время старого расчёта", () => {
    const report = quoteReportSections({ request, result });
    expect(report.prices).toEqual([
      ["Цена КП за деталь", "10,01 ₽"],
      ["Цена КП за партию", "30,02 ₽"],
    ]);
    expect(report.time).toContainEqual(["Машинное время, мин/шт", "1,2"]);
    expect(report.operations).toEqual([]);
  });

  it("различает нулевые значения и пропуски детализации", () => {
    const report = quoteReportSections({
      request,
      result: { ...result, chip_weight_kg: 0, tool_cost: "0.00" },
    });
    expect(report.balance).toContainEqual(["Масса стружки, кг", "0"]);
    expect(report.balance).toContainEqual(["Длина заготовки, мм", "—"]);
    expect(report.costs).toContainEqual(["Инструмент, ₽/шт", "0,00"]);
    expect(report.costs).toContainEqual(["Кооперация, ₽/шт", "—"]);
  });

  it("помечает шаблонные элементы по сопоставлению с моделью", () => {
    const report = quoteReportSections({
      request: {
        ...request,
        base_template: {
          type: "T4_PLATE",
          dimensions: { length: 50, width: 50, height: 10 },
        },
        features: [
          {
            type: "HOLE_ARRAY",
            count: 6,
            diameter: 11,
            depth: 20,
            is_through: true,
            tolerance: "IT11",
            thread: null,
            counterbore_diameter: null,
            counterbore_depth: null,
            drill_type: "HSS",
          },
          {
            type: "RECT_POCKET",
            count: 3,
            length: 20,
            width: 12,
            depth: 5,
            tool_diameter: 8,
            tolerance: "IT11",
          },
        ],
      },
      result: {
        ...result,
        template_elements: [
          {
            kind: "HOLE_ARRAY",
            label: "6×Ø11 сквозные · IT11",
            declared_count: 6,
            found_count: 0,
            status: "outside_model",
            note: "",
          },
          {
            kind: "RECT_POCKET",
            label: "3× 20×12×5 · IT11",
            declared_count: 3,
            found_count: 1,
            status: "partial",
            note: "",
          },
        ],
      },
    });
    expect(report.part).toContainEqual([
      "Группа отверстий",
      "6×Ø11 сквозные · IT11 — вне модели, исключено из расчёта",
    ]);
    expect(report.part).toContainEqual(["Карман", "3× 20×12×5 · IT11 — в модели 1 из 3"]);
  });
});
