"use client";

import { Fragment, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import { AdemSourceBlock } from "@/components/adem/AdemSourceBlock";
import { passportLimit } from "@/lib/adem";
import type { EquipmentMarketReference, WorkCenterCatalogFields, WorkCenterRow } from "@/lib/types";

const MACHINE_TYPE_TITLES: Record<string, string> = {
  TURNING_CNC: "Токарный ЧПУ",
  TURNING_CONVENTIONAL: "Токарный универсальный",
  MILLING_3AXIS: "Фрезерный 3-осевой",
  MILLING_5AXIS: "Фрезерный 5-осевой",
  DRILLING: "Сверлильный",
  GRINDING: "Шлифовальный",
  WEDM: "Проволочно-вырезной электроэрозионный",
  EDM_DRILLING: "Электроэрозионный сверлильный",
  TAPPING: "Резьбонарезной",
  BANDSAW: "Ленточнопильный",
  GEAR_CUTTING: "Зубонарезной",
  GEAR_CUTTING_ATTACHMENT: "Зубофрезерный приводной блок",
  KEYWAY: "Шпоночный",
  LASER: "Лазерный",
  PRESS_BRAKE: "Листогиб",
  WELDING_POST: "Сварочный пост",
};

const LIMIT_FIELDS = [
  ["workspace_x_mm", "Ход X, мм", 0.1, 9999999.9],
  ["workspace_y_mm", "Ход Y, мм", 0.1, 9999999.9],
  ["workspace_z_mm", "Ход Z, мм", 0.1, 9999999.9],
  ["max_turning_diameter_mm", "Проходной Ø, мм", 0.1, 9999999.9],
  ["max_rpm", "Макс. об/мин", 1, 2147483647],
  ["spindle_power_kw", "Мощность шпинделя, кВт", 0.01, 9999.99],
] as const;

const labelClass = "grid gap-1 text-xs font-medium";
const fieldClass = "w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 text-sm";
const rubles = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const minuteRate = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 4 });

interface WorkCentersSectionProps {
  centers: WorkCenterRow[];
  isAdmin: boolean;
  onAdd: (fields: WorkCenterCatalogFields & { code: string }) => Promise<void>;
  onSave: (id: number, fields: Partial<WorkCenterCatalogFields>) => Promise<void>;
  onDelete: (id: number) => Promise<void>;
  /** Право подтверждать привязки к пакету ADEM90; без него блок только читается. */
  token?: string | null;
  canBind?: boolean;
  onChanged?: () => void;
}

function MarketReferenceDetails({ reference }: { reference: EquipmentMarketReference }) {
  const benchmarks = [
    ["Цена покупки", "₽", reference.purchase],
    ["Станко-час", "₽/ч", reference.rate_per_hour],
  ] as const;
  return (
    <details className="mt-1 text-xs text-zinc-600">
      <summary className="cursor-pointer">Рыночные ориентиры от {reference.checked_on.split("-").reverse().join(".")}</summary>
      <div className="mt-2 space-y-3">
        {benchmarks.map(([label, unit, benchmark]) => (
          <div key={label}>
            <p className="font-medium">{label}{benchmark.amount != null && ` · ${rubles.format(benchmark.amount)} ${unit}`}</p>
            <p>{benchmark.basis}</p>
            <ul className="mt-1 space-y-1">
              {Object.entries(benchmark.sources).map(([title, url]) => (
                <li key={title}><a className="underline" href={url} target="_blank" rel="noreferrer">{title}</a></li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </details>
  );
}

function EquipmentForm({ center, busy, onSubmit, onCancel }: {
  center: WorkCenterRow | null;
  busy: boolean;
  onSubmit: (code: string, fields: WorkCenterCatalogFields) => Promise<void>;
  onCancel: () => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: string) => String(form.get(name) ?? "").trim();
    const machineType = value("machine_type");
    const defaultGroup = machineType === "TURNING_CONVENTIONAL" ? "TURNING_MANUAL" : machineType;
    void onSubmit(value("code"), {
      name: value("name"),
      machine_type: machineType,
      group_code: value("group_code") || defaultGroup,
      equipment_type: value("equipment_type") || null,
      specifications: value("specifications") || null,
      data_reliability: value("data_reliability") || null,
      is_active: form.has("is_active"),
      machine_cost: value("machine_cost") || null,
      machine_rate_per_min: value("machine_rate_per_min") || null,
      workspace_x_mm: value("workspace_x_mm") || null,
      workspace_y_mm: value("workspace_y_mm") || null,
      workspace_z_mm: value("workspace_z_mm") || null,
      max_turning_diameter_mm: value("max_turning_diameter_mm") || null,
      max_rpm: Number(value("max_rpm")) || null,
      spindle_power_kw: value("spindle_power_kw") || null,
    });
  }

  return (
    <form onSubmit={submit} className="rounded-lg border bg-background p-3 whitespace-normal">
      <fieldset disabled={busy} className="space-y-3">
        <legend className="font-medium">{center ? `Редактирование ${center.code}` : "Новая позиция оборудования"}</legend>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <label className={labelClass}>
            Код оборудования
            <Input name="code" required readOnly={center !== null} maxLength={50}
              pattern={"[A-Za-z0-9_\\-]+"} defaultValue={center?.code} placeholder="Например, CA6240_02" />
          </label>
          <label className={`${labelClass} lg:col-span-2`}>
            Название
            <Input name="name" required maxLength={200} defaultValue={center?.name} />
          </label>
          <label className={labelClass}>
            Категория
            <select name="machine_type" className={fieldClass} defaultValue={center?.machine_type ?? "TURNING_CNC"}>
              {Object.entries(MACHINE_TYPE_TITLES).map(([code, title]) => (
                <option key={code} value={code}>{title}</option>
              ))}
            </select>
          </label>
          <label className={labelClass}>
            Группа операций
            <Input name="group_code" required={center !== null} maxLength={50}
              defaultValue={center?.group_code} placeholder="По категории" />
          </label>
          <label className={labelClass}>
            Тип оборудования
            <Input name="equipment_type" maxLength={120} defaultValue={center?.equipment_type ?? ""} />
          </label>
          <label className={`${labelClass} sm:col-span-2 lg:col-span-3`}>
            Характеристики
            <textarea name="specifications" className={fieldClass} rows={3} maxLength={4000}
              defaultValue={center?.specifications ?? ""} />
          </label>
          <label className={labelClass}>
            Достоверность данных
            <Input name="data_reliability" maxLength={200} defaultValue={center?.data_reliability ?? ""} />
          </label>
          <label className={labelClass}>
            Цена покупки, ₽
            <Input name="machine_cost" type="number" min="0.01" max="999999999999.99"
              step="0.01" defaultValue={center?.machine_cost ?? ""} />
          </label>
          <label className={labelClass}>
            Ставка, ₽/мин
            <Input name="machine_rate_per_min" type="number" min="0.0001" max="99999999.9999"
              step="0.0001" defaultValue={center?.machine_rate_per_min ?? ""} />
          </label>
          {LIMIT_FIELDS.map(([key, label, step, max]) => {
            // Пустое поле карточки при расчёте заполняется паспортом ADEM.
            const fromAdem = center?.[key] == null ? passportLimit(center?.adem, key) : null;
            return (
              <label key={key} className={labelClass}>
                {label}
                <Input name={key} type="number" min={step} max={max} step={step} defaultValue={center?.[key] ?? ""} />
                {fromAdem && <span className="font-normal text-zinc-500">В паспорте ADEM: {fromAdem}</span>}
              </label>
            );
          })}
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input name="is_active" type="checkbox" defaultChecked={center?.is_active ?? true} />
          Активное оборудование
        </label>
        <div className="flex gap-2">
          <Button type="submit" size="sm">Сохранить</Button>
          <Button type="button" size="sm" variant="outline" onClick={onCancel}>Отмена</Button>
        </div>
      </fieldset>
    </form>
  );
}

export function WorkCentersSection({
  centers, isAdmin, onAdd, onSave, onDelete, token, canBind, onChanged,
}: WorkCentersSectionProps) {
  const [editor, setEditor] = useState<WorkCenterRow | "new" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const columnCount = isAdmin ? 5 : 4;

  async function save(code: string, fields: WorkCenterCatalogFields) {
    if (!editor || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (editor === "new") {
        await onAdd({ code, ...fields });
      } else {
        const changes = Object.fromEntries(Object.entries(fields).filter(([key, value]) =>
          value !== (editor[key as keyof WorkCenterCatalogFields] ?? null),
        ));
        if (Object.keys(changes).length) await onSave(editor.id, changes);
      }
      setEditor(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить оборудование.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(center: WorkCenterRow) {
    if (busy || !window.confirm(`Удалить «${center.name}» (${center.code}) из перечня оборудования?`)) return;
    setBusy(true);
    setError(null);
    try {
      await onDelete(center.id);
      if (editor !== "new" && editor?.id === center.id) setEditor(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить оборудование.");
    } finally {
      setBusy(false);
    }
  }

  function edit(next: typeof editor) {
    setEditor(next);
    setError(null);
  }

  return (
    <div className="space-y-3">
      {isAdmin && (
        <Button type="button" size="sm" disabled={busy || editor === "new"} onClick={() => edit("new")}>
          Добавить оборудование
        </Button>
      )}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {isAdmin && editor === "new" && <EquipmentForm center={null} busy={busy} onSubmit={save} onCancel={() => edit(null)} />}
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Оборудование</TableHead>
            <TableHead>Характеристики</TableHead>
            <TableHead className="text-right">Цена покупки, ₽</TableHead>
            <TableHead className="text-right">Станочная ставка</TableHead>
            {isAdmin && <TableHead className="text-right">Действия</TableHead>}
          </TableRow>
        </TableHeader>
        <TableBody>
          {!centers.length && <TableRow><TableCell colSpan={columnCount}>Перечень пуст.</TableCell></TableRow>}
          {centers.map((center) => (
            <Fragment key={center.id}>
              <TableRow>
                <TableCell className="min-w-40 align-top whitespace-normal">
                  <p className="font-medium">{center.name}</p>
                  <p className="text-xs text-zinc-500">{center.code} · {center.group_code}</p>
                  <p className="text-xs text-zinc-600">{center.equipment_type ?? MACHINE_TYPE_TITLES[center.machine_type] ?? center.machine_type}</p>
                  {!center.is_active && <p className="text-xs text-amber-800">Неактивно</p>}
                </TableCell>
                <TableCell className="min-w-60 align-top whitespace-pre-line">
                  {center.specifications && <p>{center.specifications}</p>}
                  {center.data_reliability && <p className="mt-1 text-xs text-zinc-600">{center.data_reliability}</p>}
                  {LIMIT_FIELDS.some(([key]) => center[key] != null) && (
                    <details className="mt-1 text-xs text-zinc-600">
                      <summary className="cursor-pointer">Числовые параметры</summary>
                      <dl>
                        {LIMIT_FIELDS.map(([key, label]) => center[key] != null && (
                          <div key={key} className="flex gap-2"><dt>{label}</dt><dd>{center[key]}</dd></div>
                        ))}
                      </dl>
                    </details>
                  )}
                  {center.market_reference && <MarketReferenceDetails reference={center.market_reference} />}
                  {center.adem && (
                    <details className="mt-1 text-xs text-zinc-600">
                      <summary className="cursor-pointer">
                        Паспорт ADEM{center.adem.bindings[0] ? ` · ${center.adem.bindings[0].title}` : ""}
                      </summary>
                      <div className="mt-1 max-w-xl whitespace-normal">
                        <AdemSourceBlock
                          source={center.adem}
                          entity="work_center"
                          entityId={center.id}
                          token={canBind ? token ?? null : null}
                          onChanged={onChanged}
                        />
                      </div>
                    </details>
                  )}
                </TableCell>
                <TableCell className="text-right align-top tabular-nums">
                  {center.machine_cost != null ? rubles.format(Number(center.machine_cost)) : "—"}
                </TableCell>
                <TableCell className="text-right align-top tabular-nums">
                  {center.machine_rate_per_min != null ? (
                    <>
                      <p>{rubles.format(Number(center.machine_rate_per_min) * 60)} ₽/ч</p>
                      <p className="text-xs text-zinc-600">{minuteRate.format(Number(center.machine_rate_per_min))} ₽/мин</p>
                    </>
                  ) : "—"}
                </TableCell>
                {isAdmin && (
                  <TableCell className="align-top">
                    <div className="flex flex-wrap justify-end gap-1">
                      <Button type="button" size="sm" variant="outline" disabled={busy}
                        onClick={() => edit(center)}>Изменить</Button>
                      <Button type="button" size="sm" variant="destructive" disabled={busy}
                        onClick={() => void remove(center)}>Удалить</Button>
                    </div>
                  </TableCell>
                )}
              </TableRow>
              {isAdmin && editor && editor !== "new" && editor.id === center.id && (
                <TableRow>
                  <TableCell colSpan={columnCount}>
                    <EquipmentForm center={editor} busy={busy} onSubmit={save} onCancel={() => edit(null)} />
                  </TableCell>
                </TableRow>
              )}
            </Fragment>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
