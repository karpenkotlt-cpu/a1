import type { ToolItem, ToolResourceUnit } from "@/lib/types";

export const TOOL_REGISTRY_CODE = "TOOL_REGISTRY";

export const TOOL_RESOURCE_LABELS: Record<ToolResourceUnit, string> = {
  parts: "дет.", minutes: "мин", holes: "отв.", inspections: "пров.", insert_changes: "смен",
};

export interface ToolRegistryBudget {
  price: string;
  resource: string;
  stock_qty: number;
  regrind_count: number;
  regrind_price_fraction: string;
}

export interface ToolRegistryItem extends ToolRegistryBudget, Pick<ToolItem, "name" | "resource_unit"> {
  id: number;
  item_id: string;
  category: string;
  application: string;
  designation: string;
  material: string;
  dimensions: string;
  stock_unit: string;
  price_range: string;
  resource_range: string;
  regrind_notes: string;
  compatibility: string;
  blocked_reason: string | null;
  linked_insert_id: number | null;
  drill_diameter_mm: number | null;
  max_drill_depth_mm: number | null;
}
