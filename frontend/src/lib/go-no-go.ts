import type {
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";

export const KIM_BADGE = 0.3;

const SCRAP_RECOVERY = 0.7;

export function scrapLossPerUnit(
  request: CalculateRequest,
  result: CalculationResult,
): number | null {
  if (result.chip_weight_kg == null) return null;
  const price = parseFloat(request.material.cost_per_kg);
  const recovery = SCRAP_RECOVERY * parseFloat(request.material.scrap_price_per_kg);
  return result.chip_weight_kg * Math.max(0, price - recovery);
}
