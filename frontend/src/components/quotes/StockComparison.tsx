import { Button } from "@/components/ui/button";
import type { StockComparisonSnapshot, StockVariant } from "@/lib/constructor-types";
import { KIM_BADGE } from "@/lib/go-no-go";
import { formatDate, formatMoney, reportNumber } from "@/lib/quote-format";
import { reportStockAnchor } from "@/lib/quote-report";

const statusText: Record<StockVariant["applicability"], string> = {
  compatible: "Подходит по паспортам оборудования",
  needs_data: "Требуются данные оборудования",
  incompatible: "Нет совместимого оборудования",
};

const recommendationText = {
  material_only: "По цене закупки",
  production: "По себестоимости партии",
  calendar: "По себестоимости среди вариантов со станочным планом",
};

export function StockComparison({ comparison, onSelect, reportLinks }: {
  comparison: StockComparisonSnapshot;
  onSelect?: (variant: StockVariant) => void;
  reportLinks?: boolean;
}) {
  return (
    <div className="space-y-2 text-sm">
      {comparison.variants.every((row) => row.assortment_id == null) && (
        <p className="text-xs text-zinc-600">В НСИ нет круга, подходящего по диаметру.</p>
      )}
      <ul className="grid gap-2 print:grid-cols-2">
        {comparison.variants.map((row) => {
          const stock = row.stock;
          const selected = stock.variant_id === comparison.selected_variant_id;
          const recommended = stock.variant_id === comparison.recommended_variant_id;
          return (
            <li id={reportLinks ? reportStockAnchor(stock.variant_id) : undefined} key={stock.variant_id} className={`scroll-mt-24 space-y-1.5 rounded-md border p-2.5 target:ring-2 target:ring-sky-600 print:break-inside-avoid ${selected ? "border-sky-700 bg-sky-50/60 print:bg-white" : "bg-white"}`}>
              <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                <p className="font-semibold">Круг Ø{reportNumber(stock.purchase.diameter_mm)} × {reportNumber(stock.purchase.length_mm)} мм</p>
                {selected && <span className="text-xs font-medium text-sky-900">Выбран</span>}
                {recommended && (
                  <span className="text-xs font-medium text-emerald-800">
                    {recommendationText[comparison.recommendation_basis ?? "material_only"]}
                  </span>
                )}
              </div>
              <p className="text-xs text-zinc-600">
                {row.assortment_id == null ? "Расчётный ряд" : `НСИ · ${row.standard ?? "стандарт не указан"}`}
                {` · после реза ${reportNumber(stock.after_sawing.length_mm)} мм`}
              </p>
              <dl className="grid grid-cols-3 gap-2 text-xs tabular-nums">
                <div><dt className="text-zinc-600">Закупка до зачёта отходов</dt><dd className="font-medium">{formatMoney(row.purchase_cost_batch)}</dd></div>
                <div><dt className="text-zinc-600">кг/шт</dt><dd>{reportNumber(stock.purchase.mass_kg)}</dd></div>
                <div><dt className="text-zinc-600">КИМ</dt><dd className={row.kim < KIM_BADGE ? "font-semibold text-amber-800" : undefined}>{reportNumber(row.kim * 100)}%</dd></div>
              </dl>
              {row.production_cost_batch != null && (
                <p className="text-xs tabular-nums">
                  Себестоимость партии {formatMoney(row.production_cost_batch)}
                  {row.stock_purchase && (row.stock_purchase.mode === "bar" ? " · раскрой прутка" : " · мерные заготовки")}
                  {row.estimated_working_days != null && ` · цикл по нормам ${reportNumber(row.estimated_working_days)} раб. дн.`}
                  {row.machining_ends_at && ` · станочный план до ${formatDate(row.machining_ends_at)}`}
                </p>
              )}
              <p className="text-xs text-zinc-600">{statusText[row.applicability]}</p>
              {row.notes.length > 0 && <p className="text-xs text-zinc-600">{row.notes.join(" ")}</p>}
              {onSelect && !selected && (row.applicability !== "incompatible" || row.assortment_id == null) && (
                <Button type="button" size="xs" variant="outline" onClick={() => onSelect(row)}>
                  {row.assortment_id == null ? "Выбрать расчётный круг" : `Выбрать Ø${reportNumber(stock.purchase.diameter_mm)}`}
                </Button>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
