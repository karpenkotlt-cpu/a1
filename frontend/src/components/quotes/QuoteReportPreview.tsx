"use client";

import { Dialog } from "@base-ui/react/dialog";

import { QuoteReportView } from "@/components/quotes/QuoteReportView";
import { Button } from "@/components/ui/button";
import type { CalculateRequest, CalculationResult } from "@/lib/constructor-types";

export function QuoteReportPreview({ request, result, material, loading, error }: {
  request: CalculateRequest | null;
  result: CalculationResult | null;
  material?: string;
  loading: boolean;
  error: string | null;
}) {
  let status = "Выполните расчёт, чтобы посмотреть отчёт.";
  if (loading) {
    status = "Обновляем расчёт…";
  } else if (result?.calculation_version) {
    status = result.missing_normatives?.length
      ? "Расчёт готов к сохранению как черновик."
      : "Расчёт готов к фиксации цены и сохранению КП.";
  } else if (result) {
    status = "Для фиксации цены обновите расчёт.";
  }

  return (
    <Dialog.Root>
      <Dialog.Trigger render={<Button variant="outline" size="sm" className="mt-3 w-full" />}>
        Предпросмотр отчёта
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-40 bg-zinc-950/40" />
        <Dialog.Popup className="fixed inset-0 z-50 m-auto flex h-fit max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-5xl flex-col overflow-hidden rounded-xl border bg-zinc-50 font-[family-name:var(--font-geist-sans)] shadow-xl outline-none">
          <div className="flex items-start justify-between gap-4 border-b bg-white p-4 sm:px-6">
            <div>
              <Dialog.Title className="text-lg font-semibold">Предпросмотр отчёта</Dialog.Title>
              {!error && (
                <p role="status" className="mt-1 text-sm text-zinc-600">{status}</p>
              )}
            </div>
            <Dialog.Close render={<Button variant="outline" size="sm" />}>Закрыть</Dialog.Close>
          </div>
          {(error || (request && result)) && (
            <div className="min-h-0 overflow-y-auto overscroll-contain p-4 sm:p-6">
              {error && (
                <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">
                  {error}
                </p>
              )}
              {request && result && <QuoteReportView request={request} result={result} material={material} />}
            </div>
          )}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
