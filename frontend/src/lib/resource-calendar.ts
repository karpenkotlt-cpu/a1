export interface CalendarPeriod {
  starts_at: string;
  ends_at: string;
}

export interface CalendarMinutes {
  fund_minutes: string | null;
  occupied_minutes: string | null;
}

export type CalendarKind = "shift" | "occupied";

export interface CalendarEntry extends CalendarPeriod {
  id: number;
  work_center_id: number;
  kind: CalendarKind;
  label: string | null;
  booked_quote_id?: number | null;
}

export interface CenterCalendar {
  period: CalendarPeriod;
  minutes: CalendarMinutes;
  entries: CalendarEntry[];
}

export interface CenterCalendarLoad extends CalendarMinutes {
  center_code: string;
  work_center_group: string;
  known_batch_minutes: string | null;
  added_minutes: string | null;
  before_percent: string | null;
  after_percent: string | null;
  missing_times: string[];
}

export interface BatchCalendarLoad {
  period: CalendarPeriod;
  centers: CenterCalendarLoad[];
}

interface CalendarStepPlan extends CalendarPeriod {
  step_id: string;
  title: string;
  minutes: string;
}

interface CalendarSeriesPlan extends CalendarPeriod {
  first_part: number;
  last_part: number;
  preparation_minutes: string;
  batch_minutes: string;
  steps: CalendarStepPlan[];
}

interface CalendarSetupPlan extends CalendarPeriod {
  setup_number: number;
  center_code: string;
  preparation_minutes: string;
  batch_minutes: string;
  planned_parts: number;
  series: CalendarSeriesPlan[];
}

export interface QuoteCalendarPlan {
  period: CalendarPeriod;
  planning_time: string;
  horizon_days: number;
  batch_size: number;
  setups: CalendarSetupPlan[];
  issue: {
    setup_number: number;
    center_code: string | null;
    message: string;
    required_minutes: string | null;
    remaining_parts: number | null;
  } | null;
  transfer_pause_minutes: string;
  manual_work_minutes: string | null;
  cooperation_lead_days: number;
  plan_version: string;
}

export interface QuoteCalendarBooking {
  version: string;
  created_at: string;
  plan: QuoteCalendarPlan;
}

export const SHOP_OFFSET = "+04:00";

const dateFormat = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Samara", dateStyle: "short",
});
const dateTimeFormat = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Samara", dateStyle: "short", timeStyle: "short",
});
const timeWithSeconds = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "Europe/Samara", dateStyle: "short", timeStyle: "medium",
});

export function calendarDates(period: CalendarPeriod) {
  return `${dateFormat.format(new Date(period.starts_at))} — ${dateFormat.format(new Date(Date.parse(period.ends_at) - 1))}`;
}

export function calendarTime(value: string, seconds = false) {
  return (seconds ? timeWithSeconds : dateTimeFormat).format(new Date(value));
}

export function calendarInputTime(value: string) {
  return new Date(Date.parse(value) + 4 * 60 * 60 * 1000).toISOString().slice(0, 23);
}
