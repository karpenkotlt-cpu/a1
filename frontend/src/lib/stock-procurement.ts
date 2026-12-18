export type PurchaseMode = "bar" | "bar_with_cutting" | "cut_piece";
export type OffcutUse = "reuse" | "scrap" | "unvalued" | "supplier";

export interface StockLengthOffer {
  length_mm: string;
  price: string | null;
  supplier_url: string | null;
}

export interface StockProcurementTerms {
  saw_kerf_mm: string;
  clamp_allowance_mm?: string;
  reusable_from_mm: string | null;
  bars: StockLengthOffer[];
  cut_pieces: StockLengthOffer[];
  cutting_service: {
    price_per_cut: string | null;
    returns_offcuts: boolean;
    supplier_url: string | null;
  } | null;
}

export interface StockPurchaseSelection {
  mode: PurchaseMode;
  length_mm: string;
}

export interface StockProcurementVariant {
  selection: StockPurchaseSelection;
  quantity: number;
  max_pieces_per_bar: number | null;
  cuts: number;
  patterns: {
    bar_count: number;
    pieces_per_bar: number;
    offcut_per_bar_mm: string;
    offcut_use: OffcutUse | null;
    free_offcut_per_bar_mm?: string | null;
  }[];
  purchased_kg: string;
  kerf_kg: string;
  offcut_kg: string;
  reusable_kg: string;
  scrap_offcut_kg: string;
  clamp_kg?: string;
  price: string | null;
  purchase_cost: string | null;
  cutting_price: string | null;
  cutting_cost: string | null;
  reusable_rate: string;
  reusable_credit: string;
  total_cost: string | null;
  supplier_url: string | null;
  cutting_service_url: string | null;
}

export interface StockProcurementReport {
  assortment_id: number;
  part_length_mm: string;
  facing_allowance_mm: string;
  blank_length_mm: string;
  saw_kerf_mm: string;
  clamp_allowance_mm?: string;
  reusable_from_mm: string | null;
  selected: StockPurchaseSelection | null;
  variants: StockProcurementVariant[];
}

export const purchaseTitle: Record<PurchaseMode, string> = {
  bar: "Хлысты, резка в цехе",
  bar_with_cutting: "Хлысты и резка поставщика",
  cut_piece: "Готовые отрезки",
};

export function sameStockPurchase(
  left: StockPurchaseSelection | null,
  right: StockPurchaseSelection | null,
) {
  return left === right || (left != null && right != null &&
    left.mode === right.mode && Number(left.length_mm) === Number(right.length_mm));
}
