import { formatDate } from "@/lib/quote-format";
import type { DrawingRequirements } from "@/lib/types";

const decimal = (value: string) => value.replace(".", ",");

export function DrawingRequirementsSummary({ requirements }: { requirements: DrawingRequirements | null }) {
  if (!requirements?.zones.length) {
    return <p className="text-sm text-zinc-600">Подтверждённых требований пока нет.</p>;
  }

  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-zinc-600">Подтверждено {formatDate(requirements.confirmed_at)} · {requirements.confirmed_by}</p>
      <ul className="grid gap-2 sm:grid-cols-2">
        {requirements.zones.map((zone, index) => {
          const values = [
            zone.nominal_mm != null && `Размер ${decimal(zone.nominal_mm)} мм`,
            zone.lower_deviation_mm != null && `Нижнее отклонение ${decimal(zone.lower_deviation_mm)} мм`,
            zone.upper_deviation_mm != null && `Верхнее отклонение ${decimal(zone.upper_deviation_mm)} мм`,
            zone.roughness_ra != null && `Ra ${decimal(zone.roughness_ra)} мкм`,
            zone.hardness && `Твёрдость ${zone.hardness}`,
          ].filter(Boolean);
          return (
            <li key={`${index}-${zone.zone}`} className="rounded border p-2 print:break-inside-avoid">
              <p className="break-words font-medium">{zone.zone}</p>
              {values.length > 0 && <p className="mt-0.5 text-xs text-zinc-700">{values.join(" · ")}</p>}
              {zone.note && <p className="mt-0.5 whitespace-pre-wrap break-words text-xs">{zone.note}</p>}
              {zone.source && <p className="mt-0.5 break-words text-xs text-zinc-600">Распознано «{zone.source.text}»</p>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
