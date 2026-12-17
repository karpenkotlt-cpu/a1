const SPEED = ["cutting_speed_m_min", "Скорость, м/мин"] as const;
const FEED = ["feed_mm_per_rev", "Подача, мм/об"] as const;
const DEPTH = ["depth_of_cut_mm", "Глубина, мм"] as const;

export const CUTTING_LIMIT_FIELDS = [SPEED, FEED, DEPTH] as const;
export const CUTTING_MODE_FIELDS = [SPEED, ["spindle_rpm", "Обороты, об/мин"], FEED, DEPTH] as const;

export type CuttingModeField = (typeof CUTTING_MODE_FIELDS)[number][0];

export interface CuttingParameterRange {
  minimum?: number | null;
  maximum?: number | null;
}

export type TurningCuttingLimits = Partial<Record<(typeof CUTTING_LIMIT_FIELDS)[number][0], CuttingParameterRange | null>>;

export interface TurningCuttingMode extends Record<CuttingModeField, number> {
  tool_name: string;
  working_diameter_mm?: number | null;
  source?: string | null;
}

export interface TurningCuttingCheck {
  max_rpm: number | null;
  tool_limits: TurningCuttingLimits | null;
  issues: string[];
  calculated_speed_m_min?: number | null;
  calculated_feed_mm_min?: number | null;
}
