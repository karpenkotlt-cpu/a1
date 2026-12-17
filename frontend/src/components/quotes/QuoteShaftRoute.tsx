import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { SteppedShaftReport } from "@/lib/constructor-types";
import { reportNumber } from "@/lib/quote-format";
import { reportStepAnchor } from "@/lib/quote-report";

const volume = (mm3: number | null) =>
  mm3 == null ? "—" : reportNumber(mm3 / 1000);

export function QuoteShaftRoute({ shaft }: { shaft: SteppedShaftReport }) {
  const { stock } = shaft;
  const stages = stock.saw_kerf_mm > 0 ? [
    ["Закупочная заготовка", stock.purchase],
    ["После отрезки", stock.after_sawing],
  ] as const : [["Заготовка для точения", stock.after_sawing]] as const;

  return (
    <div className="space-y-3 text-sm print:text-xs">
      <dl className="grid gap-2 sm:grid-cols-2 print:grid-cols-2">
        {stages.map(([label, state]) => (
          <div key={label} className="rounded border px-3 py-2">
            <dt className="text-zinc-600">{label}</dt>
            <dd className="font-medium tabular-nums">
              Ø{reportNumber(state.diameter_mm)} × {reportNumber(state.length_mm)} мм · {reportNumber(state.mass_kg)} кг
            </dd>
          </div>
        ))}
      </dl>
      <p className="text-zinc-700">
        {stock.saw_kerf_mm > 0 && `Ширина реза ${reportNumber(stock.saw_kerf_mm)} мм · `}
        Суммарный припуск на торцы {reportNumber(stock.facing_allowance_mm)} мм
      </p>
      {shaft.diagnostics.length > 0 && (
        <ul className="list-disc space-y-1 rounded border border-amber-200 bg-amber-50 py-2 pl-7 pr-3 text-amber-900 print:bg-white">
          {shaft.diagnostics.map((note) => <li key={note}>{note}</li>)}
        </ul>
      )}
      {shaft.steps.some((step) => step.time_status === "grouped") && (
        <p className="text-zinc-600">Время в смете приведено по нормативным группам.</p>
      )}
      <div className="rounded border">
        <Table aria-label="Предварительные переходы вала" className="print:text-xs">
          <TableHeader className="bg-zinc-50 print:table-header-group">
            <TableRow>
              <TableHead scope="col">Переход</TableHead>
              <TableHead scope="col">Установ</TableHead>
              <TableHead scope="col">Ресурс</TableHead>
              <TableHead scope="col">Источник времени</TableHead>
              <TableHead scope="col" className="text-right">Съём, см³</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {shaft.steps.map((step) => (
              <TableRow id={reportStepAnchor(step.step_id)} key={step.step_id} className="scroll-mt-24 target:bg-sky-50 print:break-inside-avoid">
                <TableCell className="min-w-36 whitespace-normal font-medium">
                  {step.title}
                </TableCell>
                <TableCell>{step.setup_number || "Подготовка"}</TableCell>
                <TableCell className="min-w-36 whitespace-normal">
                  {step.assigned_resource ? (
                    <>
                      {step.assigned_resource.center_name}
                      <span className="block text-xs text-zinc-600">
                        {step.assigned_resource.workholding} · {step.resource_source === "manual" ? "выбран вручную" : "автоподбор"}
                      </span>
                    </>
                  ) : step.resources.reason ?? "Ресурс не назначен"}
                </TableCell>
                <TableCell className="whitespace-normal">
                  {step.time_status === "missing" ? "Нет нормы времени" : (
                    step.time_status === "grouped" ? `Группа ${step.norm_code}` : `Норма ${step.norm_code}`
                  )}
                </TableCell>
                <TableCell className="text-right tabular-nums">{volume(step.removed_mm3)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <p className="text-zinc-700 tabular-nums">
        Общий съём {volume(shaft.total_removed_mm3)} см³ · распределено {volume(shaft.allocated_removed_mm3)} см³ · остаток {volume(shaft.remaining_removed_mm3)} см³
      </p>
    </div>
  );
}
