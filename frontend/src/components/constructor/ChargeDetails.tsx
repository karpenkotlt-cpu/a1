import type { CalculationCharge, CalculationTimeLine } from "@/lib/constructor-types";
import { timeSourceLabel } from "@/lib/time-norms";

const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 4 });
const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });

export function formatCharge(value: number | string | null) {
  return value == null ? "—" : rubles.format(Number(value));
}

export function ChargeDetails({
  charges,
  times,
}: {
  charges: readonly (CalculationCharge & { missing_reason?: string | null })[];
  times?: readonly CalculationTimeLine[] | null;
}) {
  return (
    <div className="space-y-2 rounded-md bg-muted/50 p-2 text-xs">
      <dl className="space-y-2">
        {charges.map((charge, index) => (
          <div key={index} className="flex items-start justify-between gap-2">
            <dt className="min-w-0">
              <span>{charge.title}</span>
              {(charge.basis != null || charge.rate != null) && (
                <span className="block text-muted-foreground">
                  {charge.basis != null && `${number.format(Number(charge.basis))} ${charge.basis_unit ?? ""}`}
                  {charge.basis != null && charge.rate != null && " × "}
                  {charge.rate != null && `${number.format(Number(charge.rate))} ${charge.rate_unit ?? ""}`}
                </span>
              )}
              {charge.source && <span className="block text-muted-foreground">{charge.source}</span>}
              {charge.missing_reason && <span className="block text-amber-800">{charge.missing_reason}</span>}
            </dt>
            <dd className="shrink-0 tabular-nums">{formatCharge(charge.amount)}</dd>
          </div>
        ))}
      </dl>
      {!!times?.length && (
        <details className="border-t pt-2">
          <summary className="cursor-pointer font-medium">Как получено время</summary>
          <dl className="mt-2 space-y-2">
            {times.map((time, index) => (
              <div key={index} className="flex items-start justify-between gap-2">
                <dt>
                  {time.title}
                  {time.time_source && <span className="block text-muted-foreground">{timeSourceLabel(time.time_source)}</span>}
                  {time.basis != null && time.effective_rate != null && (
                    <span className="block text-muted-foreground">
                      {number.format(time.basis)} {time.basis_unit}
                      {" ÷ "}{number.format(time.effective_rate)} {time.basis_unit}/мин
                    </span>
                  )}
                </dt>
                <dd className="shrink-0 tabular-nums">{number.format(time.minutes)} мин/шт</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}
