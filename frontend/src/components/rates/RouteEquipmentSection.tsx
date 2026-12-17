"use client";

import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { CUTTING_LIMIT_FIELDS } from "@/lib/cutting-mode";
import type { ToolRegistryItem } from "@/lib/tool-registry";
import type { RouteCapability, RouteProcess, RouteToolPassport, WorkCenterRow } from "@/lib/types";

const PROCESSES: Record<RouteProcess, string> = {
  sawing: "Отрезка",
  turning: "Точение",
  boring: "Растачивание",
  face_recess: "Торцевая выборка",
  drilling: "Сверление",
  keyway: "Шпоночная обработка",
  gear_cutting: "Зубонарезание",
  milling: "Фрезерование",
};

const inputClass = "block w-full rounded border border-input px-2 py-1.5 text-sm";

function NumericField({ label, value, onChange, min = 0.001, max = 100_000, required }: {
  label: string;
  value?: number | null;
  onChange: (value: number | undefined) => void;
  min?: number;
  max?: number | null;
  required?: boolean;
}) {
  return (
    <label>
      {label}
      <input type="number" min={min} max={max ?? undefined} step="any" required={required}
        className={inputClass} value={value ?? ""}
        onChange={(event) => onChange(event.currentTarget.value ? event.currentTarget.valueAsNumber : undefined)} />
    </label>
  );
}

type ToolField = [Exclude<keyof RouteToolPassport, "name" | "turning_limits" | "iso_groups" | "registry_item_ids">, string];
const DIAMETERS: ToolField[] = [
  ["min_diameter_mm", "Мин. Ø, мм"], ["max_diameter_mm", "Макс. Ø, мм"],
];
const REACH: ToolField = ["reach_mm", "Рабочий вылет, мм"];
const TOOL_FIELDS: Record<RouteProcess, ToolField[]> = {
  sawing: [],
  turning: [],
  boring: [...DIAMETERS, REACH],
  drilling: [...DIAMETERS, REACH],
  milling: [...DIAMETERS, REACH, ["holder_diameter_mm", "Ø державки, мм"], ["corner_radius_mm", "Радиус режущей кромки, мм"]],
  face_recess: [
    ["min_first_cut_diameter_mm", "Мин. Ø первого врезания, мм"],
    ["max_first_cut_diameter_mm", "Макс. Ø первого врезания, мм"],
    REACH,
  ],
  keyway: [...DIAMETERS, ["slot_width_mm", "Ширина паза, мм"], REACH],
  gear_cutting: [
    ["gear_module_mm", "Модуль, мм"], ["gear_pressure_angle_deg", "Угол профиля, °"],
    ["reach_mm", "Предельная ширина венца, мм"],
  ],
};

function CapabilityEditor({ center, token, onSave }: {
  center: WorkCenterRow;
  token: string;
  onSave: (centerId: number, capabilities: RouteCapability[]) => Promise<void>;
}) {
  const [rows, setRows] = useState<RouteCapability[]>(center.route_capabilities ?? []);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [registry, setRegistry] = useState<ToolRegistryItem[]>([]);
  const [registryError, setRegistryError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void apiFetch<ToolRegistryItem[]>("/tool-registry", token, { signal: controller.signal }).then(
      (items) => {
        if (!controller.signal.aborted) setRegistry(items);
      },
      () => {
        if (!controller.signal.aborted) setRegistryError("Реестр инструмента недоступен.");
      },
    );
    return () => controller.abort();
  }, [token]);

  function update(index: number, patch: Partial<RouteCapability>) {
    setRows((old) => old.map((row, current) => current === index ? { ...row, ...patch } : row));
    setFeedback(null);
  }

  function updateTool(index: number, item: number, patch: Partial<RouteToolPassport>) {
    update(index, {
      tools: rows[index].tools.map((tool, current) => current === item ? { ...tool, ...patch } : tool),
    });
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setFeedback(null);
    try {
      await onSave(center.id, rows);
      setFeedback("Паспорта сохранены.");
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Ошибка сохранения.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(event) => void save(event)} className="space-y-3 text-xs">
      {rows.map((row, index) => (
        <fieldset key={index} disabled={busy} className="space-y-2 rounded border p-3">
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <label>Операция
              <select className={inputClass} value={row.process}
                onChange={(event) => update(index, { process: event.currentTarget.value as RouteProcess })}>
                {Object.entries(PROCESSES).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
              </select>
            </label>
            <label>Закрепление и оснастка
              <input className={inputClass} required maxLength={160} value={row.workholding}
                onChange={(event) => update(index, { workholding: event.currentTarget.value })} />
            </label>
            <NumericField label="Макс. Ø в закреплении, мм" required value={row.max_part_diameter_mm}
              onChange={(max_part_diameter_mm) => update(index, { max_part_diameter_mm })} />
            <NumericField label="Макс. длина в закреплении, мм" required value={row.max_part_length_mm}
              onChange={(max_part_length_mm) => update(index, { max_part_length_mm })} />
            {row.process === "gear_cutting" && (
              <>
                <NumericField label="Мин. наклон зуба, °" min={-75} max={75} value={row.min_helix_deg}
                  onChange={(min_helix_deg) => update(index, { min_helix_deg })} />
                <NumericField label="Макс. наклон зуба, °" min={-75} max={75} value={row.max_helix_deg}
                  onChange={(max_helix_deg) => update(index, { max_helix_deg })} />
              </>
            )}
          </div>
          {row.tools.map((tool, item) => (
            <div key={item} className="grid items-end gap-2 rounded border bg-zinc-50 p-2 sm:grid-cols-3">
              <label>Инструмент
                <input className={inputClass} required maxLength={120} value={tool.name}
                  onChange={(event) => updateTool(index, item, { name: event.currentTarget.value })} />
              </label>
              <fieldset className="space-y-1.5 sm:col-span-3">
                <legend>Материалы ISO</legend>
                <div className="flex flex-wrap gap-3">
                  {["P", "M", "K", "N", "S", "H"].map((group) => (
                    <label className="flex items-center gap-1" key={group}>
                      <input type="checkbox" checked={tool.iso_groups?.includes(group) ?? false}
                        onChange={(event) => updateTool(index, item, {
                          iso_groups: event.currentTarget.checked
                            ? [...(tool.iso_groups ?? []), group]
                            : (tool.iso_groups ?? []).filter((value) => value !== group),
                        })} />
                      {group}
                    </label>
                  ))}
                </div>
              </fieldset>
              <div className="space-y-1.5 sm:col-span-3">
                <label>Позиции комплекта из реестра
                  <select className={inputClass} value="" disabled={registry.length === 0}
                    onChange={(event) => {
                      const id = Number(event.currentTarget.value);
                      if (id) updateTool(index, item, {
                        registry_item_ids: [...(tool.registry_item_ids ?? []), id],
                      });
                    }}>
                    <option value="">Добавить позицию</option>
                    {registry.filter((entry) => !tool.registry_item_ids?.includes(entry.id)).map((entry) => (
                      <option key={entry.id} value={entry.id}>{entry.designation} · {entry.name}</option>
                    ))}
                  </select>
                </label>
                {tool.registry_item_ids?.map((id) => (
                  <div key={id} className="flex flex-wrap items-center justify-between gap-2">
                    <span>{registry.find((entry) => entry.id === id)?.designation ?? `Позиция №${id}`}</span>
                    <Button type="button" size="sm" variant="ghost" onClick={() => updateTool(index, item, {
                      registry_item_ids: tool.registry_item_ids?.filter((value) => value !== id),
                    })}>Убрать из комплекта</Button>
                  </div>
                ))}
              </div>
              {TOOL_FIELDS[row.process].map(([field, label]) => (
                <NumericField key={field} label={label} value={tool[field]}
                  min={field === "corner_radius_mm" ? 0 : undefined}
                  max={field === "gear_pressure_angle_deg" ? 59.9 : undefined}
                  onChange={(value) => updateTool(index, item, { [field]: value })} />
              ))}
              {row.process === "turning" && (
                <details className="space-y-2 sm:col-span-3">
                  <summary className="cursor-pointer font-medium">Диапазоны режима резания</summary>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                    {CUTTING_LIMIT_FIELDS.map(([field, label]) => {
                      const range = tool.turning_limits?.[field];
                      return (
                        <fieldset key={field} className="space-y-1.5 rounded border p-2">
                          <legend className="px-1">{label}</legend>
                          {(["minimum", "maximum"] as const).map((bound) => (
                            <NumericField key={bound} label={bound === "minimum" ? "Минимум" : "Максимум"}
                              min={0} max={null} value={range?.[bound]}
                              onChange={(value) => updateTool(index, item, {
                                turning_limits: { ...tool.turning_limits, [field]: { ...range, [bound]: value } },
                              })} />
                          ))}
                        </fieldset>
                      );
                    })}
                  </div>
                </details>
              )}
              <Button type="button" size="sm" variant="outline"
                onClick={() => update(index, { tools: row.tools.filter((_, i) => i !== item) })}>
                Удалить инструмент
              </Button>
            </div>
          ))}
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" variant="outline" disabled={row.tools.length >= 100}
              onClick={() => update(index, { tools: [...row.tools, { name: "" }] })}>Добавить инструмент</Button>
            <Button type="button" size="sm" variant="outline"
              onClick={() => setRows((old) => old.filter((_, i) => i !== index))}>Удалить паспорт</Button>
          </div>
        </fieldset>
      ))}
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" disabled={busy || rows.length >= 40}
          onClick={() => setRows((old) => [...old, { process: "turning", workholding: "", tools: [] }])}>
          Добавить паспорт
        </Button>
        <Button type="submit" size="sm" disabled={busy}>Сохранить паспорта</Button>
        {feedback && <p role="status" className="self-center">{feedback}</p>}
        {registryError && <p role="status" className="self-center">{registryError}</p>}
      </div>
    </form>
  );
}

export function RouteEquipmentSection({ centers, isAdmin, token, onSave }: {
  centers: WorkCenterRow[];
  isAdmin: boolean;
  token: string | null;
  onSave: (centerId: number, capabilities: RouteCapability[]) => Promise<void>;
}) {
  const [centerId, setCenterId] = useState<number | null>(null);
  const selected = centers.find((center) => center.id === centerId);

  return (
    <details className="mt-4 space-y-3 rounded border p-3 text-sm">
      <summary className="cursor-pointer font-medium">Паспорта применимости для техмаршрута</summary>
      <label className="block text-xs">Рабочий центр
        <select className={inputClass} value={selected?.id ?? ""}
          onChange={(event) => setCenterId(Number(event.currentTarget.value) || null)}>
          <option value="">Выбрать станок</option>
          {centers.map((center) => (
            <option key={center.id} value={center.id}>
              {center.name} ({center.code}) · {center.route_capabilities?.length ?? 0} паспортов
            </option>
          ))}
        </select>
      </label>
      {selected && (isAdmin && token ? <CapabilityEditor key={selected.id} center={selected} token={token} onSave={onSave} /> :
        <ul className="text-xs">
          {selected.route_capabilities?.map((capability, index) => (
            <li key={index}>{PROCESSES[capability.process]} · {capability.workholding} · {capability.tools.map((tool) => tool.name).join(", ")}</li>
          ))}
        </ul>
      )}
    </details>
  );
}
