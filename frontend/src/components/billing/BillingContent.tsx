"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { useProjectResource } from "@/components/navigation/use-project-resource";
import { Button, buttonVariants } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { useAuthStore } from "@/stores/auth";

type PlanCode = "trial" | "estimate" | "production";

interface BillingPlan {
  code: PlanCode;
  name: string;
  price_kopecks: number;
  period_days: number | null;
  quote_limit: number;
  features: string[];
}

interface BillingAccount {
  plan_code: PlanCode | null;
  quotes_used: number;
}

const rubles = new Intl.NumberFormat("ru-RU", {
  style: "currency",
  currency: "RUB",
  minimumFractionDigits: 0,
});

function AccountPanel({ plans }: { plans: BillingPlan[] }) {
  const { data, error, reload } = useProjectResource<BillingAccount>(
    "/billing/me", "/billing", "Не удалось загрузить тариф учётной записи.",
  );

  if (error) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <p role="alert" className="text-sm text-red-700">{error}</p>
        <Button type="button" variant="outline" size="sm" onClick={reload}>Повторить</Button>
      </div>
    );
  }
  if (!data) return <p role="status" className="text-sm text-zinc-600">Загрузка тарифа…</p>;
  const plan = plans.find(({ code }) => code === data.plan_code);
  if (!plan) {
    return (
      <section className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-white p-4">
        <div>
          <h2 className="font-semibold">Доступ по роли</h2>
          <p className="mt-1 text-sm text-zinc-600">Роль учётной записи указана в профиле.</p>
        </div>
        <Link href="/profile" className={buttonVariants({ variant: "outline", size: "sm" })}>
          Открыть профиль
        </Link>
      </section>
    );
  }

  const remaining = Math.max(0, plan.quote_limit - data.quotes_used);
  return (
    <section className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-white p-4">
      <div>
        <h2 className="font-semibold">Текущий тариф «{plan.name}»</h2>
        <p className="mt-1 text-sm tabular-nums text-zinc-700">
          Доступно {remaining} из {plan.quote_limit} новых КП
        </p>
      </div>
      <Link
        href={remaining > 0 ? "/constructor" : "/quotes"}
        className={buttonVariants({ variant: "outline", size: "sm" })}
      >
        {remaining > 0 ? "Новый расчёт" : "Сохранённые расчёты"}
      </Link>
    </section>
  );
}

export function BillingContent() {
  const token = useAuthStore((state) => state.token);
  const hydrated = useAuthStore((state) => state.hydrated);
  const [plans, setPlans] = useState<BillingPlan[] | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    apiFetch<BillingPlan[]>("/billing/plans", null, { signal: controller.signal })
      .then((rows) => {
        if (!controller.signal.aborted) setPlans(rows);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError(true);
      });
    return () => controller.abort();
  }, [attempt]);

  return (
    <main className="mx-auto max-w-5xl space-y-5 px-4 py-6 sm:px-6">
      {error ? (
        <div className="flex flex-wrap items-center gap-3">
          <p role="alert" className="text-sm text-red-700">Не удалось загрузить тарифы.</p>
          <Button type="button" variant="outline" size="sm" onClick={() => {
            setError(false);
            setAttempt((value) => value + 1);
          }}>Повторить</Button>
        </div>
      ) : !plans ? (
        <p role="status" className="text-sm text-zinc-600">Загрузка тарифов…</p>
      ) : (
        <>
          {hydrated && (token ? <AccountPanel plans={plans} /> : (
            <div className="flex items-center justify-between gap-3 rounded-lg border bg-white p-4">
              <p className="text-sm text-zinc-700">Войдите, чтобы посмотреть тариф учётной записи.</p>
              <Link href="/login?next=%2Fbilling" className={buttonVariants({ variant: "outline", size: "sm" })}>
                Войти
              </Link>
            </div>
          ))}
          <section aria-label="Пилотные тарифы" className="grid gap-4 md:grid-cols-3">
            {plans.map((plan) => (
              <article key={plan.code} className="rounded-lg border bg-white p-5">
                <h2 className="text-lg font-semibold">{plan.name}</h2>
                <p className="mt-3 flex flex-wrap items-baseline gap-x-2">
                  <span className="text-3xl font-semibold tabular-nums">{rubles.format(plan.price_kopecks / 100)}</span>
                  {plan.period_days !== null && (
                    <span className="text-sm text-zinc-600">за {plan.period_days} дней</span>
                  )}
                </p>
                <p className="mt-2 text-sm font-medium">
                  {plan.quote_limit} новых КП {plan.period_days === null ? "однократно" : "за период"}
                </p>
                <ul className="mt-4 list-disc space-y-1.5 border-t pl-4 pt-4 text-sm text-zinc-700">
                  {plan.features.map((feature) => <li key={feature}>{feature}</li>)}
                </ul>
              </article>
            ))}
          </section>
          <p className="text-sm text-zinc-700">
            Лимит расходуется при сохранении нового КП. Онлайн-оплата будет доступна после подключения провайдера.
            Платный доступ продлевается вручную.
          </p>
        </>
      )}
    </main>
  );
}
