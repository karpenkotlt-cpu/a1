export type Role = "MANAGER" | "TECHNOLOGIST" | "ADMIN";

import type { TurningCuttingLimits } from "@/lib/cutting-mode";
import type { CalculationMode, SplitCenterProfile } from "@/lib/separate-cost";

import type {
  BaselineSnapshot,
  CalculateRequest,
  CalculationResult,
  RouteDeclarations,
} from "@/lib/constructor-types";

export type QuoteStatus = "draft" | "final";

export interface DrawingOcrSource {
  text: string;
  box: { left: number; top: number; right: number; bottom: number };
}

export interface DrawingRequirement {
  zone: string;
  nominal_mm: string | null;
  lower_deviation_mm: string | null;
  upper_deviation_mm: string | null;
  roughness_ra: string | null;
  hardness: string | null;
  note: string | null;
  source?: DrawingOcrSource | null;
}

export interface DrawingRecognition {
  zones: DrawingRequirement[];
}

export interface DrawingRequirements {
  version: string;
  zones: DrawingRequirement[];
  confirmed_at: string;
  confirmed_by: string;
}

export interface DrawingDocument {
  id: string;
  filename: string;
  media_type: "image/jpeg" | "image/png";
  size_bytes: number;
  width: number;
  height: number;
  sha256: string;
  created_at: string;
  confirmed_requirements: DrawingRequirements | null;
}

export interface QuoteDecision {
  code: "GO" | "ATTENTION" | "NO_GO";
  title: string;
  reasons: string[];
  production_cost_per_unit: string | null;
}

export interface Quote {
  id: number;
  name: string;
  project_id: string;
  batch_size: number;
  material_id: number | null;
  price_per_part: string | null;
  batch_total_price: string | null;
  author_email: string;
  created_at: string;
  status: QuoteStatus;
  calculation_mode?: CalculationMode;
  /** Этап 3: управленческие параметры заказа (совещание Go/No-Go) */
  target_price_per_unit: string | null;
  margin_pct: string;
}

export interface QuoteDetail extends Quote {
  request: CalculateRequest;
  result: CalculationResult;
  decision: QuoteDecision;
  /** Зафиксированный базовый вариант «что-если» (null — не сохранён). */
  baseline?: BaselineSnapshot | null;
  route_declarations?: RouteDeclarations | null;
  drawing?: DrawingDocument | null;
  report_version?: string;
  /** Слепок ставок на момент расчёта (Этап 3) */
  rates_snapshot?: Record<string, unknown> | null;
}

export type ToolResourceUnit = "parts" | "minutes" | "holes" | "inspections" | "insert_changes";

export interface ToolItem {
  id: string;
  name: string;
  designation: string | null;
  price: string;
  resource: string;
  resource_unit: ToolResourceUnit;
}

export interface ToolBasket {
  id: number;
  operation_group: string;
  material_iso_group: string;
  tool_set_cost: string;
  tool_life_min: string;
  regrindable: boolean;
  diameter_from_mm: string | null;
  diameter_to_mm: string | null;
  items?: ToolItem[] | null;
}

export interface OperationRate {
  id: number;
  material_iso_group: string;
  q_rough_cm3_min: string;
  s_finish_dm2_min: string;
}

export interface OperationRow {
  id: number;
  code: string;
  name: string;
  operation_type: string;
  work_center_group: string;
  min_tool_diameter_mm: string | null;
  setup_time_base_min: string;
  rates: OperationRate[];
}

export interface MarketBenchmark {
  amount: number | null;
  basis: string;
  sources: Record<string, string>;
}

export interface EquipmentMarketReference {
  checked_on: string;
  purchase: MarketBenchmark;
  rate_per_hour: MarketBenchmark;
}

export interface WorkCenterRow {
  id: number;
  code: string;
  name: string;
  machine_type: string;
  group_code: string;
  is_active: boolean;
  machine_rate_per_min: string | null;
  machine_cost: string | null;
  market_reference: EquipmentMarketReference | null;
  operator_rate_per_hour: string | null;
  equipment_type: string | null;
  specifications: string | null;
  data_reliability: string | null;
  split_cost_profile?: SplitCenterProfile | null;
  max_turning_diameter_mm?: string | null;
  spindle_power_kw?: string | null;
  max_rpm?: number | null;
  workspace_x_mm?: string | null;
  workspace_y_mm?: string | null;
  workspace_z_mm?: string | null;
  route_capabilities?: RouteCapability[];
}

export type WorkCenterCatalogFields = Pick<WorkCenterRow,
  "name" | "machine_type" | "group_code" | "equipment_type" | "specifications"
  | "data_reliability" | "is_active" | "machine_cost" | "machine_rate_per_min" | "max_turning_diameter_mm"
  | "max_rpm" | "spindle_power_kw" | "workspace_x_mm" | "workspace_y_mm" | "workspace_z_mm"
>;

export type RouteProcess = "sawing" | "turning" | "boring" | "face_recess"
  | "drilling" | "keyway" | "gear_cutting" | "milling";

export interface RouteToolPassport {
  name: string;
  iso_groups?: string[];
  registry_item_ids?: number[];
  min_diameter_mm?: number;
  max_diameter_mm?: number;
  reach_mm?: number;
  holder_diameter_mm?: number;
  corner_radius_mm?: number;
  min_first_cut_diameter_mm?: number;
  max_first_cut_diameter_mm?: number;
  slot_width_mm?: number;
  gear_module_mm?: number;
  gear_pressure_angle_deg?: number;
  turning_limits?: TurningCuttingLimits | null;
}

export interface RouteCapability {
  process: RouteProcess;
  workholding: string;
  max_part_diameter_mm?: number;
  max_part_length_mm?: number;
  min_helix_deg?: number;
  max_helix_deg?: number;
  tools: RouteToolPassport[];
}

/** Строка журнала изменений НСИ (audit trail, «честность» Этап 4). */
export interface NsiAuditRow {
  id: number;
  user_email: string;
  entity: string;
  entity_id: number | null;
  changes: Record<string, unknown>;
  created_at: string;
}

export interface CoefficientRow {
  id: number;
  coef_type: string;
  code: string;
  multiplier: string;
  description: string | null;
}

export interface AuxiliaryOperation {
  id: number;
  code: string;
  name: string;
  fixed_time_min: string;
  rate_per_min: string;
  is_active: boolean;
}

export interface DrillingRate {
  id: number;
  diameter_from_mm: string;
  diameter_to_mm: string;
  carbide_feed_mm_min: string;
  hss_feed_mm_min: string;
}

export interface AnalogueRow {
  quote_id: number;
  name: string;
  batch_size: number;
  price_per_part: string;
  author_email: string;
  created_at: string;
  deviation_percent: number;
}

export interface CapacityLoadRow {
  id: number;
  work_center_group: string;
  horizon_days: number;
  total_fund_minutes: string;
  scheduled_minutes: string;
  utilization_percent: number | null;
}

export const SERVICE_TYPE_TITLES: Record<string, string> = {
  HEAT_TREATMENT: "Термообработка",
  GALVANIZING: "Гальваника",
  ANODIZING: "Анодирование",
  LASER_CUT: "Лазерная резка",
  PAINTING: "Окраска",
};

export const UNIT_TITLES: Record<string, string> = {
  KG: "за кг",
  DM2: "за дм²",
  METER: "за пог. м",
  PIECE: "за шт",
};

export interface CooperationService {
  id: number;
  service_type: string;
  unit: string;
  price_per_unit: string;
  contractor: string | null;
  min_lot_qty: string;
}

export interface User {
  id: number;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
}

export interface Material {
  id: number;
  grade: string;
  gost: string | null;
  iso_group: string;
  density_g_cm3: string;
  machinability_factor: string;
  cost_per_kg: string;
  scrap_price_per_kg: string;
  k_mach_finish: string | null;
  tool_wear: string | null;
}
