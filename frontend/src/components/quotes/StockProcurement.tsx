import type { ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { formatMoney, reportNumber } from "@/lib/quote-format";
import {
  purchaseTitle,
  sameStockPurchase,
  type OffcutUse,
  type StockProcurementReport,
  type StockPurchaseSelection,
} from "@/lib/stock-procurement";

const offcutTitle: Record<OffcutUse, string> = {
  reuse: "деловой остаток",
  scrap: "отходы",
  supplier: "у поставщика",
  unvalued: "без зачёта",
};

const amount = (value: string | null) => value == null ? "Цена не задана" : `${formatMoney(value)} ₽`;
const metric = (value: string) => reportNumber(Number(value));

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-zinc-600">{label}</dt>
      <dd className="font-medium tabular-nums">{children}</dd>
    </div>
  );
}

export function StockProcurement({ report, onSelect }: {
  report: StockProcurementReport;
  onSelect?: (selection: StockPurchaseSelection | null) => void;
}) {
  return (
    <div className="space-y-2 text-sm print:text-xs">
      <dl className="grid grid-cols-2 gap-2 text-xs">
        <Fact label="Деталь по 3D-модели">{metric(report.part_length_mm)} мм</Fact>
        <Fact label="Припуск на оба торца">{metric(report.facing_allowance_mm)} мм</Fact>
        <Fact label="Отрезок под обработку">{metric(report.blank_length_mm)} мм</Fact>
        <Fact label="Ширина пропила">{metric(report.saw_kerf_mm)} мм</Fact>
        {report.clamp_allowance_mm && Number(report.clamp_allowance_mm) > 0 && (
          <Fact label="Зажим на хлыст">{metric(report.clamp_allowance_mm)} мм</Fact>
        )}
      </dl>
      {report.reusable_from_mm != null && (
        <p className="text-xs text-zinc-600">Зачёт остатка от {metric(report.reusable_from_mm)} мм</p>
      )}
      {report.variants.length === 0 && <p>В НСИ нет предложений для этой длины заготовки.</p>}
      <ul className="grid gap-2 print:grid-cols-2">
        {report.variants.map((variant) => {
          const selection = variant.selection;
          const selected = sameStockPurchase(report.selected, selection);
          const isPiece = selection.mode === "cut_piece";
          return (
            <li key={`${selection.mode}:${selection.length_mm}`}
              className={`space-y-2 rounded-md border p-2.5 print:break-inside-avoid ${selected ? "border-sky-700 bg-sky-50/60 print:bg-white" : "bg-white"}`}>
              <div className="flex flex-wrap justify-between gap-1">
                <p className="font-semibold">{purchaseTitle[selection.mode]} · {metric(selection.length_mm)} мм</p>
                {selected && <span className="text-xs font-semibold text-sky-900">В смете</span>}
              </div>
              <p className="text-xs">
                {isPiece ? "Отрезки" : "Хлысты"} {variant.quantity}
                {!isPiece && ` · до ${variant.max_pieces_per_bar} шт. из хлыста · резов ${variant.cuts}`}
                {` · масса закупки ${metric(variant.purchased_kg)} кг`}
              </p>
              {variant.patterns.length > 0 && (
                <div className="space-y-1 text-xs text-zinc-600">
                  <ul className="space-y-1">
                    {variant.patterns.map((pattern) => (
                      <li key={pattern.pieces_per_bar}>
                        {pattern.bar_count} × {pattern.pieces_per_bar} шт.
                        {` · остаток ${metric(pattern.offcut_per_bar_mm)} мм на хлыст`}
                        {pattern.free_offcut_per_bar_mm != null && ` · без зажима ${metric(pattern.free_offcut_per_bar_mm)} мм`}
                        {pattern.offcut_use && ` · ${offcutTitle[pattern.offcut_use]}`}
                      </li>
                    ))}
                  </ul>
                  <p>
                    Пропил {metric(variant.kerf_kg)} кг · остатки {metric(variant.offcut_kg)} кг
                    {variant.clamp_kg && Number(variant.clamp_kg) > 0 && ` · в том числе зажим ${metric(variant.clamp_kg)} кг`}
                  </p>
                </div>
              )}
              <dl className="grid grid-cols-2 gap-2 text-xs">
                <Fact label={isPiece ? "За отрезок" : "За хлыст"}>{amount(variant.price)}</Fact>
                <Fact label="Закупка">{amount(variant.purchase_cost)}</Fact>
                {selection.mode === "bar_with_cutting" && (
                  <>
                    <Fact label="За рез">{amount(variant.cutting_price)}</Fact>
                    <Fact label="Услуга резки">{amount(variant.cutting_cost)}</Fact>
                  </>
                )}
                {Number(variant.reusable_kg) > 0 && (
                  <Fact label="Зачёт остатка">
                    −{amount(variant.reusable_credit)}
                    <span className="block font-normal text-zinc-600">{metric(variant.reusable_kg)} кг × {formatMoney(variant.reusable_rate)} ₽/кг</span>
                  </Fact>
                )}
                <Fact label="Закупка с зачётом">{variant.total_cost == null ? "—" : amount(variant.total_cost)}</Fact>
              </dl>
              {(variant.supplier_url || variant.cutting_service_url || onSelect) && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  {variant.supplier_url && <a href={variant.supplier_url} target="_blank" rel="noreferrer" className="text-sky-800 underline">Предложение на прокат</a>}
                  {variant.cutting_service_url && <a href={variant.cutting_service_url} target="_blank" rel="noreferrer" className="text-sky-800 underline">Предложение на резку</a>}
                  {onSelect && <Button type="button" size="xs" variant="outline" onClick={() => onSelect(selected ? null : selection)}>
                    {selected ? "Вернуть расчёт по кг" : "Применить к смете"}
                  </Button>}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
