"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { DEFAULT_CAPACITY_HORIZON_DAYS } from "@/lib/capacity";
import type { CapacityLoadRow } from "@/lib/types";

function kmarginHint(utilization: number | null): string {
  if (utilization === null) return "Kmargin 1.0";
  if (utilization < 40) return "Kmargin 0.55";
  if (utilization <= 80) return "Kmargin 1.0";
  if (utilization <= 95) return "Kmargin 1.35";
  return "Kmargin 2.0";
}

interface CapacityForm {
  work_center_group: string;
  horizon_days: string;
  total_fund_minutes: string;
  scheduled_minutes: string;
}

interface CapacitySectionProps {
  rows: CapacityLoadRow[];
  groups: string[];
  isAdmin: boolean;
  onSave: (rowId: number | null, values: CapacityForm) => Promise<void>;
}

export function CapacitySection({ rows, groups, isAdmin, onSave }: CapacitySectionProps) {
  const [editing, setEditing] = useState<{ id: number | null; form: CapacityForm } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const availableGroups = groups.filter((group) => !rows.some((row) => row.work_center_group === group));

  function startEdit(row?: CapacityLoadRow) {
    setError(null);
    setEditing({
      id: row?.id ?? null,
      form: {
        work_center_group: row?.work_center_group ?? availableGroups[0] ?? "",
        horizon_days: String(row?.horizon_days ?? DEFAULT_CAPACITY_HORIZON_DAYS),
        total_fund_minutes: row?.total_fund_minutes ?? "",
        scheduled_minutes: row?.scheduled_minutes ?? "0",
      },
    });
  }

  function update(field: keyof CapacityForm, value: string) {
    setEditing((current) => current ? { id: current.id, form: { ...current.form, [field]: value } } : null);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editing || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSave(editing.id, editing.form);
      setEditing(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить фонд APS.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <Table aria-label="Фонд APS по группам">
        <TableHeader>
          <TableRow>
            <TableHead>Группа станков</TableHead>
            <TableHead className="text-right">Горизонт, дней</TableHead>
            <TableHead className="text-right">Фонд, мин</TableHead>
            <TableHead className="text-right">Запланировано, мин</TableHead>
            <TableHead className="text-right">Загрузка</TableHead>
            <TableHead>Kmargin</TableHead>
            {isAdmin && <TableHead />}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.id}>
              <TableCell className="font-medium">{row.work_center_group}</TableCell>
              <TableCell className="text-right tabular-nums">{row.horizon_days}</TableCell>
              <TableCell className="text-right tabular-nums">{row.total_fund_minutes}</TableCell>
              <TableCell className="text-right tabular-nums">{row.scheduled_minutes}</TableCell>
              <TableCell className="text-right tabular-nums">{row.utilization_percent == null ? "—" : row.utilization_percent.toFixed(1) + "%"}</TableCell>
              <TableCell className="text-xs text-zinc-600">{kmarginHint(row.utilization_percent)}</TableCell>
              {isAdmin && (
                <TableCell className="text-right">
                  <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => startEdit(row)}>Изменить фонд</Button>
                </TableCell>
              )}
            </TableRow>
          ))}
          {rows.length === 0 && (
            <TableRow>
              <TableCell colSpan={isAdmin ? 7 : 6} className="text-center text-zinc-500">Фонд APS по группам пока не задан.</TableCell>
            </TableRow>
          )}
        </TableBody>
      </Table>
      {isAdmin && !editing && availableGroups.length > 0 && (
        <Button type="button" size="sm" variant="outline" onClick={() => startEdit()}>Добавить фонд</Button>
      )}
      {isAdmin && editing && (
        <form onSubmit={(event) => void save(event)} className="space-y-2 rounded border p-3 text-xs">
          <fieldset disabled={busy} className="grid gap-2 sm:grid-cols-4">
            {editing.id == null ? (
              <label className="grid gap-1">Группа станков
                <select required value={editing.form.work_center_group} onChange={(event) => update("work_center_group", event.target.value)} className="h-9 rounded-md border border-input px-2 text-sm">
                  {availableGroups.map((group) => <option key={group} value={group}>{group}</option>)}
                </select>
              </label>
            ) : (
              <div className="grid gap-1">Группа станков
                <span className="flex h-9 items-center px-2 font-medium">{editing.form.work_center_group}</span>
              </div>
            )}
            <label className="grid gap-1">Горизонт, дней
              <Input type="number" min={1} max={365} step={1} required value={editing.form.horizon_days} onChange={(event) => update("horizon_days", event.target.value)} />
            </label>
            <label className="grid gap-1">Фонд, мин
              <Input type="number" min="0.01" step="0.01" required value={editing.form.total_fund_minutes} onChange={(event) => update("total_fund_minutes", event.target.value)} />
            </label>
            <label className="grid gap-1">Запланировано, мин
              <Input type="number" min={0} step="0.01" required value={editing.form.scheduled_minutes} onChange={(event) => update("scheduled_minutes", event.target.value)} />
            </label>
          </fieldset>
          {error && <p role="alert" className="text-red-700">{error}</p>}
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={busy}>Сохранить фонд</Button>
            <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setEditing(null)}>Отмена</Button>
          </div>
        </form>
      )}
    </div>
  );
}
