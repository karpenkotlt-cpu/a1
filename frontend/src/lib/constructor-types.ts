import type { BatchCapacityLoad } from "@/lib/capacity";
import type { TurningCuttingCheck } from "@/lib/cutting-mode";
import type { Recommendation } from "@/lib/quote-report";
import type { StockProcurementReport, StockPurchaseSelection } from "@/lib/stock-procurement";
import type { CalculationMode, SeparateCostReport } from "@/lib/separate-cost";
import type { TimeSource } from "@/lib/time-norms";

export type TemplateType =
  | "T1_STEPPED_SHAFT"
  | "T2_BUSHING"
  | "T3_FLANGE"
  | "T4_PLATE"
  | "T5_HOUSING";

/** Режим конструктора: код OpenSCAD или 3D-модель с фичами.
 * TEMPLATE исключён («правки.md», Блок 1): интерфейс живёт в SCAD/STL;
 * шаблонные данные стора остаются источником для генерации кода и
 * авто-подбора base_template (backend требует шаблон при scad_code). */
export type ConstructorMode =
  | "SCAD_CUSTOMIZER"
  | "SCAD_RAW_CODE"
  | "MODEL";

/** Вкладка левого дока геометрии: «Дерево» инвариантно к режиму,
 * остальные синхронизированы с ConstructorMode. */
export type LeftTab = "tree" | "scad" | "model";

/** Вкладка правого дока экономики (CAD-Workbench). */
export type RightTab = "breakdown" | "structure" | "cooperation";

/** Режим отображения центрального вьюпорта: 2.5D-чертёж (ортокамера),
 * 3D-модель (перспектива) или оба рядом. */
export type ViewportMode = "25d" | "3d" | "split";

/** Стратегия заготовки MODEL-режима (backend BlankStrategy). */
export type BlankStrategy =
  | "BAR_OR_PLATE"
  | "CASTING_FORGING"
  | "REWORK_ONLY";

/** Источник фичи для бейджей FeatureTree («правки.md», Блок 2):
 * 'scad' — распознана из кода/модели автоматически, 'manual' —
 * добавлена пользователем вручную. UI-метаданные: в API-запрос
 * не отправляются (вырезаются вместе с id/enabled). */
export type FeatureOrigin = "scad" | "manual";

export type CsgProcessType =
  | "DRILL_HOLE"
  | "MILL_POCKET"
  | "MILL_SLOT"
  | "MILL_FACE"
  | "BORE_H7";

/** CSG-модификатор: физический вырез в 3D-модели (MODEL-режим).
 *
 * declare: "CUT" — вырезается из загруженной сетки (доработка);
 * "EXISTING" — фича уже в геометрии (модель = финальная деталь):
 * клик объявляет переход, объём считается аналитически и исключается
 * из базового съёма (полный цикл изготовления). */
export interface CsgFeature {
  type: "CSG_FEATURE";
  id: string;
  enabled: boolean;
  origin?: FeatureOrigin;
  feature_id: string;
  name: string;
  declare?: "CUT" | "EXISTING";
  process_type: CsgProcessType;
  /** cylinder(h=,d=/r=/d1=/d2=) или cube([L,W,H]) — whitelist backend */
  primitive: string;
  translate_xyz: [number, number, number];
  rotate_xyz: [number, number, number];
  pattern_count: number;
  pattern_kind: "ANGULAR" | "LINEAR_X" | "LINEAR_Y";
  pattern_step_mm: number;
  tool_diameter_mm: number;
  tolerance: string;
  thread: string | null;
  drill_type: "CARBIDE" | "HSS";
}

/** Тег поверхности: точность на существующей геометрии (без выреза). */
export interface SurfaceTagFeature {
  type: "SURFACE_TAG";
  id: string;
  enabled: boolean;
  origin?: FeatureOrigin;
  feature_id: string;
  name: string;
  surface_kind: "BORE" | "FACE" | "OUTER";
  manual_area_dm2: number;
  tolerance: string;
}

/** Профильная зона (зубья/шлицы/сложный контур): без примитива —
 * площадь (+опц. объём) тарифицируются выбранной операцией справочника. */
export interface ProfileZoneFeature {
  type: "PROFILE_ZONE";
  id: string;
  enabled: boolean;
  origin?: FeatureOrigin;
  feature_id: string;
  name: string;
  area_dm2: number;
  volume_cm3: number | null;
  operation_code: string;
  tolerance: string;
}

export interface Step {
  diameter: number;
  length: number;
}

export interface T1Dimensions {
  steps: Step[];
}

export interface T2Dimensions {
  outer_steps: Step[];
  inner_steps: Step[];
}

export interface T3Dimensions {
  outer_diameter: number;
  thickness: number;
  center_hole_diameter: number;
}

export interface T4Dimensions {
  length: number;
  width: number;
  height: number;
}

export interface T5Dimensions {
  length: number;
  width: number;
  height: number;
  removal_ratio: number;
}

export interface HoleArrayFeature {
  type: "HOLE_ARRAY";
  id: string;
  enabled: boolean;
  origin?: FeatureOrigin;
  /** Строка SCAD-кода — источник распознавания (подсветка «Блок 3.3»). */
  source_line?: number | null;
  /** Переменная-ползунок Customizer — источник главного размера. */
  source_var?: string | null;
  count: number;
  diameter: number;
  depth: number;
  is_through: boolean;
  tolerance: string;
  thread: string | null;
  counterbore_diameter: number | null;
  counterbore_depth: number | null;
  drill_type: "CARBIDE" | "HSS";
}

export interface RectPocketFeature {
  type: "RECT_POCKET";
  id: string;
  enabled: boolean;
  origin?: FeatureOrigin;
  /** Строка SCAD-кода — источник распознавания (подсветка «Блок 3.3»). */
  source_line?: number | null;
  /** Переменная-ползунок Customizer — источник главного размера. */
  source_var?: string | null;
  count: number;
  length: number;
  width: number;
  depth: number;
  tool_diameter: number;
  tolerance: string;
}

export type ConstructorFeature =
  | HoleArrayFeature
  | RectPocketFeature
  | CsgFeature
  | SurfaceTagFeature
  | ProfileZoneFeature;

export type CalculateFeature =
  | Omit<
      HoleArrayFeature,
      "id" | "enabled" | "origin" | "source_line" | "source_var"
    >
  | Omit<
      RectPocketFeature,
      "id" | "enabled" | "origin" | "source_line" | "source_var"
    >
  | Omit<CsgFeature, "id" | "enabled" | "origin">
  | Omit<SurfaceTagFeature, "id" | "enabled" | "origin">
  | Omit<ProfileZoneFeature, "id" | "enabled" | "origin">;

export interface MaterialInput {
  iso_group: string;
  k_mach_rough: string;
  k_mach_finish: string;
  density_g_cm3: string;
  cost_per_kg: string;
  scrap_price_per_kg: string;
  tool_wear: string;
}

export interface CooperationLine {
  service_id: number;
  qty_override: string | null;
}

export type BlankShape = "AUTO" | "ROUND" | "PLATE";
export type PlateDimensions = [number, number, number];

export interface StepHoleChoice {
  face_ids: number[];
  operation: "drilling" | "hole_milling";
  basis: string;
}

export interface StepHoleReview {
  mesh_sha256: string;
  choices: StepHoleChoice[];
}

export interface ManualSetupLink {
  operation_id: string;
  step_face_ids: number[];
  status: "candidate" | "confirmed";
  evidence: string;
}

export interface SetupReference {
  schema_version: 1;
  purpose: "route_reference";
  part: { designation: string; step_sha256: string; occurrence_id: string | null };
  source: { file_name: string; sha256: string } | null;
  stock: { length_width_height_mm: PlateDimensions };
  setups: { operations: { id: string; cam_name: string }[] }[];
  geometry_links: {
    operation_id: string;
    step_face_ids: number[];
    diameter_mm: number;
    review_status: string;
    evidence: string;
  }[];
  manual_links?: ManualSetupLink[];
}

export interface SetupReferenceReport {
  status: "compared" | "recognition_unavailable" | "revision_mismatch" | "occurrence_mismatch" | "stock_mismatch";
  designation: string;
  source: SetupReference["source"];
  expected_stock_mm: PlateDimensions;
  actual_stock_mm: PlateDimensions | null;
  comparison: {
    setup_counts: { sheet: number; calculation: number };
    operation_counts: { sheet: number; calculation: number };
    unlinked_sheet_operations: string[];
    geometry_checks: {
      operation_id: string;
      cam_name: string;
      expected_process: StepHoleChoice["operation"] | null;
      step_face_ids: number[];
      diameter_mm: number | null;
      geometry_link_status: string;
      manual_status?: ManualSetupLink["status"] | null;
      evidence: string;
      status: "same_process" | "process_differs" | "geometry_missing" | "geometry_ambiguous" | "geometry_only";
      route_candidates: {
        op_id: string;
        process: string;
        method_basis: string | null;
        target_feature_ids: string[];
      }[];
    }[];
  } | null;
}

export interface StepResidualDecision {
  fingerprint: string;
  evidence: string;
  approved_by_id: number;
  approved_by_name: string;
  approved_at: string;
}

export interface StepResidualApproval extends StepResidualDecision {
  signature: string;
}

export interface StepResidualReview {
  fingerprint: string;
  decision: StepResidualDecision | null;
}

interface ToolAccessMesh {
  stl_id: string;
  revision_sha256: string;
}

export interface StepToolAccessPlan {
  step_sha256: string;
  mesh_sha256: string;
  occurrence_id?: string | null;
  plate_dimensions_mm: PlateDimensions;
  cases: {
    name: string;
    setup_id: string;
    operation_id: string;
    operation_type: string;
    target_feature_ids: string[];
    source_reference: string;
    workpiece: ToolAccessMesh;
    fixtures: Record<string, ToolAccessMesh>;
    allowed_removal?: ToolAccessMesh | null;
    motion: {
      tip_end_mm: [number, number, number];
      axis_toward_holder: [number, number, number];
      travel_mm: number;
      clearance_mm: number;
      phase: "approach" | "cutting";
    };
    tool: {
      cutter_diameter_mm: number;
      cutting_length_mm: number;
      shank_diameter_mm: number;
      stickout_mm: number;
      holder_diameter_mm: number;
      holder_length_mm: number;
    };
  }[];
}

type ToolAccessStatus = "clear" | "blocked" | "incomplete";

export interface StepToolAccessReport {
  status: ToolAccessStatus;
  detail?: string | null;
  cases: {
    name: string;
    setup_id: string;
    operation_id: string;
    status: ToolAccessStatus;
    detail?: string | null;
    collisions: {
      component: "setup" | "cutter" | "shank" | "holder";
      obstacle: "finished_part" | "workpiece" | "fixture";
      intersection_mm3: number;
      fixture_id?: string | null;
    }[];
  }[];
}

export interface CalculateRequest {
  project_id: string;
  batch_size: number;
  capacity_horizon_days?: number;
  material: MaterialInput;
  material_id?: number | null;
  material_override_reason?: string | null;
  stock_assortment_id?: number | null;
  stock_purchase?: StockPurchaseSelection | null;
  /** MODEL-режим: null (источник модели — scad_code/model_stl_id). */
  base_template:
    | {
        type: TemplateType;
        dimensions:
          | T1Dimensions
          | T2Dimensions
          | T3Dimensions
          | T4Dimensions
          | T5Dimensions;
      }
    | null;
  features: CalculateFeature[];
  margin_percent: string;
  special_tool_cost: string;
  cooperation?: CooperationLine[];
  /** Код OpenSCAD: геометрия расчёта берётся из STL-сетки (backend). */
  scad_code?: string;
  /** --- MODEL-режим (план замены шаблонов на модели) --- */
  blank_strategy?: BlankStrategy;
  allowance_mm?: number;
  blank_shape?: BlankShape | null;
  plate_dimensions_mm?: PlateDimensions | null;
  model_stl_id?: string;
  step_hole_review?: StepHoleReview | null;
  step_residual_approval?: StepResidualApproval | null;
  step_tool_access?: StepToolAccessPlan | null;
  setup_reference?: SetupReference | null;
  route_declarations?: RouteDeclarations | null;
  /** Этап 2: шероховатость Ra (мкм); Ra <= 1.6 — коэффициент чистового прохода */
  surface_roughness_ra?: number | null;
  shaft_route_edit?: ShaftRouteEdit | null;
  calculation_mode?: CalculationMode;
  cost_policy_version?: number | null;
}

export interface ScadPreviewMeta {
  mesh_sha256?: string;
  bbox_mm: number[];
  v_net_cm3: number;
  valid_for_calculation: boolean;
  compile_ms: number;
  detected_morphology?: string;
  /** Авто-этапы обработки (Система определения этапов, /scad/preview). */
  suggested_route?: SuggestedRoute | null;
  recognition?: PartRecognitionResult | null;
}

export interface StepAssemblyPosition {
  occurrence_id: string;
  definition_id: string;
  name: string;
  assembly_path: string;
  multiplicity: number;
  transform_mm: [
    [number, number, number, number],
    [number, number, number, number],
    [number, number, number, number],
  ];
}

export interface StepAssemblyCatalog {
  kind: "assembly";
  revision_sha256: string;
  positions: (StepAssemblyPosition & { review_reason: string | null })[];
}

export interface PartRecognitionResult {
  schema_version: "2.0.0";
  part_id: string;
  source: {
    format: "step" | "stl" | "scad";
    revision_sha256: string;
    mesh_sha256?: string;
    units_original: string;
    healing_applied: string[];
    face_triangle_ranges?: [number, number, number][];
    assembly_position?: StepAssemblyPosition | null;
  };
  geometry_summary: {
    part_volume_mm3: number;
    bbox_dimensions_mm: [number, number, number];
  } | null;
  step_inspection?: {
    triangle_count: number;
    initial_triangle_count?: number | null;
    route_triangle_limit: number | null;
    unresolved_face_ids: number[];
  } | null;
  volume_balance?: {
    status: "balanced" | "review_required" | "unmeasured" | "technologist_confirmed";
    initial_removal_mm3: number;
    unaccounted_residual_mm3: number | null;
    residual_ratio_pct?: number | null;
  } | null;
  review_required: boolean;
  review_reasons: string[];
}

export type StepReviewSelection = number | number[] | "all" | null;

/** Снимок загруженного STL (ответ /scad/upload). */
export interface UploadedStlMeta {
  mesh_sha256?: string;
  stl_id: string;
  cad_revision_id?: string | null;
  source_unchanged?: boolean;
  route_declarations?: RouteDeclarations | null;
  bbox_mm: number[];
  v_net_cm3: number;
  is_watertight: boolean;
  valid_for_calculation: boolean;
  detected_morphology: string;
  /** Авто-этапы обработки (Система определения этапов, /scad/upload). */
  suggested_route?: SuggestedRoute | null;
  recognition?: PartRecognitionResult | null;
}

/** КТЭ технологической последовательности (зона Z — координаты STL,
 * для подсветки поясом/гранями во вьюпорте). */
export interface RouteRadialCut {
  x_mm: number;
  y_mm: number;
  z_min_mm: number;
  z_max_mm: number;
  r_inner_mm: number;
  r_outer_mm: number;
}

export interface RouteSlotCut {
  x_mm: number;
  y_mm: number;
  z_min_mm: number;
  z_max_mm: number;
  width_mm: number;
  radius_mm: number;
  angle_rad: number;
}

export interface RouteProfileCut {
  x_mm: number;
  y_mm: number;
  z_min_mm: number;
  z_max_mm: number;
  width_mm: number;
  length_mm: number;
  angle_rad: number;
  profile_xy: [number, number][];
  frame?: RouteCutFrame | null;
}

export interface RouteCutFrame {
  origin: [number, number, number];
  u: [number, number, number];
  v: [number, number, number];
  normal: [number, number, number];
}

export interface GearDeclaration {
  teeth: number;
  module_mm: number;
  helix_deg: number;
  pressure_angle_deg: number;
}

export interface RouteDeclarations {
  gear?: GearDeclaration;
  bore_tolerance?: string;
  keyway_tolerance?: string;
}

export interface RouteGear {
  teeth: number;
  module_mm: number | null;
  pressure_angle_deg: number | null;
  helix_deg: number;
  width_mm: number;
  /** mesh — модуль оценён по диаметру вершин сетки, угол профиля принят по умолчанию */
  source: "mesh" | "scad" | "manual";
}

/** Шаблонный элемент (отверстия/карман) против геометрии модели. */
export interface TemplateElementMatch {
  kind: "HOLE_ARRAY" | "RECT_POCKET";
  label: string;
  declared_count: number;
  found_count: number;
  status: "matched" | "partial" | "outside_model";
  note: string;
}

export interface RouteResources {
  status: "compatible" | "needs_data" | "incompatible" | "setup_review";
  candidates: {
    center_code: string;
    center_name: string;
    workholding: string;
    tools: string[];
    selected_tool?: string | null;
    tool_registry_item_ids?: number[];
  }[];
  reason?: string | null;
}

export interface RecognizedRouteFeature {
  step_order: number;
  setup_number: number;
  operation_code: string;
  title: string;
  z_start_mm: number;
  z_end_mm: number;
  diameter_mm: number;
  length_mm: number;
  volume_mm3: number;
  /** Ø границы расточки/выточки (кольцо от него, не от оси). */
  inner_diameter_mm?: number;
  hole_count: number;
  source_type: string;
  /** Точный булев объём стружки перехода (Delta Guard; null — остаточный). */
  exact_volume_mm3?: number | null;
  /** Диапазон Ø перехода d_from → d_to (трассируемость, Этап 4). */
  d_from_mm?: number | null;
  d_to_mm?: number | null;
  /** Переменные OpenSCAD, совпавшие с Ø/зоной перехода (Parameter Linker). */
  scad_param_names?: string[];
  /** Строка объявления первой совпавшей переменной (подсветка в RAW). */
  scad_line_range?: [number, number] | null;
  feature_id?: string | null;
  plan_step_id?: string;
  assigned_resource?: RouteResources["candidates"][number] | null;
  setup_title?: string | null;
  depends_on?: string[];
  face_ranges?: [number, number][] | null;
  cut_zones?: (RouteRadialCut | RouteSlotCut | RouteProfileCut)[];
  show_cut_zone?: boolean;
  method_review?: boolean;
  method_basis?: string | null;
  hole_review_face_ids?: number[] | null;
  azimuth_deg?: number | null;
  through?: boolean;
  opens_into_passage?: boolean;
  /** Прогоны смежных интервалов покрытия (пунктир зоны без пересечения
   * непокрытых участков — конверт z-диапазона «резал» деталь). */
  zone_segments?: [number, number][] | null;
  resources?: RouteResources | null;
}

/** Сверка закона сохранения стружки (Volumetric Delta Guard). */
export interface ChipVolumeBalance {
  residual_z_range_mm?: [number, number] | null;
  exact_removed_mm3: number;
  features_sum_mm3: number;
  residual_mm3: number;
  deviation_percent: number;
}

/** Авто-определённый маршрут: семейство детали + заготовка + этапы
 * (SequenceEngine; информационный — расчёт стоимости не меняет). */
export interface SuggestedRoute {
  route_source?: "calculation";
  mesh_sha256?: string | null;
  cut_ref?: string | null;
  part_family: string;
  needs_reposition: boolean;
  recommended_aux_codes: string[];
  features: RecognizedRouteFeature[];
  stock_diameter_mm: number | null;
  stock_length_mm: number | null;
  stock_box_mm: number[] | null;
  blank_volume_mm3: number;
  net_volume_mm3: number;
  removed_volume_mm3: number;
  chamfer_count: number;
  groove_count: number;
  chip_volume_balance?: ChipVolumeBalance | null;
  remaining_removed_mm3?: number | null;
  /** Габаритные лимиты оборудования (честность маршрута, Этап 3). */
  equipment_warnings?: string[] | null;
  stock_center_xy?: [number, number];
  stock_z_start_mm?: number | null;
  mesh_face_count?: number | null;
  /** Лежачая деталь анализировалась повёрнутой осью на Z: зоны, центр
   * заготовки и Z-интервалы — в повёрнутой системе (разворот — фронт). */
  axis_rotation?: "x" | "y" | null;
  gear?: RouteGear | null;
  bore_tolerance?: string | null;
  keyway_tolerance?: string | null;
  diagnostics?: string[];
}

export interface OperationBreakdown {
  code: string;
  name: string;
  machine_time_min: number;
  setup_time_min: number;
  machine_rate_per_min: string | null;
  cost: string;
  tool_cost?: string;
  pending_reason?: string | null;
  time_lines?: CalculationTimeLine[] | null;
  charges?: CalculationCharge[] | null;
  route_step_ids?: string[] | null;
}

export interface CalculationTimeLine {
  title: string;
  minutes: number;
  basis?: number | null;
  basis_unit?: string | null;
  effective_rate?: number | null;
  time_source?: TimeSource | null;
}

export interface CalculationCharge {
  title: string;
  amount: string | null;
  basis?: number | string | null;
  basis_unit?: string | null;
  rate?: string | null;
  rate_unit?: string | null;
  source?: string | null;
}

export interface CooperationBreakdown {
  name: string;
  unit: string;
  qty: string;
  unit_price: string;
  cost: string;
}

interface RoundStockState {
  diameter_mm: number;
  length_mm: number;
  volume_mm3: number;
  mass_kg: number;
}

export interface RoundStockSnapshot {
  variant_id: string;
  rule_version: number;
  purchase: RoundStockState;
  after_sawing: RoundStockState;
  saw_kerf_mm: number;
  facing_allowance_mm: number;
}

export type ShaftResourceSelection = Pick<
  RouteResources["candidates"][number],
  "center_code" | "workholding"
>;

export interface ShaftRouteEdit {
  steps: { step_id: string; setup_number: number }[];
  setup_resources: Record<number, ShaftResourceSelection>;
}

export interface PlanStep {
  step_id: string;
  step_order: number;
  operation_code: string;
  title: string;
  depends_on: string[];
  setup_number: number;
  execution: "machine";
  geometry: {
    z_start_mm: number;
    z_end_mm: number;
    diameter_mm: number;
    d_from_mm: number | null;
    d_to_mm: number | null;
    zone_segments: [number, number][];
    cut_zones: RouteRadialCut[];
    face_ranges?: [number, number][] | null;
  };
  removed_mm3: number | null;
  time_status: "grouped" | "confirmed" | "missing";
  norm_code: string | null;
  resources: RouteResources;
  assigned_resource: RouteResources["candidates"][number] | null;
  resource_source: "automatic" | "manual" | null;
  cutting_mode_check?: TurningCuttingCheck | null;
}

export interface SteppedShaftReport {
  mesh_sha256?: string | null;
  cut_ref?: string | null;
  stock: {
    variant_id: string;
    rule_version: number;
    purchase: RoundStockState;
    after_sawing: RoundStockState;
    saw_kerf_mm: number;
    facing_allowance_mm: number;
  };
  steps: PlanStep[];
  axis_rotation: "x" | "y" | null;
  stock_center_xy: [number, number];
  stock_z_start_mm: number;
  mesh_face_count: number;
  total_removed_mm3: number;
  allocated_removed_mm3: number | null;
  remaining_removed_mm3: number | null;
  diagnostics: string[];
}

export interface StockVariant {
  stock: SteppedShaftReport["stock"];
  assortment_id: number | null;
  standard: string | null;
  kim: number;
  cost_per_kg: string;
  purchase_cost_unit: string;
  purchase_cost_batch: string;
  applicability: "compatible" | "needs_data" | "incompatible";
  notes: string[];
  production_cost_batch?: string | null;
  stock_purchase?: StockPurchaseSelection | null;
  estimated_working_days?: number | null;
  machining_ends_at?: string | null;
}

export interface StockComparisonSnapshot {
  variants: StockVariant[];
  selected_variant_id: string;
  recommended_variant_id: string | null;
  recommendation_basis?: "material_only" | "production" | "calendar";
}

export interface BatchPrice {
  batch_size: number;
  price_per_part: string | null;
  batch_total_price: string | null;
  calculation_selection?: CalculationSelection | null;
}

export interface CalculationSelection {
  rules_version: number;
  geometry_source: "template" | "scad" | "stl" | "step";
  geometry_method: "template" | "scad_override" | "model";
  template_type: TemplateType | null;
  calculation_mode: CalculationMode;
  stock_strategy: "BAR_OR_PLATE" | "CASTING_FORGING" | "REWORK_ONLY";
  stock_shape: "ROUND" | "PLATE" | null;
  detected_morphology: string | null;
  operation_codes: string[];
  reason: string;
  review_reasons: string[];
}

/** Зафиксированный базовый вариант «что-если» (План улучшений 1.2 / P2):
 * снапшот request+result на момент фиксации; дельты считает фронт. */
export interface BaselineSnapshot {
  name: string;
  request: CalculateRequest;
  result: CalculationResult;
  created_at: string;
}

export interface CalculationResult {
  material_charges?: CalculationCharge[] | null;
  production_cost_per_part?: string | null;
  v_net_cm3: number;
  v_gross_cm3: number;
  v_removed_cm3: number;
  m_net_kg: number;
  m_gross_kg: number;
  material_cost: string | null;
  machine_time_min: number;
  setup_time_min: number;
  price_per_part: string | null;
  batch_total_price: string | null;
  tool_cost?: string | null;
  cooperation_cost?: string;
  operations?: OperationBreakdown[];
  cooperations?: CooperationBreakdown[];
  margin_multiplier?: number;
  capacity_utilization_percent?: number | null;
  bottleneck_group?: string | null;
  floor_price_per_part?: string | null;
  /** --- Этап 1 (ТЭО/Go-No-Go): прокат ГОСТ, материальный баланс, КИМ --- */
  standard_stock_diameter_mm?: number | null;
  blank_length_mm?: number | null;
  round_stock?: RoundStockSnapshot | null;
  stock_box_mm?: [number, number, number] | null;
  blank_weight_kg?: number | null;
  net_weight_kg?: number | null;
  chip_weight_kg?: number | null;
  mass_balance?: {
    purchased_kg: number;
    customer_part_kg: number;
    before_machining_kg: number;
    finished_part_kg: number;
    saw_kerf_kg: number;
    chips_kg: number;
  } | null;
  kim?: number | null;
  /** --- Этап 2 (ТЭО): установы, ПЗВ, вспомогательное время --- */
  machine_time_per_unit_min?: number | null;
  setup_time_total_min?: number | null;
  setup_cost_share_per_unit?: string | null;
  aux_setup_time_per_unit_min?: number;
  setup_count?: number;
  /** --- Этап 3 (ТЭО): APS-календарь и светофор мощности --- */
  production_cycle_working_days?: number | null;
  inter_operation_hours?: number;
  cooperation_lead_days?: number;
  capacity_zone?: string | null;
  capacity_zone_title?: string | null;
  /** Слепок ставок на момент расчёта (заморозка нормативов) */
  rates_snapshot?: Record<string, unknown> | null;
  /** --- MODEL-режим (аддитивно) --- */
  required_setups_count?: number;
  requires_5axis?: boolean;
  detected_morphology?: string | null;
  /** Предупреждения движка (P0): вне-диапазонные диаметры, нет корзины */
  warnings?: string[];
  missing_normatives?: string[];
  /** Шаблонные элементы, сопоставленные с моделью: вне модели — исключены */
  template_elements?: TemplateElementMatch[] | null;
  calculation_version?: string | null;
  calculation_selection?: CalculationSelection | null;
  report?: {
    schema_version: number;
    route_ledger?: RouteLedger | null;
    stepped_shaft?: SteppedShaftReport | null;
    separate_cost?: SeparateCostReport | null;
    stock_comparison?: StockComparisonSnapshot | null;
    mesh_route?: SuggestedRoute | null;
    recognition?: PartRecognitionResult | null;
    step_residual_review?: StepResidualReview | null;
    step_tool_access?: StepToolAccessReport | null;
    setup_reference?: SetupReferenceReport | null;
    stock_procurement?: StockProcurementReport | null;
    capacity_load?: BatchCapacityLoad | null;
    recommendations?: Recommendation[];
  } | null;
}

export interface RouteLedger {
  unallocated_mm3: number | null;
  rows: {
    step_id: string;
    operation_code: string;
    title: string;
    setup_number: number | null;
    removed_mm3: number | null;
    finish_area_mm2: number | null;
    resource: RouteResources["candidates"][number] | null;
    time_status: "confirmed" | "grouped" | "estimated" | "missing";
    norm_source: string | null;
    minutes_per_part: string | null;
    setup_minutes_per_batch: string | null;
    time_source?: TimeSource | null;
    setup_time_source?: TimeSource | null;
    operator_minutes_per_batch?: string | null;
    operation_indices: number[];
    cost_line_indices: number[];
    review_reason: string | null;
  }[];
}

export const TOLERANCE_OPTIONS = [
  "IT12-14",
  "IT10-11",
  "IT8-9",
  "IT7",
  "IT6",
] as const;
