"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { QuoteReportView } from "@/components/quotes/QuoteReportView";
import { DemoCostPreset } from "@/components/rates/SeparateCostSettings";
import { Button, buttonVariants } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { DEMO_REPORTS, type RouteDemo, type ShaftDemo } from "@/lib/route-demo";
import { useAuthStore } from "@/stores/auth";

export function DemoReportPage({ example }: { example: keyof typeof DEMO_REPORTS }) {
  const { href, endpoint, label } = DEMO_REPORTS[example];
  const router = useRouter();
  const token = useAuthStore((state) => state.token);
  const hydrated = useAuthStore((state) => state.hydrated);
  const [report, setReport] = useState<RouteDemo | ShaftDemo | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      router.replace(`/login?next=${href}`);
      return;
    }
    const controller = new AbortController();
    apiFetch<RouteDemo | ShaftDemo>(endpoint, token, { signal: controller.signal })
      .then((snapshot) => {
        if (!controller.signal.aborted) {
          setReport(snapshot);
          setError(null);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("Не удалось загрузить демонстрационный отчёт.");
      });
    return () => controller.abort();
  }, [endpoint, href, hydrated, router, token]);

  const snapshot = token ? report : null;
  const shaft = snapshot && "request" in snapshot ? snapshot : null;
  const route = snapshot && "time_plan" in snapshot ? snapshot : null;
  const separate = shaft?.result.report?.separate_cost;

  return (
    <main className="min-h-screen bg-zinc-50 text-zinc-900 print:bg-white">
      <div className="mx-auto max-w-6xl space-y-4 p-4 sm:p-6 print:p-0">
        <nav aria-label="Действия с отчётом" className="flex flex-wrap justify-between gap-2 print:hidden">
          <Link href="/rates#report-demos" className={buttonVariants({ variant: "outline", size: "sm" })}>← Нормативы</Link>
          {snapshot && <Button type="button" size="sm" onClick={() => window.print()}>Печать</Button>}
        </nav>
        <header>
          <h1 className="text-2xl font-semibold">{snapshot?.title ?? label}</h1>
          {shaft && (
            <p className="mt-1 text-sm text-zinc-600">
              Тестовый пресет №{shaft.version} · {shaft.material} · партия {shaft.request.batch_size} шт.
            </p>
          )}
          {route && (
            <p className="mt-1 text-sm text-zinc-600">
              Тестовые нормы №{route.version} · партия {route.batch_size} шт.
            </p>
          )}
        </header>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        {!snapshot && !error && <p role="status" className="text-sm text-zinc-600">Загрузка отчёта…</p>}
        {separate && <DemoCostPreset report={separate} />}
        {shaft && <QuoteReportView request={shaft.request} result={shaft.result} decision={shaft.decision} material={shaft.material} />}
        {route && <QuoteReportView demo={route} />}
      </div>
    </main>
  );
}
