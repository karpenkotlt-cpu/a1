import { Suspense } from "react";

import QuotePrintView from "@/components/quotes/QuotePrintView";

async function Print({ params }: PageProps<"/quotes/[id]/print">) {
  const { id } = await params;
  return <QuotePrintView id={id} />;
}

export default function Page(props: PageProps<"/quotes/[id]/print">) {
  return (
    <Suspense fallback={<p role="status" className="p-6 text-sm text-zinc-600">Загрузка…</p>}>
      <Print {...props} />
    </Suspense>
  );
}
