import type { CalculationResult } from "@/lib/constructor-types";

export const REPORT_SECTION_LABELS = {
  totals: "Итоги",
  passport: "Паспорт",
  material: "Материал",
  costs: "Затраты",
  time: "Время",
  route: "Техмаршрут",
  cutting_modes: "Режимы резания",
  drawing: "Требования чертежа",
  recommendations: "Рекомендации",
} as const;

export type ReportSection = keyof typeof REPORT_SECTION_LABELS;

export const FEEDBACK_STATUS_LABELS = {
  new: "Новое",
  in_progress: "В работе",
  closed: "Закрыто",
} as const;

export type FeedbackStatus = keyof typeof FEEDBACK_STATUS_LABELS;

export interface Recommendation {
  code: string;
  section: ReportSection;
  action: string;
  reason: string;
  step_id: string | null;
  variant_id: string | null;
}

export interface QuoteFeedback {
  id: number;
  quote_id: number;
  report_version: string;
  section: ReportSection;
  message: string;
  author_email: string;
  created_at: string;
  status: FeedbackStatus;
  review_version: number;
  reply: { message: string; author_email: string; created_at: string } | null;
}

export interface SupportFeedback extends QuoteFeedback {
  quote_name: string;
}

export function visibleReportSections(result: CalculationResult, hasDrawing: boolean): ReportSection[] {
  const sections: ReportSection[] = ["totals", "passport", "material", "costs", "time"];
  if (result.report?.stepped_shaft || result.report?.mesh_route?.features.length) sections.push("route");
  if (result.report?.stepped_shaft && result.report?.separate_cost) sections.push("cutting_modes");
  if (hasDrawing) sections.push("drawing");
  if (result.report?.recommendations?.length) sections.push("recommendations");
  return sections;
}

export const reportStepAnchor = (stepId: string) => `report-step-${stepId}`;
export const reportStockAnchor = (variantId: string) => `report-stock-${variantId}`;
export const reportFeedbackAnchor = (feedbackId: number) => `report-feedback-${feedbackId}`;
