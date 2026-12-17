export const TIME_SOURCE_LABELS = {
  trajectory: "Траектория CAM",
  measurement: "Замер",
  published_norm: "Опубликованная норма",
  q_s_estimate: "Оценка по Q/S",
  manual_confirmation: "Ручное подтверждение",
  rule_estimate: "Расчётное правило",
} as const;

export interface TimeSource {
  kind: keyof typeof TIME_SOURCE_LABELS;
  reference: string;
}

export interface TrajectoryTiming {
  segments: {
    kind: "cutting" | "approach_exit" | "rapid";
    length_mm: string | number;
    feed_mm_min: string | number;
    passes?: number;
  }[];
  tool_change_minutes_per_part?: string | number;
  inspection_minutes_per_part?: string | number;
}

export function timeSourceLabel(source: TimeSource) {
  return `${TIME_SOURCE_LABELS[source.kind]} · ${source.reference}`;
}

export function hasUnverifiedMachiningNorms(snapshot?: Record<string, unknown> | null) {
  const norms = snapshot?.machining_norms;
  return typeof norms === "object" && norms != null
    && "calibration_status" in norms && norms.calibration_status === "unverified";
}
