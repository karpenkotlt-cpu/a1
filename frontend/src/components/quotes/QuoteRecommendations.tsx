import type { SteppedShaftReport } from "@/lib/constructor-types";
import {
  REPORT_SECTION_LABELS,
  reportStepAnchor,
  reportStockAnchor,
  type Recommendation,
} from "@/lib/quote-report";

export function QuoteRecommendations({ items, shaft }: {
  items: Recommendation[];
  shaft: SteppedShaftReport | null | undefined;
}) {
  return (
    <ul className="divide-y text-sm">
      {items.map((item) => {
        const step = shaft?.steps.find((row) => row.step_id === item.step_id);
        const anchor = step ? reportStepAnchor(step.step_id)
          : item.variant_id ? reportStockAnchor(item.variant_id) : `report-${item.section}`;
        const label = step ? `К переходу «${step.title}»`
          : item.variant_id ? "К варианту заготовки" : REPORT_SECTION_LABELS[item.section];
        return (
          <li key={`${item.code}:${item.step_id ?? item.variant_id ?? item.section}`} className="py-3 first:pt-0 last:pb-0">
            <p className="font-semibold">{item.action}</p>
            <p className="mt-1 text-zinc-700">{item.reason}</p>
            <a href={`#${encodeURIComponent(anchor)}`} className="mt-1 inline-block font-medium text-sky-800 underline underline-offset-2">
              {label}
            </a>
          </li>
        );
      })}
    </ul>
  );
}
