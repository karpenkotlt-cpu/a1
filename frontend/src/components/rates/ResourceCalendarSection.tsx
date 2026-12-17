"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import { DEFAULT_CAPACITY_HORIZON_DAYS } from "@/lib/capacity";
import { reportNumber } from "@/lib/quote-format";
import {
  calendarDates,
  calendarInputTime,
  calendarTime,
  SHOP_OFFSET,
  type CalendarEntry,
  type CalendarKind,
  type CenterCalendar,
} from "@/lib/resource-calendar";
import type { WorkCenterRow } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

const ENTRY_NAMES: Record<CalendarKind, string> = { shift: "Смена", occupied: "Занятость" };

interface CalendarDraft {
  id: number | null;
  kind: CalendarKind;
  start: string;
  end: string;
  label: string;
}

const emptyPeriod = { from: "", days: String(DEFAULT_CAPACITY_HORIZON_DAYS) };

export function ResourceCalendarSection({ centers }: { centers: WorkCenterRow[] }) {
  const token = useAuthStore((state) => state.token);
  const role = useAuthStore((state) => state.user?.role);
  const isAdmin = role === "ADMIN";
  const canSetOccupied = isAdmin || role === "TECHNOLOGIST";
  const [centerId, setCenterId] = useState<number | null>(null);
  const selected = centers.find((center) => center.id === centerId) ?? centers[0];
  const [filters, setFilters] = useState(emptyPeriod);
  const [period, setPeriod] = useState(emptyPeriod);
  const [revision, refresh] = useState(0);
  const [result, setResult] = useState<{ key: string; calendar?: CenterCalendar; error?: string } | null>(null);
  const [draft, setDraft] = useState<CalendarDraft | null>(null);
  const [saving, setSaving] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const query = new URLSearchParams({
    work_center_id: String(selected?.id),
    horizon_days: period.days,
  });
  if (period.from) query.set("from_date", period.from);
  const path = selected ? "/resource-calendar?" + query.toString() : null;
  const key = `${path}#${revision}`;
  const current = result?.key === key ? result : null;

  useEffect(() => {
    if (!token || !path) return;
    const controller = new AbortController();
    void apiFetch<CenterCalendar>(path, token, { signal: controller.signal }).then(
      (calendar) => setResult({ key, calendar }),
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setResult({ key, error: error instanceof Error ? error.message : "Ошибка загрузки календаря." });
        }
      },
    );
    return () => controller.abort();
  }, [key, path, token]);

  function edit(kind: CalendarKind, row?: CalendarEntry) {
    setActionError(null);
    setDraft({
      id: row?.id ?? null,
      kind,
      start: row ? calendarInputTime(row.starts_at) : "",
      end: row ? calendarInputTime(row.ends_at) : "",
      label: row?.label ?? "",
    });
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || !selected || !token || saving) return;
    setSaving(true);
    setActionError(null);
    const window = {
      starts_at: draft.start + SHOP_OFFSET,
      ends_at: draft.end + SHOP_OFFSET,
      label: draft.label.trim() || null,
    };
    try {
      if (draft.id == null) {
        await apiFetch("/resource-calendar", token, {
          method: "POST",
          body: { ...window, kind: draft.kind, work_center_id: selected.id },
        });
      } else {
        await apiFetch(`/resource-calendar/${draft.id}`, token, { method: "PATCH", body: window });
      }
      setDraft(null);
      refresh((value) => value + 1);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Ошибка сохранения интервала.");
    } finally {
      setSaving(false);
    }
  }

  async function remove(row: CalendarEntry) {
    if (!token || saving || !window.confirm("Удалить этот интервал из календаря станка?")) return;
    setSaving(true);
    setActionError(null);
    try {
      await apiFetch(`/resource-calendar/${row.id}`, token, { method: "DELETE" });
      if (draft?.id === row.id) setDraft(null);
      refresh((value) => value + 1);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Ошибка удаления интервала.");
    } finally {
      setSaving(false);
    }
  }

  if (!selected) return <p className="text-sm text-zinc-600">Добавьте станок в НСИ, чтобы открыть его календарь.</p>;
  const calendar = current?.calendar;
  const fund = calendar?.minutes.fund_minutes;
  const occupied = calendar?.minutes.occupied_minutes;

  return (
    <section aria-label="Ресурсный календарь" className="space-y-3 text-sm">
      <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
        event.preventDefault();
        setPeriod(filters);
      }}>
        <label className="grid gap-1">Станок
          <select value={selected.id} disabled={saving} className="h-9 rounded-md border border-input px-2"
            onChange={(event) => {
              setCenterId(Number(event.target.value));
              setDraft(null);
              setActionError(null);
            }}>
            {centers.map((center) => <option key={center.id} value={center.id}>{center.code} · {center.name}</option>)}
          </select>
        </label>
        <label className="grid gap-1">Начало периода
          <Input type="date" value={filters.from} onChange={(e) => setFilters({ ...filters, from: e.target.value })} />
        </label>
        <label className="grid gap-1">Горизонт, дней
          <Input type="number" className="w-24" min={1} max={365} required value={filters.days}
            onChange={(e) => setFilters({ ...filters, days: e.target.value })} />
        </label>
        <Button type="submit" size="sm" variant="outline">Показать</Button>
      </form>
      <p className="text-xs text-zinc-600">Время Самары (UTC+04:00){calendar && ` · ${calendarDates(calendar.period)}`}</p>
      {current?.error && <p role="alert" className="text-red-700">{current.error}</p>}
      {!current && <p role="status" className="text-zinc-600">Загрузка календаря…</p>}
      {calendar && (
        <>
          {fund == null || occupied == null
            ? <p>На выбранный период смены ещё не заданы.</p>
            : <p className="tabular-nums">
              Фонд {reportNumber(Number(fund))} мин · занято {reportNumber(Number(occupied))} мин · свободно {reportNumber(Number(fund) - Number(occupied))} мин
            </p>}
          {calendar.entries.length > 0 && (
            <Table aria-label="Интервалы станка">
              <TableHeader>
                <TableRow>
                  <TableHead>Интервал</TableHead>
                  <TableHead>Начало</TableHead>
                  <TableHead>Окончание</TableHead>
                  <TableHead>Пояснение</TableHead>
                  {canSetOccupied && <TableHead />}
                </TableRow>
              </TableHeader>
              <TableBody>
                {calendar.entries.map((row) => (
                  <TableRow key={row.id}>
                    <TableCell className="font-medium">{ENTRY_NAMES[row.kind]}</TableCell>
                    <TableCell>{calendarTime(row.starts_at)}</TableCell>
                    <TableCell>{calendarTime(row.ends_at)}</TableCell>
                    <TableCell className="whitespace-normal">
                      {row.booked_quote_id != null && (
                        <Link href={`/quotes/${row.booked_quote_id}/report#report-time`}
                          className="mr-1 text-sky-800 underline underline-offset-2">
                          КП-{row.booked_quote_id}
                        </Link>
                      )}
                      {row.label ?? "—"}
                    </TableCell>
                    {canSetOccupied && (
                      <TableCell className="space-x-1 text-right">
                        {row.booked_quote_id == null && (isAdmin || row.kind === "occupied") && (
                          <>
                            <Button size="xs" type="button" variant="outline" disabled={saving} onClick={() => edit(row.kind, row)}>Изменить</Button>
                            <Button size="xs" type="button" variant="ghost" disabled={saving} onClick={() => void remove(row)}>Удалить</Button>
                          </>
                        )}
                      </TableCell>
                    )}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {isAdmin && <Button size="sm" type="button" variant="outline" disabled={saving} onClick={() => edit("shift")}>Добавить смену</Button>}
        {canSetOccupied && <Button size="sm" type="button" variant="outline" disabled={saving} onClick={() => edit("occupied")}>Указать занятость</Button>}
      </div>
      {draft && (
        <form onSubmit={(event) => void save(event)} aria-label={ENTRY_NAMES[draft.kind]} className="space-y-2 rounded border p-3">
          <h3 className="font-medium">{ENTRY_NAMES[draft.kind]} · {selected.code}</h3>
          <fieldset disabled={saving} className="grid gap-2 sm:grid-cols-3">
            <label className="grid gap-1">Начало
              <Input required type="datetime-local" step="0.001" value={draft.start} onChange={(e) => setDraft({ ...draft, start: e.target.value })} />
            </label>
            <label className="grid gap-1">Окончание
              <Input required type="datetime-local" step="0.001" value={draft.end} onChange={(e) => setDraft({ ...draft, end: e.target.value })} />
            </label>
            <label className="grid gap-1">Пояснение
              <Input maxLength={160} value={draft.label} onChange={(e) => setDraft({ ...draft, label: e.target.value })} />
            </label>
          </fieldset>
          <div className="flex gap-2">
            <Button size="sm" type="submit" disabled={saving}>Сохранить интервал</Button>
            <Button size="sm" type="button" variant="outline" disabled={saving} onClick={() => { setDraft(null); setActionError(null); }}>Отмена</Button>
          </div>
        </form>
      )}
      {actionError && <p role="alert" className="text-red-700">{actionError}</p>}
    </section>
  );
}
