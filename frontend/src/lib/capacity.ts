import type { BatchCalendarLoad } from "@/lib/resource-calendar";

export const DEFAULT_CAPACITY_HORIZON_DAYS = 30;

export interface GroupCapacityLoad {
  work_center_group: string;
  center_codes: string[];
  source_horizon_days: number | null;
  source_updated_at: string | null;
  fund_status: "available" | "missing" | "different_horizon";
  fund_minutes: string | null;
  scheduled_minutes: string | null;
  known_batch_minutes: string | null;
  added_minutes: string | null;
  before_percent: string | null;
  after_percent: string | null;
  missing_times: string[];
}

export interface BatchCapacityLoad {
  horizon_days: number;
  groups: GroupCapacityLoad[];
  unassigned: string[];
  bottleneck_group: string | null;
  calendar?: BatchCalendarLoad | null;
}
