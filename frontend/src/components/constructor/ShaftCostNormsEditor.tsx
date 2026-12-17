"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type { PlanStep, SteppedShaftReport } from "@/lib/constructor-types";
import { CUTTING_MODE_FIELDS, type CuttingModeField, type TurningCuttingMode } from "@/lib/cutting-mode";
import { formatMoney } from "@/lib/quote-format";
import type { SeparateCostReport, ShaftCostNorms } from "@/lib/separate-cost";
import { TIME_SOURCE_LABELS, type TimeSource, type TrajectoryTiming } from "@/lib/time-norms";
import { TOOL_REGISTRY_CODE, TOOL_RESOURCE_LABELS, type ToolRegistryItem } from "@/lib/tool-registry";
import type { ToolBasket } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

interface NormDraft {
  minutes: string;
  operator: string;
  basket: string;
  method: "basket" | "items" | "zero";
  items: Record<string, string>;
  cuttingMode: CuttingModeDraft | null;
  timeSourceKind: TimeSource["kind"] | "";
  timeReference: string;
  trajectory: string;
}

type CuttingModeDraft = Record<CuttingModeField, string> & {
  tool_name: string;
  source: string;
  working_diameter_mm: string;
};

function turningTools(step: PlanStep | undefined): string[] {
  if (!step || !["facing", "turning_rough", "turning_finish"].includes(step.operation_code)) return [];
  return step.assigned_resource?.tools ?? [];
}

function modeDraft(mode?: TurningCuttingMode): CuttingModeDraft {
  return {
    tool_name: mode?.tool_name ?? "",
    cutting_speed_m_min: mode ? String(mode.cutting_speed_m_min) : "",
    spindle_rpm: mode ? String(mode.spindle_rpm) : "",
    feed_mm_per_rev: mode ? String(mode.feed_mm_per_rev) : "",
    depth_of_cut_mm: mode ? String(mode.depth_of_cut_mm) : "",
    working_diameter_mm: mode?.working_diameter_mm == null ? "" : String(mode.working_diameter_mm),
    source: mode?.source ?? "",
  };
}

function CuttingModeFields({ value, tools, issues, onChange }: {
  value: CuttingModeDraft;
  tools: string[];
  issues: string[];
  onChange: (value: CuttingModeDraft | null) => void;
}) {
  return (
    <fieldset className="space-y-2 rounded border p-2">
      <legend className="px-1 font-medium">Режим резания</legend>
      <label>Инструмент по паспорту
        <select className="block w-full rounded border bg-white p-1" required value={value.tool_name}
          onChange={(e) => onChange({ ...value, tool_name: e.target.value })}>
          <option value="">Выберите инструмент</option>
          {value.tool_name && !tools.includes(value.tool_name) && (
            <option disabled value={value.tool_name}>{value.tool_name} · недоступен</option>
          )}
          {[...new Set(tools)].map((tool) => <option key={tool} value={tool}>{tool}</option>)}
        </select>
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label>Рабочий диаметр, мм
          <input className="block w-full rounded border p-1" type="number" step="any" min={0} required
            value={value.working_diameter_mm}
            onChange={(e) => onChange({ ...value, working_diameter_mm: e.target.value })} />
        </label>
        {CUTTING_MODE_FIELDS.map(([field, label]) => (
          <label key={field}>{label}
            <input className="block w-full rounded border p-1" type="number" required
              min={field === "spindle_rpm" ? 1 : 0} step={field === "spindle_rpm" ? 1 : "any"}
              value={value[field]} onChange={(e) => onChange({ ...value, [field]: e.target.value })} />
          </label>
        ))}
      </div>
      <label>Основание (техкарта или норматив)
        <input className="block w-full rounded border p-1" maxLength={200} value={value.source}
          onChange={(e) => onChange({ ...value, source: e.target.value })} />
      </label>
      {issues.length > 0 && (
        <ul aria-label="Последняя проверка" className="list-disc space-y-1 pl-4 text-amber-800">
          {issues.map((issue) => <li key={issue}>{issue}</li>)}
        </ul>
      )}
      <Button type="button" variant="outline" size="xs" onClick={() => onChange(null)}>Убрать режим</Button>
    </fieldset>
  );
}

function ShaftNormForm({ report, shaft, materialIsoGroup, onSave, close }: {
  report: SeparateCostReport;
  shaft: SteppedShaftReport;
  materialIsoGroup: string | undefined;
  onSave: () => void;
  close: () => void;
}) {
  const token = useAuthStore((state) => state.token);
  const rows = report.time.filter((row) => row.setup_number != null);
  const routeSteps = new Map(shaft.steps.map((step) => [step.step_id, step]));
  const [draft, setDraft] = useState<NormDraft[]>(() => rows.map((row) => {
    const step = row.step_id == null ? undefined : report.norms?.steps[row.step_id];
    const source = row.is_setup && row.setup_number != null
      ? report.norms?.setups[row.setup_number]?.time_source
      : step?.time_source;
    return {
      minutes: (row.is_setup ? row.minutes_per_batch : row.minutes_per_part) ?? "",
      operator: row.operator_fraction ?? "",
      basket: step?.tool_basket_code ?? "",
      method: step?.tool_items ? "items" : step?.tool_basket_code === null ? "zero" : "basket",
      items: Object.fromEntries((step?.tool_items ?? []).map((use) => [use.item_id, String(use.quantity)])),
      cuttingMode: !row.is_setup && step?.cutting_mode ? modeDraft(step.cutting_mode) : null,
      timeSourceKind: source?.kind ?? "",
      timeReference: source?.reference ?? "",
      trajectory: !row.is_setup && step?.trajectory ? JSON.stringify(step.trajectory, null, 2) : "",
    };
  }));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<ToolBasket[] | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [registry, setRegistry] = useState<ToolRegistryItem[] | null>(null);
  const [registryError, setRegistryError] = useState<string | null>(null);
  const [catalogRequest, setCatalogRequest] = useState(0);
  const baskets = new Map(
    (catalog ?? [])
      .filter((basket) => basket.material_iso_group === materialIsoGroup && basket.diameter_from_mm == null)
      .map((basket) => [basket.operation_group, basket]),
  );
  const namedBaskets = [...baskets.values()].filter((basket) => basket.items?.length);
  const registryItems = (registry ?? []).filter((item) => !item.blocked_reason)
    .map((item) => ({ ...item, id: item.item_id }));

  function itemsFor(code: string) {
    return code === TOOL_REGISTRY_CODE ? registryItems : baskets.get(code)?.items ?? [];
  }

  useEffect(() => {
    if (!token) return;
    const controller = new AbortController();
    void apiFetch<ToolBasket[]>("/tool-baskets", token, { signal: controller.signal }).then(
      setCatalog,
      (err: unknown) => {
        if (!controller.signal.aborted) {
          setCatalogError(err instanceof Error ? err.message : "Ошибка загрузки корзин");
        }
      },
    );
    void apiFetch<ToolRegistryItem[]>("/tool-registry", token, { signal: controller.signal }).then(
      setRegistry,
      (err: unknown) => {
        if (!controller.signal.aborted) {
          setRegistryError(err instanceof Error ? err.message : "Ошибка загрузки реестра");
        }
      },
    );
    return () => controller.abort();
  }, [token, catalogRequest]);

  function setRow(index: number, newValue: Partial<NormDraft>) {
    setDraft((current) => current.map((row, position) =>
      position === index ? { ...row, ...newValue } : row,
    ));
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token || saving) return;
    const body: ShaftCostNorms = { route_key: report.route_key, steps: {}, setups: {} };
    for (const [index, row] of rows.entries()) {
      const form = draft[index];
      if (form.minutes === "" && form.operator === "" && !form.basket && form.method === "basket" && !form.cuttingMode && !form.timeSourceKind) continue;
      if (form.minutes === "" || form.operator === "") {
        setError(`Заполните время и долю оператора для «${row.title}».`);
        return;
      }
      const timeSource = form.timeSourceKind
        ? { kind: form.timeSourceKind, reference: form.timeReference.trim() }
        : undefined;
      if (timeSource && !timeSource.reference) {
        setError(`Укажите основание нормы для «${row.title}».`);
        return;
      }
      if (row.is_setup && row.setup_number != null) {
        body.setups[row.setup_number] = {
          minutes_per_batch: form.minutes, operator_fraction: form.operator, time_source: timeSource,
        };
      } else if (row.step_id != null) {
        const basketCode = form.method === "zero" ? null : form.basket.trim();
        if (basketCode === "") {
          setError(`Укажите корзину для «${row.title}».`);
          return;
        }
        const step: ShaftCostNorms["steps"][string] = {
          minutes_per_part: form.minutes,
          operator_fraction: form.operator,
          tool_basket_code: basketCode,
          time_source: timeSource,
        };
        if (timeSource?.kind === "trajectory") {
          try {
            step.trajectory = JSON.parse(form.trajectory) as TrajectoryTiming;
          } catch {
            setError(`Проверьте JSON с сегментами траектории для «${row.title}».`);
            return;
          }
        }
        if (form.method === "items" && basketCode !== null) {
          const available = itemsFor(basketCode);
          const uses = Object.entries(form.items).map(([item_id, quantity]) => ({ item_id, quantity: Number(quantity) }));
          if (uses.length === 0 || uses.some((use) =>
            !Number.isInteger(use.quantity) || use.quantity < 1 || use.quantity > 10_000
            || !available.some((item) => item.id === use.item_id),
          )) {
            setError(`Выберите позиции корзины и укажите количество для «${row.title}».`);
            return;
          }
          step.tool_items = uses;
        }
        if (form.cuttingMode) {
          const mode = form.cuttingMode;
          const tools = turningTools(routeSteps.get(row.step_id));
          if (!tools.includes(mode.tool_name)) {
            setError(`Выберите инструмент по паспорту для «${row.title}».`);
            return;
          }
          if (CUTTING_MODE_FIELDS.some(([field]) => !(Number(mode[field]) > 0))
            || !(Number(mode.working_diameter_mm) > 0)) {
            setError(`Введите положительные параметры режима для «${row.title}».`);
            return;
          }
          step.cutting_mode = {
            tool_name: mode.tool_name,
            cutting_speed_m_min: Number(mode.cutting_speed_m_min),
            spindle_rpm: Number(mode.spindle_rpm),
            feed_mm_per_rev: Number(mode.feed_mm_per_rev),
            depth_of_cut_mm: Number(mode.depth_of_cut_mm),
            working_diameter_mm: Number(mode.working_diameter_mm),
            source: mode.source.trim() || null,
          };
        }
        body.steps[row.step_id] = step;
      }
    }
    setSaving(true);
    setError(null);
    try {
      await apiFetch("/shaft-cost-norms", token, { method: "POST", body });
      close();
      onSave();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка публикации норм.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-3 rounded-md border bg-white p-2.5 text-xs">
      <h3 className="font-semibold">Нормы времени и режимы резания</h3>
      <fieldset disabled={saving} className="space-y-2">
        {rows.map((row, index) => {
          const form = draft[index];
          const fromRegistry = form.basket === TOOL_REGISTRY_CODE;
          const available = itemsFor(form.basket);
          const sourceLoaded = fromRegistry ? registry !== null : catalog !== null;
          const sourceError = fromRegistry ? registryError : catalogError;
          const unavailable = Object.keys(form.items).some((id) => !available.some((item) => item.id === id));
          const routeStep = row.step_id == null ? undefined : routeSteps.get(row.step_id);
          const tools = turningTools(routeStep);
          return (
            <div key={`${row.step_id}-${row.is_setup}`} role="group" aria-label={row.title}
              className="space-y-1.5 rounded border p-2">
              <p className="font-medium">{row.title}</p>
              <p className="text-zinc-600">{row.center_code ?? "Требуется ресурс"}</p>
              <div className="grid grid-cols-2 gap-2">
                <label>{row.is_setup ? "Тпз, мин/партия" : "Тшт, мин/шт"}
                  <input className="block w-full rounded border p-1" type="number" min={0}
                    step="0.0001" value={form.minutes}
                    onChange={(e) => setRow(index, { minutes: e.target.value })} />
                </label>
                <label>Доля оператора
                  <input className="block w-full rounded border p-1" type="number" min={0}
                    max={1} step="0.0001" value={form.operator}
                    onChange={(e) => setRow(index, { operator: e.target.value })} />
                </label>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <label>Источник времени
                  <select className="block w-full rounded border bg-white p-1" value={form.timeSourceKind}
                    onChange={(e) => setRow(index, { timeSourceKind: e.target.value as NormDraft["timeSourceKind"] })}>
                    <option value="">Публикуемая норма</option>
                    <option value="measurement">{TIME_SOURCE_LABELS.measurement}</option>
                    <option value="published_norm">{TIME_SOURCE_LABELS.published_norm}</option>
                    <option value="manual_confirmation">{TIME_SOURCE_LABELS.manual_confirmation}</option>
                    {!row.is_setup && <option value="trajectory">{TIME_SOURCE_LABELS.trajectory}</option>}
                  </select>
                </label>
                {form.timeSourceKind && (
                  <label>Документ или запись
                    <input className="block w-full rounded border p-1" maxLength={200} required
                      value={form.timeReference} onChange={(e) => setRow(index, { timeReference: e.target.value })} />
                  </label>
                )}
              </div>
              {form.timeSourceKind === "trajectory" && (
                <label>Сегменты траектории в JSON
                  <textarea className="block w-full rounded border p-1 font-mono" rows={4} required
                    value={form.trajectory} onChange={(e) => setRow(index, { trajectory: e.target.value })} />
                </label>
              )}
              {!row.is_setup && (
                <div className="space-y-1.5">
                  <label>Списание инструмента
                    <select className="block w-full rounded border bg-white p-1" value={form.method}
                      onChange={(e) => setRow(index, { method: e.target.value as NormDraft["method"] })}>
                      <option value="basket">Минутная ставка корзины</option>
                      <option value="items">По позициям</option>
                      <option value="zero">Нулевой расход</option>
                    </select>
                  </label>
                  {form.method === "basket" && (
                    <label>Код корзины
                      <input className="block w-full rounded border p-1" type="text" maxLength={50}
                        value={form.basket} onChange={(e) => setRow(index, { basket: e.target.value, items: {} })} />
                    </label>
                  )}
                  {form.method === "items" && (
                    <>
                      <label>Источник инструмента
                        <select className="block w-full rounded border bg-white p-1" value={form.basket}
                          onChange={(e) => setRow(index, { basket: e.target.value, items: {} })}>
                          <option value="">Выберите источник</option>
                          <option value={TOOL_REGISTRY_CODE}>Реестр инструмента и оснастки</option>
                          {form.basket && !fromRegistry && available.length === 0 && (
                            <option value={form.basket} disabled>{form.basket}</option>
                          )}
                          {namedBaskets.map((basket) => (
                            <option key={basket.id} value={basket.operation_group}>{basket.operation_group}</option>
                          ))}
                        </select>
                      </label>
                      {sourceError ? (
                        <div className="space-y-1 text-red-700">
                          <p role="alert">{sourceError}</p>
                          <Button type="button" size="xs" variant="outline" onClick={() => {
                            setCatalogError(null);
                            setRegistryError(null);
                            setCatalogRequest((value) => value + 1);
                          }}>Повторить загрузку</Button>
                        </div>
                      ) : !sourceLoaded ? (
                        <p className="text-zinc-600">Загрузка источников…</p>
                      ) : (form.basket && available.length === 0) && (
                        <p className="text-zinc-600">
                          Проверьте доступность позиций в{" "}
                          <Link href={fromRegistry ? "/tools#tool-registry" : "/tools"} className="text-sky-800 underline underline-offset-2">справочнике инструмента</Link>.
                        </p>
                      )}
                      {sourceLoaded && unavailable && (
                        <Button type="button" size="xs" variant="outline" onClick={() => setRow(index, {
                          items: Object.fromEntries(Object.entries(form.items).filter(([id]) => available.some((item) => item.id === id))),
                        })}>Убрать недоступные позиции</Button>
                      )}
                      {available.map((item) => (
                        <div key={item.id} className="flex flex-wrap items-center justify-between gap-1.5 rounded bg-zinc-50 p-1.5">
                          <label className="flex min-w-0 items-start gap-1.5">
                            <input type="checkbox" className="mt-0.5" checked={item.id in form.items}
                              onChange={(e) => {
                                const items = { ...form.items };
                                if (e.target.checked) items[item.id] = "1";
                                else delete items[item.id];
                                setRow(index, { items });
                              }} />
                            <span>
                              {item.name}{item.designation && ` · ${item.designation}`}
                              <span className="block text-zinc-600">{formatMoney(item.price)} ₽ · {item.resource} {TOOL_RESOURCE_LABELS[item.resource_unit]}</span>
                            </span>
                          </label>
                          {item.id in form.items && (
                            <label>{item.resource_unit === "holes" ? "Отверстий на деталь" : item.resource_unit === "inspections" ? "Проверок на деталь" : "Количество"}
                              <input aria-label={`Количество на переходе · ${item.name}`}
                                className="ml-1 w-16 rounded border p-1" type="number" min={1} max={10_000}
                                step={1} required value={form.items[item.id]}
                                onChange={(e) => setRow(index, { items: { ...form.items, [item.id]: e.target.value } })} />
                            </label>
                          )}
                        </div>
                      ))}
                    </>
                  )}
                </div>
              )}
              {!row.is_setup && (tools.length > 0 || form.cuttingMode) && (
                form.cuttingMode ? (
                  <CuttingModeFields value={form.cuttingMode} tools={tools}
                    issues={routeStep?.cutting_mode_check?.issues ?? []}
                    onChange={(cuttingMode) => setRow(index, { cuttingMode })} />
                ) : (
                  <Button type="button" variant="outline" size="xs"
                    onClick={() => setRow(index, { cuttingMode: modeDraft() })}>Добавить режим резания</Button>
                )
              )}
            </div>
          );
        })}
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button size="xs" type="submit" disabled={saving}>
          {saving ? "Публикация…" : "Опубликовать нормы"}
        </Button>
        <Button size="xs" type="button" variant="outline" disabled={saving} onClick={close}>Отмена</Button>
      </div>
    </form>
  );
}

export function ShaftCostNormsEditor({ report, shaft, materialIsoGroup, onSave }: {
  report: SeparateCostReport;
  shaft: SteppedShaftReport;
  materialIsoGroup: string | undefined;
  onSave: () => void;
}) {
  const role = useAuthStore((state) => state.user?.role);
  const [open, setOpen] = useState(false);
  if (role !== "ADMIN" && role !== "TECHNOLOGIST") {
    return !report.norms && <p className="text-xs text-zinc-600">Нормы времени публикует технолог или администратор.</p>;
  }
  if (report.time.some((line) => line.setup_number != null && line.center_code == null)) {
    return (
      <div className="space-y-1">
        <Button size="xs" variant="outline" type="button" disabled>Настроить нормы времени и режимы</Button>
        <p className="text-xs text-zinc-600">
          Для публикации норм нужен станок на каждом установе. Проверьте{" "}
          <Link href="/rates#work-centers" className="text-sky-800 underline underline-offset-2">паспорта станков</Link>{" "}
          и назначения в маршруте.
        </p>
      </div>
    );
  }
  return open ? <ShaftNormForm report={report} shaft={shaft} materialIsoGroup={materialIsoGroup}
    onSave={onSave} close={() => setOpen(false)} /> : (
    <Button size="xs" variant="outline" type="button" onClick={() => setOpen(true)}>
      Настроить нормы времени и режимы
    </Button>
  );
}
