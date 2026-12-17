"use client";

import { Tabs } from "@base-ui/react/tabs";

import { QuoteCalendarPlan } from "@/components/quotes/QuoteCalendarPlan";
import { QuoteCapacityLoad } from "@/components/quotes/QuoteCapacityLoad";
import { SeparateCostTimes } from "@/components/quotes/QuoteCostLedger";
import { QuoteTimePlan } from "@/components/quotes/QuoteTimePlan";
import type { BatchCapacityLoad } from "@/lib/capacity";
import type { SeparateCostReport } from "@/lib/separate-cost";

const tab = "rounded-md px-3 py-1.5 text-sm font-medium text-zinc-600 hover:bg-zinc-100 data-active:bg-zinc-900 data-active:text-white";

export function QuoteProductionPlan({ report, batchSize, capacity, calendar }: {
  report: SeparateCostReport;
  batchSize: number;
  capacity: BatchCapacityLoad | null | undefined;
  calendar?: { quoteId: number; horizonDays: number };
}) {
  const gantt = (
    <div className="space-y-4">
      <QuoteTimePlan plan={report.time_plan} />
      <SeparateCostTimes report={report} batchSize={batchSize} />
    </div>
  );
  if (!capacity && !calendar) return gantt;

  return (
    <Tabs.Root defaultValue="gantt" className="space-y-4">
      <Tabs.List aria-label="Производственный план" className="flex flex-wrap gap-1 border-b pb-2">
        <Tabs.Tab value="gantt" className={tab}>Гантт</Tabs.Tab>
        {capacity && <Tabs.Tab value="capacity" className={tab}>Загрузка</Tabs.Tab>}
        {calendar && <Tabs.Tab value="calendar" className={tab}>Календарный план</Tabs.Tab>}
      </Tabs.List>
      <Tabs.Panel value="gantt">{gantt}</Tabs.Panel>
      {capacity && <Tabs.Panel value="capacity"><QuoteCapacityLoad load={capacity} /></Tabs.Panel>}
      {calendar && <Tabs.Panel value="calendar"><QuoteCalendarPlan {...calendar} /></Tabs.Panel>}
    </Tabs.Root>
  );
}
