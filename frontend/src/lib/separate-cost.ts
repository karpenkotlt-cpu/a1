import type { TurningCuttingMode } from "@/lib/cutting-mode";
import type { TimeSource, TrajectoryTiming } from "@/lib/time-norms";
import type { ToolItem } from "@/lib/types";

export type CalculationMode = "integral" | "separate";

export const CALCULATION_MODE_LABELS: Record<CalculationMode, string> = {
  integral: "Интегральная ставка",
  separate: "Раздельный",
};

export const COST_ARTICLE_TITLES = {
  material_purchase: "Закупка заготовки",
  scrap_credit: "Возврат отходов",
  material_tzr: "Транспортно-заготовительные расходы",
  labor: "Основной ФОТ",
  additional_labor: "Дополнительный ФОТ",
  contributions: "Взносы",
  depreciation: "Амортизация",
  energy: "Электроэнергия",
  tools: "Инструмент",
  special_tools: "Специнструмент",
  cooperation: "Кооперация",
  shop_overhead: "РСЭО",
  plant_overhead: "Общехозяйственные расходы",
  commercial: "Коммерческие расходы",
  markup: "Наценка",
} as const;

export type CostArticle = keyof typeof COST_ARTICLE_TITLES;
export type PercentArticle = "material_tzr" | "additional_labor" | "contributions"
  | "shop_overhead" | "plant_overhead" | "commercial";

export interface PercentRule {
  percent: string;
  base: CostArticle[];
}

export interface CostPolicy extends Record<PercentArticle, PercentRule> {
  name: string;
  rounding: "HALF_UP" | "HALF_EVEN";
  scrap_recovery: string;
  energy_tariff_per_kwh: string;
  floor_articles: CostArticle[];
}

export interface CostPolicyVersion extends CostPolicy {
  version: number;
}

export interface SplitCenterProfile {
  operator_rate_per_hour: string | null;
  depreciation_per_hour: string | null;
  electric_power_kw: string | null;
  electric_load_factor: string | null;
}

export interface ToolItemUse {
  item_id: string;
  quantity: number;
}

export interface ShaftCostNorms {
  route_key: string;
  steps: Record<string, {
    minutes_per_part: string;
    operator_fraction: string;
    tool_basket_code: string | null;
    tool_items?: ToolItemUse[] | null;
    cutting_mode?: TurningCuttingMode | null;
    time_source?: TimeSource | null;
    trajectory?: TrajectoryTiming | null;
  }>;
  setups: Record<number, {
    minutes_per_batch: string;
    operator_fraction: string;
    time_source?: TimeSource | null;
  }>;
}

interface ShaftCostNormsVersion extends ShaftCostNorms {
  version: number;
}

export interface CostAmount {
  batch: string | null;
  unit: string | null;
}

interface ToolCostFactors {
  material_wear: string;
  replacement: string;
  regrind_cost: string;
  regrind_resource: number;
}

export interface CostLine {
  code: CostArticle;
  title: string;
  step_id: string | null;
  setup_number: number | null;
  is_setup: boolean;
  source: string;
  basis: string | null;
  basis_unit: string | null;
  rate: string | null;
  rate_unit: string | null;
  amount: CostAmount;
  missing_reason: string | null;
  tool_item?: (ToolItemUse & { item: ToolItem | null; factors: ToolCostFactors | null }) | null;
}

interface EnergyLine {
  step_id: string | null;
  setup_number: number | null;
  is_setup: boolean;
  center_code: string | null;
  power_type: "electric";
  power_kw: string | null;
  hours: string | null;
  load_factor: string | null;
  tariff_per_kwh: string | null;
  kwh: string | null;
  amount: CostAmount;
}

export interface ChargedTime {
  step_id: string | null;
  setup_number: number | null;
  is_setup: boolean;
  title: string;
  center_code: string | null;
  minutes_per_part: string | null;
  minutes_per_batch: string | null;
  operator_fraction: string | null;
  time_source?: TimeSource | null;
  cutting_minutes_per_part?: string | null;
}

export interface ShaftTimePlan {
  intervals: {
    step_id: string;
    title: string;
    center_code: string | null;
    start_min: string;
    end_min: string;
    duration_min: string;
  }[];
  time_per_unit_with_setup_min: string;
  work_minutes_batch: string;
  setup_minutes_batch: string;
  workday_minutes: number;
  work_center_transitions: number;
  pause_per_transition_minutes: number;
  inter_operation_minutes: number;
  cooperation_lead_days: number;
  working_days: number;
}

export interface SeparateCostReport {
  route_key: string;
  policy: CostPolicyVersion | null;
  norms: ShaftCostNormsVersion | null;
  profiles: Record<string, SplitCenterProfile>;
  lines: CostLine[];
  tooling_total?: CostAmount | null;
  energy: EnergyLine[];
  time: ChargedTime[];
  time_plan?: ShaftTimePlan | null;
  technology: CostAmount;
  shop: CostAmount;
  production: CostAmount;
  full: CostAmount;
  floor: CostAmount;
  price: CostAmount;
  structure: { title: string; amount: CostAmount }[];
  missing: string[];
}
