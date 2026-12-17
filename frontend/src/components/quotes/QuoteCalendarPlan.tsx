"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { ApiError, apiFetch } from "@/lib/api";
import { reportNumber } from "@/lib/quote-format";
import {
  SHOP_OFFSET, calendarTime, type QuoteCalendarBooking, type QuoteCalendarPlan as CalendarPlan,
} from "@/lib/resource-calendar";
import { useAuthStore } from "@/stores/auth";

function setupName(number: number) {
  return number === 0 ? "Отрезка" : `Установ ${number}`;
}

function minutes(value: string) {
  return reportNumber(Number(value));
}

function PlannedSetups({ plan, booked = false }: { plan: CalendarPlan; booked?: boolean }) {
  const first = plan.setups[0];
  const last = plan.setups.at(-1);
  const issue = plan.issue;
  return (
    <div className="space-y-3">
      <p className="text-xs text-zinc-600">
        Данные календаря на {calendarTime(plan.planning_time)} · период до {calendarTime(plan.period.ends_at)}
      </p>
      {first && last && (
        <>
          <p className="font-medium">
            Размещённые операции с {calendarTime(first.starts_at, true)} до {calendarTime(last.ends_at, true)}
          </p>
          <Table aria-label={booked ? "Забронированные окна станков" : "Предварительный план станков"}>
            <TableHeader>
              <TableRow>
                <TableHead>Установ и переходы</TableHead>
                <TableHead>Станок</TableHead>
                <TableHead>Начало</TableHead>
                <TableHead>Окончание</TableHead>
                <TableHead className="text-right">Размещено, шт</TableHead>
                <TableHead className="text-right">Занятость, мин</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {plan.setups.map((setup) => (
                <TableRow key={setup.setup_number}>
                  <TableCell className="whitespace-normal align-top">
                    <details>
                      <summary className="cursor-pointer font-medium">{setupName(setup.setup_number)}</summary>
                      <p className="mt-1 text-xs text-zinc-600">Тпз по установу {minutes(setup.preparation_minutes)} мин</p>
                      <ol className="mt-2 space-y-2 text-xs">
                        {setup.series.map((series) => (
                          <li key={series.first_part} className="space-y-1 border-l pl-2">
                            <p className="font-medium">
                              {series.first_part === series.last_part ? `Деталь ${series.first_part}` : `Детали ${series.first_part}–${series.last_part}`}
                            </p>
                            <p className="text-zinc-600">
                              {calendarTime(series.starts_at, true)} — {calendarTime(series.ends_at, true)}
                              {" · "}Тпз {minutes(series.preparation_minutes)} мин
                            </p>
                            <ol className="space-y-1">
                              {series.steps.map((step) => (
                                <li key={step.step_id}>
                                  <div>{step.title}</div>
                                  <div className="text-zinc-600">
                                    {calendarTime(step.starts_at, true)} — {calendarTime(step.ends_at, true)} · {minutes(step.minutes)} мин
                                  </div>
                                </li>
                              ))}
                            </ol>
                          </li>
                        ))}
                      </ol>
                    </details>
                  </TableCell>
                  <TableCell className="align-top">{setup.center_code}</TableCell>
                  <TableCell className="align-top tabular-nums">{calendarTime(setup.starts_at, true)}</TableCell>
                  <TableCell className="align-top tabular-nums">{calendarTime(setup.ends_at, true)}</TableCell>
                  <TableCell className="text-right align-top tabular-nums">{setup.planned_parts} / {plan.batch_size}</TableCell>
                  <TableCell className="text-right align-top tabular-nums">{minutes(setup.batch_minutes)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </>
      )}
      {issue && (
        <div role="status" className="rounded border border-amber-200 bg-amber-50 p-3 text-amber-950">
          <p className="font-medium">{setupName(issue.setup_number)}{issue.center_code && ` · ${issue.center_code}`}</p>
          <p>{issue.message}
            {issue.remaining_parts != null && ` Осталось ${issue.remaining_parts} шт.`}
            {issue.required_minutes != null && ` Требуется ${minutes(issue.required_minutes)} мин.`}
          </p>
        </div>
      )}
      <div className="space-y-1 text-xs text-zinc-600">
        <p>Пауза между разными станками {minutes(plan.transfer_pause_minutes)} мин по сменам следующего станка.</p>
        {plan.manual_work_minutes == null ? <p>Для ручных операций требуется норма времени.</p>
          : Number(plan.manual_work_minutes) > 0 && <p>Ручные операции по смете занимают ещё {minutes(plan.manual_work_minutes)} мин.</p>}
        {plan.cooperation_lead_days > 0 && <p>Срок кооперации по смете {reportNumber(plan.cooperation_lead_days)} раб. дн.</p>}
      </div>
    </div>
  );
}

export function QuoteCalendarPlan({ quoteId, horizonDays }: {
  quoteId: number;
  horizonDays: number;
}) {
  const token = useAuthStore((state) => state.token);
  const role = useAuthStore((state) => state.user?.role);
  const canBook = role === "TECHNOLOGIST" || role === "ADMIN";
  const [start, setStart] = useState("");
  const [days, setDays] = useState(String(horizonDays));
  const [loading, setLoading] = useState<"plan" | "confirm" | "release" | null>(null);
  const [plan, setPlan] = useState<CalendarPlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [booking, setBooking] = useState<QuoteCalendarBooking | null | undefined>(undefined);
  const [readError, setReadError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const bookingPath = `/quotes/${quoteId}/calendar-booking`;

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    void apiFetch<QuoteCalendarBooking | null>(bookingPath, token, { signal: controller.signal }).then(
      (current) => { if (!controller.signal.aborted) setBooking(current); },
      (err: unknown) => {
        if (!controller.signal.aborted) {
          setReadError(err instanceof Error ? err.message : "Не удалось проверить бронь КП.");
        }
      },
    );
    return () => controller.abort();
  }, [bookingPath, token, revision]);

  function refreshBooking() {
    setBooking(undefined);
    setReadError(null);
    setRevision((current) => current + 1);
  }

  async function calculate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token || loading) return;
    setLoading("plan");
    setError(null);
    setPlan(null);
    const query = new URLSearchParams({ horizon_days: days });
    if (start) query.set("earliest_start", start + SHOP_OFFSET);
    try {
      setPlan(await apiFetch<CalendarPlan>(`/quotes/${quoteId}/calendar-plan?${query}`, token));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось построить календарный план.");
    } finally {
      setLoading(null);
    }
  }

  async function confirm() {
    if (!token || !canBook || !plan || plan.issue || loading) return;
    setLoading("confirm");
    setError(null);
    try {
      const reserved = await apiFetch<QuoteCalendarBooking>(bookingPath, token, {
        method: "POST",
        body: {
          earliest_start: plan.period.starts_at,
          horizon_days: plan.horizon_days,
          expected_plan_version: plan.plan_version,
        },
      });
      setBooking(reserved);
      setPlan(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось забронировать станки.");
      if (err instanceof ApiError && err.status === 409) {
        setPlan(null);
        refreshBooking();
      }
    } finally {
      setLoading(null);
    }
  }

  async function release() {
    if (!token || !canBook || !booking || loading || !window.confirm("Снять бронь и освободить все окна КП?")) return;
    setLoading("release");
    setError(null);
    try {
      await apiFetch(`${bookingPath}?version=${booking.version}`, token, { method: "DELETE" });
      setBooking(null);
      setPlan(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось снять бронь.");
      if (err instanceof ApiError && err.status === 409) refreshBooking();
    } finally {
      setLoading(null);
    }
  }

  return (
    <section aria-label="Календарный план КП" className="space-y-3 text-sm">
      {readError && (
        <div className="space-y-2">
          <p role="alert" className="text-red-700">{readError}</p>
          <Button type="button" size="sm" variant="outline" onClick={refreshBooking}>Проверить бронь</Button>
        </div>
      )}
      {booking === undefined && !readError && <p role="status" className="text-zinc-600">Проверка брони…</p>}
      {booking === null && (
        <form onSubmit={(event) => void calculate(event)} className="space-y-2">
          <fieldset disabled={loading !== null} className="flex flex-wrap items-end gap-2">
            <label className="grid gap-1">Начать не ранее
              <Input type="datetime-local" value={start} onChange={(event) => {
                setStart(event.target.value);
                setPlan(null);
                setError(null);
              }} />
            </label>
            <label className="grid gap-1">Горизонт, дней
              <Input type="number" className="w-24" required min={1} max={365} value={days} onChange={(event) => {
                setDays(event.target.value);
                setPlan(null);
                setError(null);
              }} />
            </label>
            <Button type="submit" size="sm" disabled={!token || loading !== null}>
              {loading === "plan" ? "Поиск окон…" : "Подобрать окна"}
            </Button>
          </fieldset>
          <p className="text-xs text-zinc-600">
            Время Самары (UTC+04:00). При пустом поле отсчёт начинается с текущего времени.{" "}
            <Link href="/rates#resource-calendar" className="text-sky-800 underline underline-offset-2">Смены и занятость станков</Link>
          </p>
          <p className="text-xs text-zinc-600">Подтверждение доступно технологу и администратору после размещения всей партии.</p>
        </form>
      )}
      {error && <p role="alert" className="text-red-700">{error}</p>}
      {booking && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded border bg-zinc-50 p-3">
            <p role="status" className="font-medium">Бронь подтверждена {calendarTime(booking.created_at)}</p>
            <div className="flex flex-wrap items-center gap-2">
              <Link href="/rates#resource-calendar" className="text-sm text-sky-800 underline underline-offset-2">Календарь станков</Link>
              {canBook && (
                <Button type="button" size="sm" variant="outline" disabled={loading !== null} onClick={() => void release()}>
                  {loading === "release" ? "Освобождение окон…" : "Снять бронь"}
                </Button>
              )}
            </div>
          </div>
          <PlannedSetups plan={booking.plan} booked />
        </div>
      )}
      {booking === null && plan && (
        <div className="space-y-3">
          <PlannedSetups plan={plan} />
          {canBook && !plan.issue && plan.setups.some((setup) => Number(setup.batch_minutes) > 0) && (
            <Button type="button" size="sm" disabled={loading !== null} onClick={() => void confirm()}>
              {loading === "confirm" ? "Бронирование…" : "Подтвердить бронь"}
            </Button>
          )}
        </div>
      )}
    </section>
  );
}
