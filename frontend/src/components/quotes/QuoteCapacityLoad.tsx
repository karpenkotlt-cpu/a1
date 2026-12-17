import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { BatchCapacityLoad } from "@/lib/capacity";
import { formatDate, reportNumber } from "@/lib/quote-format";
import { calendarDates, type BatchCalendarLoad } from "@/lib/resource-calendar";

function minutes(value: string | null) {
  return value == null ? "—" : reportNumber(Number(value));
}

const percentFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

function LoadPercent({ value, projected = false }: { value: string | null; projected?: boolean }) {
  if (value == null) return <span className="text-zinc-500">—</span>;
  const percent = Number(value);
  const color = percent > 100 ? "bg-red-600" : projected ? "bg-sky-700" : "bg-zinc-400";
  return (
    <div className="min-w-14 space-y-1 text-right tabular-nums">
      <span className={percent > 100 ? "font-semibold text-red-800" : undefined}>{percentFormat.format(percent)}%</span>
      <div aria-hidden="true" className="h-1.5 overflow-hidden rounded-full bg-zinc-100 print:[print-color-adjust:exact]">
        <div className={`h-full ${color}`} style={{ width: `${Math.min(percent, 100)}%` }} />
      </div>
    </div>
  );
}

function QuoteCalendarLoad({ calendar }: { calendar: BatchCalendarLoad }) {
  return (
    <section aria-label="Загрузка по календарю станков" className="space-y-2">
      <h3 className="font-semibold">Загрузка по календарю станков</h3>
      <p className="text-xs text-zinc-600">{calendarDates(calendar.period)} · Самара</p>
      <Table className="print:text-xs">
        <TableHeader className="print:table-header-group">
          <TableRow>
            <TableHead>Станок</TableHead>
            <TableHead className="text-right">Смены, мин</TableHead>
            <TableHead className="text-right">Занято, мин</TableHead>
            <TableHead className="text-right">Партия, мин</TableHead>
            <TableHead className="text-right">До</TableHead>
            <TableHead className="text-right">После</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {calendar.centers.map((row) => (
            <TableRow key={row.center_code} className="print:break-inside-avoid">
              <TableCell className="whitespace-normal align-top">
                <p className="font-medium">{row.center_code}</p>
                <p className="text-xs text-zinc-600">{row.work_center_group}</p>
                {row.fund_minutes == null && <p className="text-xs text-amber-800">Нет смен на эти даты</p>}
              </TableCell>
              <TableCell className="text-right align-top tabular-nums">{minutes(row.fund_minutes)}</TableCell>
              <TableCell className="text-right align-top tabular-nums">{minutes(row.occupied_minutes)}</TableCell>
              <TableCell className="whitespace-normal text-right align-top tabular-nums">
                {row.added_minutes == null && row.known_batch_minutes != null
                  ? `Известно ${minutes(row.known_batch_minutes)}` : minutes(row.added_minutes)}
                {row.missing_times.length > 0 && <p className="text-xs text-amber-800" title={row.missing_times.join(" · ")}>Требуются нормы</p>}
              </TableCell>
              <TableCell className="text-right align-top"><LoadPercent value={row.before_percent} /></TableCell>
              <TableCell className="text-right align-top"><LoadPercent value={row.after_percent} projected /></TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  );
}

export function QuoteCapacityLoad({ load }: { load: BatchCapacityLoad }) {
  return (
    <div className="space-y-3 text-sm print:[&_[data-slot=table-container]]:overflow-visible">
      <p className="font-medium">Горизонт сравнения {load.horizon_days} дней</p>
      {load.groups.length > 0 && (
        <>
          <p className="text-xs text-zinc-600">Добавка партии складывается из Тшт на тираж и Тпз по установам.</p>
          <Table aria-label="Загрузка оборудования до и после партии" className="print:text-xs">
            <TableHeader className="print:table-header-group">
              <TableRow>
                <TableHead>Группа и станки</TableHead>
                <TableHead>Горизонт НСИ</TableHead>
                <TableHead className="text-right">Фонд, мин</TableHead>
                <TableHead className="text-right">Занято, мин</TableHead>
                <TableHead className="text-right">Партия, мин</TableHead>
                <TableHead className="text-right">До</TableHead>
                <TableHead className="text-right">После</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {load.groups.map((row) => (
                <TableRow key={row.work_center_group} className="print:break-inside-avoid">
                  <TableCell className="whitespace-normal align-top">
                    <p className="break-all font-medium">{row.work_center_group}</p>
                    <p className="break-all text-xs text-zinc-600">{row.center_codes.join(", ")}</p>
                    {row.work_center_group === load.bottleneck_group && <p className="mt-1 text-xs font-semibold text-amber-800">Узкое место</p>}
                  </TableCell>
                  <TableCell className="whitespace-normal align-top">
                    {row.source_horizon_days == null ? "—" : `${row.source_horizon_days} дн.`}
                    {row.fund_status === "missing" && <p className="text-xs text-amber-800">Нет фонда APS</p>}
                    {row.fund_status === "different_horizon" && <p className="text-xs text-amber-800">Другой горизонт</p>}
                    {row.source_updated_at && <p className="text-xs text-zinc-600">{formatDate(row.source_updated_at)}</p>}
                  </TableCell>
                  <TableCell className="text-right align-top tabular-nums">{minutes(row.fund_minutes)}</TableCell>
                  <TableCell className="text-right align-top tabular-nums">{minutes(row.scheduled_minutes)}</TableCell>
                  <TableCell className="whitespace-normal text-right align-top tabular-nums">
                    {row.added_minutes == null && row.known_batch_minutes != null
                      ? `Известно ${minutes(row.known_batch_minutes)}` : minutes(row.added_minutes)}
                    {row.missing_times.length > 0 && <p className="text-xs text-amber-800" title={row.missing_times.join(" · ")}>Требуются нормы</p>}
                  </TableCell>
                  <TableCell className="text-right align-top"><LoadPercent value={row.before_percent} /></TableCell>
                  <TableCell className="text-right align-top"><LoadPercent value={row.after_percent} projected /></TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
      {load.unassigned.length > 0 && (
        <div className="rounded border border-amber-200 p-2.5 text-xs text-amber-900">
          <p className="font-medium">Требуется назначить ресурс или уточнить группу</p>
          <p className="mt-0.5">{load.unassigned.join(" · ")}</p>
        </div>
      )}
      {load.bottleneck_group == null && <p className="text-xs text-zinc-600">Для определения узкого места нужны данные по всем группам маршрута на выбранном горизонте.</p>}
      {load.calendar && <QuoteCalendarLoad calendar={load.calendar} />}
    </div>
  );
}
