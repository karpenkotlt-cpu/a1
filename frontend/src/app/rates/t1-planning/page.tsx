"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { buttonVariants } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import { useAuthStore } from "@/stores/auth";

interface T1PlanningPreset {
  version: number;
  reviewed_on: string;
  region: string;
  material: string;
  batch_size: number;
  sections: {
    title: string;
    entries: {
      field: string;
      value: string | null;
      application: string;
      sources: { title: string; url: string }[];
    }[];
  }[];
}

export default function T1PlanningPage() {
  const router = useRouter();
  const token = useAuthStore((state) => state.token);
  const hydrated = useAuthStore((state) => state.hydrated);
  const [preset, setPreset] = useState<T1PlanningPreset | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      router.replace("/login?next=/rates/t1-planning");
      return;
    }
    const controller = new AbortController();
    apiFetch<T1PlanningPreset>("/production-reference/t1/2026/1", token, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          setPreset(data);
          setError(null);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("Не удалось загрузить плановые данные T1.");
      });
    return () => controller.abort();
  }, [hydrated, router, token]);

  return (
    <main className="min-h-screen bg-zinc-50 text-zinc-900">
      <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
        <Link href="/rates" className={buttonVariants({ variant: "outline", size: "sm" })}>← Нормативы</Link>
        <header>
          <h1 className="text-2xl font-semibold">Плановые нормы и ставки T1</h1>
          {token && preset && (
            <>
              <p className="mt-1 text-sm text-zinc-700">
                {preset.region} · {preset.material} · партия {preset.batch_size} шт.
              </p>
              <p className="mt-1 text-sm text-zinc-600">
                Версия №{preset.version} от {preset.reviewed_on.split("-").reverse().join(".")}. Данные для проверки технологом.
              </p>
            </>
          )}
        </header>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        {!preset && !error && <p role="status" className="text-sm text-zinc-600">Загрузка плановых данных…</p>}
        {token && preset?.sections.map((section) => (
          <section key={section.title} className="space-y-3 rounded-lg border bg-white p-4 sm:p-5">
            <h2 className="text-lg font-semibold">{section.title}</h2>
            <Table aria-label={section.title}>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">Параметр</TableHead>
                  <TableHead scope="col">Значение</TableHead>
                  <TableHead scope="col">Условия применения и источники</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {section.entries.map((entry) => (
                  <TableRow key={entry.field}>
                    <TableCell className="min-w-36 whitespace-normal align-top font-medium">{entry.field}</TableCell>
                    <TableCell className="min-w-36 whitespace-normal align-top tabular-nums">
                      {entry.value ?? <span className="text-amber-800">Требуется уточнение</span>}
                    </TableCell>
                    <TableCell className="min-w-56 whitespace-normal align-top">
                      <p>{entry.application}</p>
                      {entry.sources.length > 0 && (
                        <ul className="mt-2 space-y-1 text-xs">
                          {entry.sources.map((source) => (
                            <li key={source.url}>
                              <a href={source.url} target="_blank" rel="noreferrer" className="text-blue-800 underline underline-offset-2">
                                {source.title}
                              </a>
                            </li>
                          ))}
                        </ul>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </section>
        ))}
      </div>
    </main>
  );
}
