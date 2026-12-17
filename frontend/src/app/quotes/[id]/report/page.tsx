import { Suspense } from "react";

import SavedQuoteReport from "@/components/quotes/QuoteReportView";

async function Report({ params }: PageProps<"/quotes/[id]/report">) {
  const { id } = await params;
  return <SavedQuoteReport key={id} id={id} />;
}

export default function Page(props: PageProps<"/quotes/[id]/report">) {
  return (
    <Suspense fallback={<p role="status" className="p-6 text-sm text-zinc-600">Загрузка отчёта…</p>}>
      <Report {...props} />
    </Suspense>
  );
}
