"use client";

import Link from "next/link";
import { useState } from "react";

import { ProjectPageHeader } from "@/components/navigation/ProjectPageHeader";
import { useProjectResource } from "@/components/navigation/use-project-resource";
import { SupportQueue } from "@/components/support/SupportQueue";
import { Button, buttonVariants } from "@/components/ui/button";
import type { Quote } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

export default function SupportPage() {
  const role = useAuthStore((store) => store.user?.role);
  const { data: quotes, error, token, reload } = useProjectResource<Quote[]>(
    "/quotes", "/support", "Не удалось загрузить сохранённые расчёты.",
  );
  const [search, setSearch] = useState("");
  const query = search.trim().replace(/^№\s*/, "").toLocaleLowerCase("ru-RU");
  const matches = quotes?.filter((quote) =>
    quote.name.toLocaleLowerCase("ru-RU").includes(query) || String(quote.id).includes(query),
  );
  const canReview = role === "TECHNOLOGIST" || role === "ADMIN";

  return (
    <div className="min-h-screen bg-zinc-50 text-zinc-900">
      <ProjectPageHeader title="Поддержка" />
      <main className="mx-auto max-w-5xl space-y-4 px-4 py-6 sm:px-6">
        {token && canReview && (
          <nav aria-label="Разделы поддержки" className="flex flex-wrap gap-2">
            <a href="#support-quote" className={buttonVariants({ variant: "outline", size: "sm" })}>Найти КП</a>
            <a href="#support-queue" className={buttonVariants({ variant: "outline", size: "sm" })}>Очередь замечаний</a>
          </nav>
        )}
        <section id="support-quote" aria-labelledby="support-quote-title" className="space-y-3 rounded-lg border bg-white p-4">
          <h2 id="support-quote-title" className="font-semibold">Замечание к расчёту</h2>
          <label className="grid max-w-sm gap-1 text-sm">
            Номер или название КП
            <input type="search" value={search} onChange={(event) => setSearch(event.target.value)}
              className="min-h-9 rounded-md border px-2" />
          </label>
          {error ? (
            <div className="flex flex-wrap items-center gap-2">
              <p role="alert" className="text-sm text-red-700">{error}</p>
              <Button type="button" size="sm" variant="outline" onClick={reload}>Повторить</Button>
            </div>
          ) : matches == null ? (
            <p role="status" className="text-sm text-zinc-600">Загрузка расчётов…</p>
          ) : matches.length === 0 ? (
            <p className="text-sm text-zinc-600">{query ? "Расчёты по запросу не найдены." : "Сохранённых расчётов пока нет."}</p>
          ) : (
            <ul className="divide-y">
              {matches.map((quote) => (
                <li key={quote.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                  <div className="min-w-0">
                    <p className="break-words font-medium">{quote.name}</p>
                    <p className="text-xs text-zinc-600">КП №{quote.id}{quote.status === "draft" && " · Черновик"}</p>
                  </div>
                  <Link href={`/quotes/${quote.id}/report#report-feedback`}
                    aria-label={`Открыть замечания к КП №${quote.id}`}
                    className={buttonVariants({ variant: "outline", size: "sm" })}>
                    Открыть замечания
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
        {token && canReview && <SupportQueue token={token} />}
      </main>
    </div>
  );
}
