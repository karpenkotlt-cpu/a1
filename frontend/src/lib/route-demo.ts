import type { CalculateRequest, CalculationResult } from "@/lib/constructor-types";
import type { ShaftTimePlan } from "@/lib/separate-cost";
import type { QuoteDecision } from "@/lib/types";

export const DEMO_REPORTS = {
  t1: {
    href: "/rates/route-demo/t1",
    endpoint: "/route-demo/t1/1",
    label: "Демо раздельного расчёта T1",
  },
  worm: {
    href: "/rates/route-demo",
    endpoint: "/route-demo/worm/1",
    label: "Демо маршрута червяка",
  },
} as const;

export interface ShaftDemo {
  title: string;
  version: number;
  material: string;
  request: CalculateRequest;
  result: CalculationResult;
  decision: QuoteDecision;
}

export interface RouteTimeNorm {
  step_id: string;
  minutes_per_part: string;
  setup_minutes_batch: string;
}

export interface RouteDemo {
  title: string;
  version: number;
  batch_size: number;
  time_per_unit_work_min: string;
  norms: RouteTimeNorm[];
  time_plan: ShaftTimePlan;
}
