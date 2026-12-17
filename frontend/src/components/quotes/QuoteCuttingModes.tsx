import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import type { SteppedShaftReport } from "@/lib/constructor-types";
import { CUTTING_MODE_FIELDS, type CuttingParameterRange } from "@/lib/cutting-mode";
import type { SeparateCostReport } from "@/lib/separate-cost";

const number = new Intl.NumberFormat("ru-RU", { maximumSignificantDigits: 16 });

function rangeLabel(range: CuttingParameterRange | null | undefined) {
  const min = range?.minimum;
  const max = range?.maximum;
  if (min != null && max != null) return `${number.format(min)}–${number.format(max)}`;
  if (min != null) return `от ${number.format(min)}`;
  if (max != null) return `до ${number.format(max)}`;
  return null;
}

export function QuoteCuttingModes({ shaft, report }: {
  shaft: SteppedShaftReport;
  report: SeparateCostReport;
}) {
  const norms = report.norms;
  const rows = shaft.steps.flatMap((step) => {
    const mode = norms?.steps[step.step_id]?.cutting_mode;
    return mode ? [{ step, mode }] : [];
  });
  if (!norms || !rows.length) {
    return <p className="text-sm text-zinc-600">Режимы для токарных переходов задаются в нормах маршрута в конструкторе.</p>;
  }

  return (
    <div className="rounded border print:[&_[data-slot=table-container]]:overflow-visible">
      <Table aria-label="Режимы резания" className="print:text-[10px]">
        <TableHeader className="bg-zinc-50 print:table-header-group">
          <TableRow>
            <TableHead scope="col" className="whitespace-normal">Переход и станок</TableHead>
            <TableHead scope="col">Инструмент</TableHead>
            <TableHead scope="col" className="whitespace-normal text-right">Рабочий Ø, мм</TableHead>
            {CUTTING_MODE_FIELDS.map(([field, label]) => (
              <TableHead key={field} scope="col" className="whitespace-normal text-right">{label}</TableHead>
            ))}
            <TableHead scope="col" className="whitespace-normal">Источник и проверка</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(({ step, mode }) => {
            const check = step.cutting_mode_check;
            return (
              <TableRow key={step.step_id} className="print:break-inside-avoid">
                <TableCell className="whitespace-normal font-medium">
                  {step.step_order}. {step.title}
                  {step.assigned_resource && (
                    <span className="block font-normal text-zinc-600">{step.assigned_resource.center_code}</span>
                  )}
                </TableCell>
                <TableCell className="whitespace-normal break-words">{mode.tool_name}</TableCell>
                <TableCell className="text-right tabular-nums">{mode.working_diameter_mm == null ? "—" : number.format(mode.working_diameter_mm)}</TableCell>
                {CUTTING_MODE_FIELDS.map(([field]) => {
                  const range = field === "spindle_rpm" ? { maximum: check?.max_rpm } : check?.tool_limits?.[field];
                  const limit = rangeLabel(range);
                  return (
                    <TableCell key={field} className="text-right tabular-nums">
                      {number.format(mode[field])}
                      {limit && <span className="block text-zinc-600">{limit}</span>}
                    </TableCell>
                  );
                })}
                <TableCell className="whitespace-normal break-words">
                  <span className="block">Норма маршрута №{norms.version}</span>
                  {mode.source && <span className="block">{mode.source}</span>}
                  {check?.calculated_speed_m_min != null && <span className="block">По диаметру и оборотам {number.format(check.calculated_speed_m_min)} м/мин</span>}
                  {check?.calculated_feed_mm_min != null && <span className="block">Подача {number.format(check.calculated_feed_mm_min)} мм/мин</span>}
                  {check?.issues.length ? (
                    <ul className="mt-1 space-y-1 text-amber-800">
                      {check.issues.map((issue) => <li key={issue}>{issue}</li>)}
                    </ul>
                  ) : (
                    <span className="mt-1 block text-zinc-600">
                      {check ? "Соответствует заданным пределам" : "Требуется проверка"}
                    </span>
                  )}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </div>
  );
}
