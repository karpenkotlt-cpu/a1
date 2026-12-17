import type { CalculateRequest } from "@/lib/constructor-types";

/** P4 «Песочница норматива»: эталонная деталь (втулка DOCX-контракта,
 * ISO P, партия 20) — заведомо валидный расчёт с известным маршрутом
 * (TURN_CNC_EXT + TURN_CNC_INT + сверление). Управляется со страницы /rates. */
export const SANDBOX_REQUEST: CalculateRequest = {
  project_id: "00000000-0000-4000-8000-000000000001",
  batch_size: 20,
  material: {
    iso_group: "P",
    k_mach_rough: "1.00",
    k_mach_finish: "1.00",
    density_g_cm3: "7.85",
    cost_per_kg: "120.50",
    scrap_price_per_kg: "15.00",
    tool_wear: "1.00",
  },
  base_template: {
    type: "T2_BUSHING",
    dimensions: {
      outer_steps: [
        { diameter: 160, length: 20 },
        { diameter: 100, length: 60 },
      ],
      inner_steps: [
        { diameter: 72, length: 35 },
        { diameter: 60, length: 45 },
      ],
    },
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
      drill_type: "CARBIDE",
    },
  ],
  margin_percent: "35.00",
  special_tool_cost: "0.00",
};

export type SandboxKind =
  | "Q_ROUGH"
  | "S_FINISH"
  | "MACHINE_RATE"
  | "KIT"
  | "DRILL_FEED";

export interface SandboxOverride {
  kind: SandboxKind;
  value: string;
  operation_code?: string;
  drill_type?: "CARBIDE" | "HSS";
}

export const SANDBOX_KIND_TITLES: Record<SandboxKind, string> = {
  Q_ROUGH: "Q — черновая производительность, см³/мин",
  S_FINISH: "S — чистовая производительность, дм²/мин",
  MACHINE_RATE: "Ставка минуты станка, ₽/мин",
  KIT: "KIT — коэффициент квалитета",
  DRILL_FEED: "Подача сверления, мм/мин",
};

export const NEEDS_OPERATION: SandboxKind[] = [
  "Q_ROUGH",
  "S_FINISH",
  "MACHINE_RATE",
];
