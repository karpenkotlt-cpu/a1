"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import type { OperationRow, WorkCenterRow } from "@/lib/types";

const operationsForMesh = [
  ["SAW_CUT", "Отрезка заготовки"],
  ["DRILL_CNC", "Сверление"],
  ["KEYWAY_CUT", "Обработка шпоночного паза"],
  ["GEAR_HOBBING", "Зубонарезание"],
] as const;

const fields = [
  ["setup_time_base_min", "Наладка, мин/установ", 0, 0.1],
  ["q_rough_cm3_min", "Q, см³/мин", 0.001, 0.001],
  ["s_finish_dm2_min", "S, дм²/мин", 0.001, 0.001],
  ["tool_set_cost", "Стоимость комплекта, ₽", 0, 0.01],
  ["tool_life_min", "Стойкость комплекта, мин", 0.01, 0.01],
] as const;

export function MeshOperationForm({ operations, centers, onSave }: {
  operations: OperationRow[];
  centers: WorkCenterRow[];
  onSave: (values: Record<string, FormDataEntryValue>) => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const missing = operationsForMesh.filter(([code]) => !operations.some((op) => op.code === code));
  const groups = Array.from(new Set(centers
    .filter((center) => center.is_active && Number(center.machine_rate_per_min) > 0)
    .map((center) => center.group_code))).sort();

  if (!missing.length) return null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    setSaving(true);
    try {
      await onSave(values);
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="mt-3 rounded border border-zinc-200 px-3 py-2">
      <summary className="cursor-pointer text-sm font-medium">Добавить норматив операции</summary>
      <form onSubmit={(event) => void submit(event)} className="mt-3 space-y-3">
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="grid gap-1 text-xs">
            Операция
            <select name="code" className="h-8 rounded border border-input px-2">
              {missing.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
          </label>
          <label className="grid gap-1 text-xs">
            Группа рабочих центров
            <select name="work_center_group" required className="h-8 rounded border border-input px-2">
              <option value="">Выберите группу со ставкой</option>
              {groups.map((group) => <option key={group}>{group}</option>)}
            </select>
          </label>
        </div>
        <div className="grid gap-2 sm:grid-cols-3">
          {fields.map(([key, label, min, step]) => (
            <label key={key} className="grid gap-1 text-xs">
              {label}
              <input name={key} type="number" min={min} step={step} required className="h-8 rounded border border-input px-2" />
            </label>
          ))}
        </div>
        <Button type="submit" size="sm" disabled={saving || !groups.length}>Сохранить норматив</Button>
      </form>
    </details>
  );
}
