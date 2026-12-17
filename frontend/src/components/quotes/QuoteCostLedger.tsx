import {
  Table,
  TableBody,
  TableCell,
  TableFooter,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatMoney, reportNumber } from "@/lib/quote-format";
import type { SeparateCostReport } from "@/lib/separate-cost";
import { timeSourceLabel } from "@/lib/time-norms";
import { TOOL_RESOURCE_LABELS } from "@/lib/tool-registry";

const numeric = (value: string | null) => value == null ? "—" : reportNumber(Number(value));

export function SeparateCostLevels({ report }: { report: SeparateCostReport }) {
  const rows = [
    ["Технологическая себестоимость", report.technology],
    ["Цеховая себестоимость", report.shop],
    ["Производственная себестоимость", report.production],
    ["Полная себестоимость", report.full],
    ["Цена отсечения", report.floor],
    ["Цена КП", report.price],
  ] as const;
  return (
    <Table aria-label="Ступени себестоимости">
      <TableHeader>
        <TableRow>
          <TableHead>Показатель</TableHead>
          <TableHead className="text-right">₽/партия</TableHead>
          <TableHead className="text-right">₽/шт</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map(([title, amount]) => (
          <TableRow key={title}>
            <TableCell className="whitespace-normal">{title}</TableCell>
            <TableCell className="text-right tabular-nums">{formatMoney(amount.batch)}</TableCell>
            <TableCell className="text-right tabular-nums">{formatMoney(amount.unit)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function SeparateCostTimes({ report, batchSize }: { report: SeparateCostReport; batchSize: number }) {
  return (
    <Table aria-label="Нормы времени переходов и установов">
      <TableHeader>
        <TableRow>
          <TableHead>Переход или наладка</TableHead>
          <TableHead>Ресурс</TableHead>
          <TableHead className="text-right">Тшт, мин/шт</TableHead>
          <TableHead className="text-right">Тпз, мин/партия</TableHead>
          <TableHead className="text-right">Станок, мин/партия</TableHead>
          <TableHead className="text-right">Оператор, мин/партия</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {report.time.map((row) => {
          const minutes = row.is_setup ? row.minutes_per_batch : row.minutes_per_part;
          const batchMinutes = minutes == null ? null : Number(minutes) * (row.is_setup ? 1 : batchSize);
          const operatorMinutes = batchMinutes == null || row.operator_fraction == null
            ? null : batchMinutes * Number(row.operator_fraction);
          return (
          <TableRow key={`${row.step_id}-${row.is_setup}`}>
            <TableCell className="whitespace-normal">
              {row.title}
              {row.time_source && <span className="block text-xs text-zinc-600">{timeSourceLabel(row.time_source)}</span>}
            </TableCell>
            <TableCell>{row.center_code ?? "—"}</TableCell>
            <TableCell className="text-right">{numeric(row.minutes_per_part)}</TableCell>
            <TableCell className="text-right">{numeric(row.minutes_per_batch)}</TableCell>
            <TableCell className="text-right">{reportNumber(row.setup_number == null ? 0 : batchMinutes)}</TableCell>
            <TableCell className="text-right">{reportNumber(operatorMinutes)}</TableCell>
          </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

function QuoteToolingTable({ report, stepTitles }: {
  report: SeparateCostReport;
  stepTitles: Map<string, string>;
}) {
  const total = report.tooling_total;
  if (!total) return null;
  return (
    <section aria-label="Инструмент и оснастка" className="space-y-2">
      <h3 className="font-semibold">Инструмент и оснастка</h3>
      <Table className="print:text-xs">
        <TableHeader className="bg-zinc-50 print:table-header-group">
          <TableRow>
            <TableHead>Переход и позиция</TableHead>
            <TableHead className="text-right">Кол-во</TableHead>
            <TableHead className="text-right">Цена, ₽</TableHead>
            <TableHead className="text-right">Ресурс</TableHead>
            <TableHead className="text-right">₽/партия</TableHead>
            <TableHead className="text-right">₽/шт</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {report.lines.filter((line) => line.code === "tools").map((line) => {
            const charge = line.tool_item;
            const item = charge?.item;
            const factors = charge?.factors;
            const title = charge ? line.title : Number(line.rate) === 0 && line.rate != null
              ? "Нулевой расход"
              : "Минутная ставка корзины";
            return (
              <TableRow key={`${line.step_id}-${charge?.item_id ?? "rate"}`} className="print:break-inside-avoid">
                <TableCell className="whitespace-normal">
                  <span className="font-medium">{title}{item?.designation && ` · ${item.designation}`}</span>
                  <span className="block text-xs text-zinc-600">
                    {stepTitles.get(`${line.step_id}:false`)} · {line.source}
                  </span>
                  {!charge && line.basis != null && line.rate != null && Number(line.rate) !== 0 && (
                    <span className="block text-xs">{numeric(line.basis)} {line.basis_unit} × {numeric(line.rate)} {line.rate_unit}</span>
                  )}
                  {item && factors && (
                    <span className="block text-xs text-zinc-600">
                      Износ ×{numeric(factors.material_wear)} · запас ×{numeric(factors.replacement)}
                      {factors.regrind_resource > 1 && ` · цена с переточками ×${numeric(factors.regrind_cost)} · ресурс ×${factors.regrind_resource}`}
                    </span>
                  )}
                  {line.missing_reason && <span className="block text-xs text-amber-800">{line.missing_reason}</span>}
                </TableCell>
                <TableCell className="text-right">{charge?.quantity ?? "—"}</TableCell>
                <TableCell className="text-right">{formatMoney(item?.price ?? null)}</TableCell>
                <TableCell className="text-right">
                  {item ? `${Number(item.resource).toLocaleString("ru-RU", { maximumFractionDigits: 4 })} ${TOOL_RESOURCE_LABELS[item.resource_unit]}` : "—"}
                </TableCell>
                <TableCell className="text-right tabular-nums">{formatMoney(line.amount.batch)}</TableCell>
                <TableCell className="text-right tabular-nums">{formatMoney(line.amount.unit)}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
        <TableFooter>
          <TableRow>
            <TableCell colSpan={4}>Итого по инструментальным корзинам</TableCell>
            <TableCell className="text-right tabular-nums">{formatMoney(total.batch)}</TableCell>
            <TableCell className="text-right tabular-nums">{formatMoney(total.unit)}</TableCell>
          </TableRow>
        </TableFooter>
      </Table>
    </section>
  );
}

export function QuoteCostLedger({ report }: { report: SeparateCostReport }) {
  const descriptions = new Map(
    report.time.map((row) => [`${row.step_id}:${row.is_setup}`, row.title]),
  );
  const description = (step: string | null, isSetup: boolean) =>
    step == null ? null : descriptions.get(`${step}:${isSetup}`) ?? step;

  return (
    <div className="space-y-4 text-sm print:text-xs print:[&_[data-slot=table-container]]:overflow-visible">
      <p className="text-zinc-700">
        {report.policy ? `Политика №${report.policy.version} · ${report.policy.name}` : "Политика ожидает настройки"}
        {report.norms && ` · Нормы времени №${report.norms.version}`}
      </p>
      <Table aria-label="Ведомость раздельного расчёта" className="print:text-xs">
        <TableHeader className="bg-zinc-50 print:table-header-group">
          <TableRow>
            <TableHead>Статья</TableHead>
            <TableHead>Основание и ставка</TableHead>
            <TableHead className="text-right">₽/партия</TableHead>
            <TableHead className="text-right">₽/шт</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {report.lines.map((line, index) => (
            <TableRow key={`${line.code}-${index}`} className="print:break-inside-avoid">
              <TableCell className="whitespace-normal">
                <span className="font-medium">{line.title}</span>
                <span className="block text-xs text-zinc-600">
                  {description(line.step_id, line.is_setup) ?? line.source}
                </span>
              </TableCell>
              <TableCell className="whitespace-normal">
                {line.basis != null && `${numeric(line.basis)} ${line.basis_unit ?? ""}`}
                {line.basis != null && line.rate != null && " × "}
                {line.rate != null && `${numeric(line.rate)} ${line.rate_unit ?? ""}`}
                {line.step_id && <span className="block text-xs text-zinc-600">{line.source}</span>}
                {line.missing_reason && <span className="block text-xs text-amber-800">{line.missing_reason}</span>}
              </TableCell>
              <TableCell className="text-right tabular-nums">{formatMoney(line.amount.batch)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatMoney(line.amount.unit)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <QuoteToolingTable report={report} stepTitles={descriptions} />
      <h3 className="font-semibold">Электроэнергия</h3>
      <Table aria-label="Расход электроэнергии" className="print:text-xs">
        <TableHeader className="bg-zinc-50 print:table-header-group">
          <TableRow>
            <TableHead>Переход или наладка</TableHead>
            <TableHead className="text-right">кВт</TableHead>
            <TableHead className="text-right">ч/партия</TableHead>
            <TableHead className="text-right">Нагрузка</TableHead>
            <TableHead className="text-right">кВт·ч</TableHead>
            <TableHead className="text-right">₽/кВт·ч</TableHead>
            <TableHead className="text-right">₽/партия</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {report.energy.map((line, index) => (
            <TableRow key={`${line.step_id}-${index}`}>
              <TableCell className="whitespace-normal">{description(line.step_id, line.is_setup)}</TableCell>
              <TableCell className="text-right">{numeric(line.power_kw)}</TableCell>
              <TableCell className="text-right">{numeric(line.hours)}</TableCell>
              <TableCell className="text-right">{numeric(line.load_factor)}</TableCell>
              <TableCell className="text-right">{numeric(line.kwh)}</TableCell>
              <TableCell className="text-right">{formatMoney(line.tariff_per_kwh)}</TableCell>
              <TableCell className="text-right">{formatMoney(line.amount.batch)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
