import type { RouteLedger } from "@/lib/constructor-types";
import { reportNumber } from "@/lib/quote-format";
import { timeSourceLabel } from "@/lib/time-norms";

const STATUS = {
  confirmed: "Подтверждено",
  grouped: "По группе переходов",
  estimated: "Оценка",
  missing: "Требует проверки",
};

export function RouteLedgerTable({ ledger, canSelect, onSelect }: {
  ledger: RouteLedger;
  canSelect?: (stepId: string) => boolean;
  onSelect?: (stepId: string) => void;
}) {
  return (
    <details className="space-y-2 rounded-md border p-2 text-xs">
      <summary className="cursor-pointer font-semibold">Ведомость переходов</summary>
      {ledger.unallocated_mm3 != null && (
        <p>Нераспределённый съём {reportNumber(ledger.unallocated_mm3 / 1000)} см³</p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-left tabular-nums" aria-label="Ведомость переходов">
          <thead>
            <tr className="border-b">
              <th className="p-2" scope="col">Переход</th>
              <th className="p-2" scope="col">Съём, см³</th>
              <th className="p-2" scope="col">Площадь, дм²</th>
              <th className="p-2" scope="col">Ресурс и время</th>
            </tr>
          </thead>
          <tbody>
            {ledger.rows.map((row) => (
              <tr className="border-b align-top last:border-0" key={row.step_id}>
                <td className="p-2">
                  {onSelect && canSelect?.(row.step_id) ? (
                    <button className="text-left underline" type="button" onClick={() => onSelect(row.step_id)}>{row.title}</button>
                  ) : row.title}
                  {row.setup_number != null && <span className="block text-muted-foreground">{row.setup_number ? `Установ ${row.setup_number}` : "Подготовка"}</span>}
                </td>
                <td className="p-2">{reportNumber(row.removed_mm3 == null ? null : row.removed_mm3 / 1000)}</td>
                <td className="p-2">{reportNumber(row.finish_area_mm2 == null ? null : row.finish_area_mm2 / 10000)}</td>
                <td className="p-2">
                  {row.resource && <span className="block">{row.resource.center_name} · {row.resource.workholding}</span>}
                  {row.resource?.selected_tool && <span className="block">{row.resource.selected_tool}</span>}
                  <span>{STATUS[row.time_status]}{row.minutes_per_part != null && ` · ${reportNumber(Number(row.minutes_per_part))} мин/шт`}</span>
                  {row.setup_minutes_per_batch != null && <span className="block">Наладка {reportNumber(Number(row.setup_minutes_per_batch))} мин/партия</span>}
                  {row.operator_minutes_per_batch != null && <span className="block">Оператор {reportNumber(Number(row.operator_minutes_per_batch))} мин/партия</span>}
                  {row.time_source
                    ? <span className="block text-muted-foreground">{timeSourceLabel(row.time_source)}</span>
                    : row.norm_source && <span className="block text-muted-foreground">{row.norm_source}</span>}
                  {row.setup_time_source && <span className="block text-muted-foreground">Наладка · {timeSourceLabel(row.setup_time_source)}</span>}
                  {row.review_reason && <span className="block text-amber-800">{row.review_reason}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
