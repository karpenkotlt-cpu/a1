import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { reportNumber } from "@/lib/quote-format";
import type { RouteTimeNorm } from "@/lib/route-demo";
import type { ShaftTimePlan } from "@/lib/separate-cost";

export function QuoteTimePlan({ plan, norms }: {
  plan: ShaftTimePlan | null | undefined;
  norms?: RouteTimeNorm[];
}) {
  if (!plan) {
    return <p className="text-sm text-zinc-600">Гантт и оценка срока появятся после ввода норм времени и назначения ресурсов.</p>;
  }

  const end = Number(plan.time_per_unit_with_setup_min);
  const byStep = norms && new Map(norms.map((norm) => [norm.step_id, norm]));

  return (
    <div className="space-y-4 text-sm print:[&_[data-slot=table-container]]:overflow-visible">
      <div className="grid gap-3 sm:grid-cols-2 print:grid-cols-2 print:break-inside-avoid">
        <div className="rounded-md border p-3">
          <p className="text-xs text-zinc-600">Тшк на деталь с долей наладки</p>
          <p className="mt-1 text-lg font-semibold tabular-nums">{reportNumber(end)} мин/шт</p>
          <p className="mt-1 text-xs text-zinc-600">
            Тшк = Тшт + Тпз / тираж. {byStep ? "Тпз указано по переходам." : "Тпз учтено на первом переходе установа."}
          </p>
        </div>
        <div className="rounded-md border p-3">
          <p className="text-xs text-zinc-600">Оценка срока партии по APS</p>
          <p className="mt-1 text-lg font-semibold tabular-nums">{reportNumber(plan.working_days)} раб. дн.</p>
          <p className="mt-1 text-xs text-zinc-600">
            Работа {reportNumber(Number(plan.work_minutes_batch))} мин · наладка {reportNumber(Number(plan.setup_minutes_batch))} мин · смена {reportNumber(plan.workday_minutes)} мин
          </p>
          <p className="mt-1 text-xs text-zinc-600">
            Межоперационные паузы {reportNumber(plan.inter_operation_minutes / 60)} ч ({plan.work_center_transitions} смен ресурсов по {reportNumber(plan.pause_per_transition_minutes / 60)} ч) · кооперация {reportNumber(plan.cooperation_lead_days)} раб. дн.
          </p>
        </div>
      </div>
      <h3 className="font-semibold">Гантт переходов</h3>
      <Table aria-label="Гантт переходов по Тшк" className="print:text-xs">
        <TableHeader className="print:table-header-group">
          <TableRow>
            <TableHead>Переход и ресурс</TableHead>
            <TableHead className="min-w-32">Интервал, мин/шт</TableHead>
            {byStep && <TableHead className="text-right">Тшт, мин/шт</TableHead>}
            {byStep && <TableHead className="text-right">Тпз, мин/партия</TableHead>}
            <TableHead className="text-right">Тшк, мин/шт</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {plan.intervals.map((interval, index) => {
            const start = Number(interval.start_min);
            const duration = Number(interval.duration_min);
            const norm = byStep?.get(interval.step_id);
            return (
              <TableRow key={interval.step_id} className="print:break-inside-avoid">
                <TableCell className="whitespace-normal">
                  {index + 1}. {interval.title}
                  <span className="block text-xs text-zinc-600">{interval.center_code ?? (byStep ? "Ресурс не указан" : "Ручная операция")}</span>
                </TableCell>
                <TableCell>
                  <div className="relative h-2 rounded bg-zinc-100 print:[print-color-adjust:exact]" aria-hidden="true">
                    <div
                      className="absolute h-full rounded bg-sky-600 print:[print-color-adjust:exact]"
                      style={{ left: `${end > 0 ? start / end * 100 : 0}%`, width: `${end > 0 ? duration / end * 100 : 0}%` }}
                    />
                  </div>
                  <div className="mt-1 text-xs tabular-nums text-zinc-600">{reportNumber(start)}–{reportNumber(Number(interval.end_min))}</div>
                </TableCell>
                {byStep && <TableCell className="text-right tabular-nums">{norm ? reportNumber(Number(norm.minutes_per_part)) : "—"}</TableCell>}
                {byStep && <TableCell className="text-right tabular-nums">{norm ? reportNumber(Number(norm.setup_minutes_batch)) : "—"}</TableCell>}
                <TableCell className="text-right tabular-nums">{reportNumber(duration)}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
