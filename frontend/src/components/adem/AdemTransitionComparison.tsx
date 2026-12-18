"use client";

import { useEffect, useState, type FormEvent } from "react";

import { AdemOperationTimeComparison } from "@/components/adem/AdemOperationTimeComparison";
import { apiFetch } from "@/lib/api";
import type { RecognizedRouteFeature } from "@/lib/constructor-types";
import { reportNumber } from "@/lib/quote-format";
import { useAuthStore } from "@/stores/auth";

type MachiningKind = "drilling" | "milling" | "grinding";
type HoleOperation = "drill" | "countersink" | "ream";
type GrindingOperation = "plunge" | "longitudinal";

interface Mode {
  rpm: string;
  feed: string;
  speed: string;
  speed_unit: "m/min" | "m/s";
  feed_mm_per_tooth: string | null;
  feed_mm_per_rev: string | null;
  workpiece_rpm: string | null;
  cross_feed_mm_per_stroke: string | null;
}

interface Comparison {
  package_version: string;
  method: "tabular" | "standard" | "confirmed";
  recommended: Mode;
  accepted: Mode;
  to_min: string;
  project_time_min: string | null;
  delta_min: string | null;
  formula: string;
  depth_mm: string | null;
  work_travel_mm: string | null;
  approach_mm: string | null;
  overrun_mm: string | null;
  power_required_kw: string | null;
  spindle_power_kw: string | null;
  passes: number;
  sources: Record<string, string>;
  corrections: { name: string; value: string; source: string }[];
  notes: string[];
}

interface Options {
  models: string[];
  groups: { id: number; title: string }[];
  standard_available: boolean;
  standard_hole_finishing_available?: boolean;
  standard_longitudinal_grinding_available?: boolean;
}

const numberLabel = (value: string) => reportNumber(Number(value));
const fieldClass = "block w-full rounded border bg-white px-2 py-1";
const grindingConditions = [
  "grindability_group", "hardness_hrc", "tolerance_grade", "roughness_ra_um",
  "inspection_method", "surface_type", "wheel_hardness",
];

function NumberField({ name, label, initial, optional, integer, min }: {
  name: string;
  label: string;
  initial?: number;
  optional?: boolean;
  integer?: boolean;
  min?: number;
}) {
  return (
    <label>
      {label}
      <input className={fieldClass} name={name} type="number" step={integer ? 1 : "any"}
        min={min ?? (integer ? 1 : 0.000001)} defaultValue={initial} required={!optional} />
    </label>
  );
}

function modeLabel(mode: Mode): string {
  const speedUnit = mode.speed_unit === "m/s" ? "м/с" : "м/мин";
  const feed = `${numberLabel(mode.feed)} мм/мин`;
  const feeds = mode.cross_feed_mm_per_stroke == null
    ? feed
    : `продольная ${feed} · поперечная ${numberLabel(mode.cross_feed_mm_per_stroke)} мм/ход`;
  return `${numberLabel(mode.rpm)} об/мин · ${numberLabel(mode.speed)} ${speedUnit} · ${feeds}`;
}

function BlankSurfaceField() {
  return (
    <label>Поверхность заготовки
      <select className={fieldClass} name="standard_blank_surface" defaultValue="" required>
        <option value="" disabled>Выберите состояние</option>
        <option value="clean">Без корки</option>
        <option value="rolled">Прокат</option>
        <option value="forged">Поковка</option>
        <option value="cast">Отливка нормально загрязнённая</option>
        <option value="rough_cast">Отливка сильно загрязнённая</option>
      </select>
    </label>
  );
}

export function AdemTransitionComparison({ feature, kind }: {
  feature: RecognizedRouteFeature;
  kind: MachiningKind;
}) {
  const token = useAuthStore((state) => state.token);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [standardGrinding, setStandardGrinding] = useState(true);
  const [grindingOperation, setGrindingOperation] = useState<GrindingOperation>("plunge");
  const [cuttingMethod, setCuttingMethod] = useState("tabular");
  const [holeOperation, setHoleOperation] = useState<HoleOperation>("drill");
  const [holeType, setHoleType] = useState(feature.through ? "through" : "blind");
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<Options | null>(null);
  const [optionsError, setOptionsError] = useState("");
  const finishing = kind === "drilling" && holeOperation !== "drill";
  const standardCuttingAvailable = finishing
    ? options?.standard_hole_finishing_available === true
    : options?.standard_available === true;
  const standardCutting = cuttingMethod === "standard" && standardCuttingAvailable;
  const grindingStandardAvailable = grindingOperation === "longitudinal"
    ? options?.standard_longitudinal_grinding_available === true
    : options?.standard_available === true;
  const useStandardGrinding = standardGrinding && grindingStandardAvailable;

  useEffect(() => {
    if (!open || !token) return;
    const request = new AbortController();
    void apiFetch<Options>(`/adem90/calc/machining/options?kind=${kind}`, token, {
      signal: request.signal,
    }).then((data) => {
      setOptions(data);
    }).catch((reason: unknown) => {
      if (request.signal.aborted) return;
      setOptionsError(reason instanceof Error ? reason.message : "Справочники ADEM недоступны.");
    });
    return () => request.abort();
  }, [open, kind, token]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !token) return;
    const body: Record<string, unknown> = Object.fromEntries(
      Array.from(new FormData(event.currentTarget).entries()).filter(([, value]) => value !== ""),
    );
    if (kind === "grinding" && useStandardGrinding) {
      body.standard_conditions = Object.fromEntries(grindingConditions.flatMap((name) => {
        const value = body[name];
        delete body[name];
        if (value === undefined) return [];
        return [[name, name === "wheel_hardness" ? value : Number(value)]];
      }));
    } else if (kind !== "grinding" && standardCutting) {
      body.standard_conditions = Object.fromEntries(Object.entries(body).flatMap(([name, value]) => {
        if (!name.startsWith("standard_")) return [];
        delete body[name];
        return [[name.slice("standard_".length), value]];
      }));
    }
    setBusy(true);
    setError("");
    setComparison(null);
    try {
      setComparison(await apiFetch<Comparison>("/adem90/calc/machining", token, {
        method: "POST",
        body: { ...body, kind },
      }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось рассчитать режим ADEM.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="mx-1 my-1 rounded border bg-zinc-50 px-2 py-1 text-[11px]"
      onToggle={(event) => {
        if (event.currentTarget !== event.target) return;
        setOpen(event.currentTarget.open);
        if (!event.currentTarget.open) {
          setOptions(null);
          setOptionsError("");
        }
      }}>
      <summary className="cursor-pointer font-medium text-blue-900">Сравнить режим с ADEM</summary>
      {open && !options && !optionsError && <p role="status">Загрузка справочников ADEM…</p>}
      {optionsError && <p role="alert" className="py-2 text-red-700">{optionsError}</p>}
      {options && <form className="space-y-2 py-2" onSubmit={(event) => void submit(event)}
        onChange={() => { setComparison(null); setError(""); }}>
        <fieldset disabled={busy} className="grid grid-cols-2 gap-2">
          <label>Модель станка по паспорту ADEM
            <select name="machine_model" required className={fieldClass} defaultValue="">
              <option value="" disabled>Выберите станок</option>
              {options.models.map((model) => <option key={model} value={model}>{model}</option>)}
            </select>
          </label>
          <NumberField name="project_time_min" label="Основное время проекта, мин" optional min={0} />
          {kind === "grinding" ? (
            <>
              <label>Переход
                <select className={fieldClass} name="operation" value={grindingOperation}
                  onChange={(event) => setGrindingOperation(event.target.value as GrindingOperation)}>
                  <option value="plunge">Наружное круглое шлифование врезанием</option>
                  <option value="longitudinal">Наружное круглое шлифование с продольной подачей</option>
                </select>
              </label>
              <label>Метод
                <select className={fieldClass} value={useStandardGrinding ? "standard" : "confirmed"}
                  onChange={(event) => setStandardGrinding(event.target.value === "standard")}>
                  {grindingStandardAvailable && <option value="standard">Стандартный ADEM</option>}
                  <option value="confirmed">Подтверждённая подача</option>
                </select>
              </label>
              <NumberField name="part_diameter_mm" label="Диаметр детали, мм" initial={feature.diameter_mm || undefined} />
              {grindingOperation === "longitudinal"
                ? <NumberField key="ground_length_mm" name="ground_length_mm" label="Длина шлифования, мм" />
                : <NumberField key="ground_width_mm" name="ground_width_mm" label="Ширина шлифования, мм" />}
              <NumberField name="radial_stock_mm" label="Радиальный припуск, мм" optional={useStandardGrinding} />
              <NumberField name="wheel_diameter_mm" label="Диаметр круга, мм" />
              <NumberField name="wheel_limit_m_s" label="Предел скорости круга, м/с" />
              <NumberField name="wheel_rpm" label="Обороты круга, об/мин" />
              {useStandardGrinding ? (
                <>
                  {grindingOperation === "longitudinal" && (
                    <NumberField name="wheel_width_mm" label="Ширина круга, мм" />
                  )}
                  <NumberField name="grindability_group" label="Группа шлифуемости ADEM" integer />
                  <NumberField name="hardness_hrc" label="Твёрдость HRC для групп 1 и 2" optional min={0} />
                  <NumberField name="tolerance_grade" label="Квалитет" integer min={5} />
                  <NumberField name="roughness_ra_um" label="Шероховатость Ra, мкм" />
                  <NumberField name="inspection_method" label="Код способа контроля ADEM" integer />
                  {grindingOperation === "longitudinal" ? (
                    <label>Форма поверхности
                      <select name="surface_type" className={fieldClass} defaultValue="1">
                        <option value="1">Цилиндрическая</option>
                        <option value="2">Прерывистая (шлицевая)</option>
                        <option value="3">С галтелью или торцом с одной стороны</option>
                        <option value="4">С галтелью или торцом с двух сторон</option>
                      </select>
                    </label>
                  ) : <NumberField name="surface_type" label="Код формы поверхности ADEM" integer />}
                  <label>Твёрдость круга
                    <input name="wheel_hardness" required className={fieldClass} />
                  </label>
                </>
              ) : grindingOperation === "longitudinal" ? (
                <>
                  <NumberField name="longitudinal_feed_mm_min" label="Продольная подача, мм/мин" />
                  <NumberField name="cross_feed_mm_per_stroke" label="Поперечная подача, мм/ход" />
                </>
              ) : <NumberField name="plunge_feed_mm_min" label="Врезная подача, мм/мин" />}
            </>
          ) : (
            <>
              {kind === "drilling" && (
                <label>Переход
                  <select className={fieldClass} name="operation" value={holeOperation}
                    onChange={(event) => setHoleOperation(event.target.value as HoleOperation)}>
                    <option value="drill">Сверление</option>
                    <option value="countersink">Зенкерование отверстия</option>
                    <option value="ream">Развёртывание</option>
                  </select>
                </label>
              )}
              <label>Метод
                <select className={fieldClass} value={standardCutting ? "standard" : "tabular"}
                  onChange={(event) => setCuttingMethod(event.target.value)}>
                  <option value="tabular">Табличный ADEM</option>
                  {standardCuttingAvailable && (
                    <option value="standard">
                      {kind === "drilling" ? "Стандартный · обработка стали" : "Стандартный · сталь, концевая фреза из быстрореза"}
                    </option>
                  )}
                </select>
              </label>
              {standardCutting ? (
                <>
                  <label>Марка стали
                    <input name="standard_steel_grade" required className={fieldClass} />
                  </label>
                  <NumberField name="standard_strength_mpa" label="Предел прочности, МПа" />
                  <label>Охлаждение
                    <select className={fieldClass} name="standard_coolant" defaultValue="true">
                      <option value="true">С охлаждением</option>
                      <option value="false">Без охлаждения</option>
                    </select>
                  </label>
                </>
              ) : (
                <label>Группа материала ADEM
                  <select name="group_id" required className={fieldClass} defaultValue="">
                    <option value="" disabled>Выберите группу</option>
                    {options.groups.map((group) => (
                      <option key={group.id} value={group.id}>{group.title} · {group.id}</option>
                    ))}
                  </select>
                </label>
              )}
              <label>Марка режущей части
                <input name="tool_material" required className={fieldClass} />
              </label>
              <NumberField name="tool_life_min" label="Стойкость, мин" />
              {!standardCutting && <NumberField name="hardness_hb" label="Твёрдость HB" optional />}
              <NumberField name="diameter_mm" label={finishing ? "Конечный диаметр отверстия, мм" : "Диаметр инструмента, мм"}
                initial={kind === "drilling" ? feature.diameter_mm || undefined : undefined} />
              {kind === "drilling" && standardCutting ? (
                <>
                  {finishing
                    ? <NumberField name="standard_initial_diameter_mm" label="Исходный диаметр отверстия, мм" />
                    : <NumberField name="standard_hardness_hb" label="Твёрдость HB" />}
                  <NumberField name="standard_hole_depth_mm" label="Глубина отверстия, мм"
                    initial={feature.length_mm || undefined} />
                  <label>Тип отверстия
                    <select className={fieldClass} name="standard_hole_type" value={holeType}
                      onChange={(event) => setHoleType(event.target.value)}>
                      <option value="blind">Глухое</option>
                      <option value="through">Сквозное</option>
                    </select>
                  </label>
                  {(holeType === "through" || finishing) && (
                    <NumberField name="standard_point_angle_deg"
                      label={finishing ? "Угол инструмента 2φ, °" : "Угол при вершине, °"}
                      optional={holeType !== "through"} />
                  )}
                  <NumberField name="standard_tolerance_grade" label="Квалитет" integer
                    min={holeOperation === "ream" ? 7 : 5} />
                  {holeOperation === "countersink" && <BlankSurfaceField />}
                  {!finishing && <label>Жёсткость системы СПИД
                    <select className={fieldClass} name="standard_rigidity" defaultValue="" required>
                      <option value="" disabled>Укажите жёсткость</option>
                      <option value="high">Повышенная</option>
                      <option value="normal">Средняя</option>
                      <option value="low">Пониженная</option>
                    </select>
                  </label>}
                  <label>Тип режущей части
                    <select className={fieldClass} name="standard_tool_type">
                      <option value="hss">Быстрорежущая сталь</option>
                      <option value="carbide">Твёрдый сплав</option>
                    </select>
                  </label>
                  {!finishing && <label>Заточка быстрорежущего сверла
                    <select className={fieldClass} name="standard_sharpening">
                      <option value="standard">Двойная с подточенной перемычкой</option>
                      <option value="single">Одинарная</option>
                      <option value="without_web_thinning">Без подточки перемычки</option>
                    </select>
                  </label>}
                </>
              ) : <NumberField name="work_travel_mm" label="Рабочий ход с врезанием и перебегом, мм" />}
              <NumberField name="passes" label="Число одинаковых проходов" integer
                initial={kind === "drilling" ? Math.max(1, feature.hole_count) : 1} />
              {kind === "milling" && (
                <>
                  {standardCutting && <>
                    <label>Обрабатываемая поверхность
                      <select className={fieldClass} name="standard_surface">
                        <option value="plane">Плоскость</option>
                        <option value="slot">Паз на ширину фрезы</option>
                      </select>
                    </label>
                    <BlankSurfaceField />
                  </>}
                  <NumberField name="depth_mm" label="Глубина, мм" />
                  <NumberField name="width_mm" label="Ширина одного прохода, мм" />
                  <NumberField name="teeth" label="Число зубьев" integer />
                  <label>Шпиндель
                    <select className={fieldClass} name="spindle">
                      <option value="">По паспорту</option>
                      <option value="vertical">Вертикальный</option>
                      <option value="horizontal">Горизонтальный</option>
                    </select>
                  </label>
                  <label>Ось подачи
                    <select className={fieldClass} name="feed_axis">
                      <option value="longitudinal">Продольная</option>
                      <option value="cross">Поперечная</option>
                      <option value="vertical">Вертикальная</option>
                    </select>
                  </label>
                </>
              )}
            </>
          )}
        </fieldset>
        <button type="submit" disabled={busy || !token} className="rounded border bg-white px-2 py-1 font-medium">
          {busy ? "Расчёт…" : "Рассчитать"}
        </button>
      </form>}
      {error && <p role="alert" className="pb-2 text-red-700">{error}</p>}
      {comparison && (
        <div className="space-y-1 pb-2 tabular-nums" aria-live="polite">
          {comparison.method !== "confirmed" && <p>Рекомендация ADEM · {modeLabel(comparison.recommended)}</p>}
          <p>Принятый режим · {modeLabel(comparison.accepted)}</p>
          {comparison.accepted.workpiece_rpm && (
            <p>Обороты детали · {numberLabel(comparison.accepted.workpiece_rpm)} об/мин</p>
          )}
          {comparison.depth_mm != null && (
            <p>{kind === "grinding" || finishing ? "Радиальный припуск" : "Глубина резания"} · {numberLabel(comparison.depth_mm)} мм</p>
          )}
          {comparison.passes > 1 && <p>Проходов · {comparison.passes}</p>}
          {comparison.accepted.feed_mm_per_tooth && (
            <p>Подача на зуб · {numberLabel(comparison.accepted.feed_mm_per_tooth)} мм/зуб</p>
          )}
          {kind === "drilling" && comparison.accepted.feed_mm_per_rev && (
            <p>Подача на оборот · {numberLabel(comparison.accepted.feed_mm_per_rev)} мм/об</p>
          )}
          {comparison.work_travel_mm != null && (
            <p>
              Рабочий ход · {numberLabel(comparison.work_travel_mm)} мм
              {comparison.approach_mm != null && ` · врезание ${numberLabel(comparison.approach_mm)} мм`}
              {comparison.overrun_mm != null && ` · перебег ${numberLabel(comparison.overrun_mm)} мм`}
            </p>
          )}
          {comparison.power_required_kw != null && comparison.spindle_power_kw != null && (
            <p>Мощность · требуется {numberLabel(comparison.power_required_kw)} кВт · шпиндель {numberLabel(comparison.spindle_power_kw)} кВт</p>
          )}
          <p>Основное время ADEM · {numberLabel(comparison.to_min)} мин ({comparison.formula})</p>
          {comparison.project_time_min != null && comparison.delta_min != null && (
            <p>Время проекта · {numberLabel(comparison.project_time_min)} мин · Δ {numberLabel(comparison.delta_min)} мин</p>
          )}
          {comparison.notes.map((note) => <p key={note} className="text-amber-900">{note}</p>)}
          <details>
            <summary className="cursor-pointer">Источники · {comparison.package_version}</summary>
            <ul className="space-y-1">
              {Array.from(new Set(Object.values(comparison.sources))).map((source) => <li key={source}>{source}</li>)}
              {comparison.corrections.map((correction) => (
                <li key={correction.name}>{correction.name} × {numberLabel(correction.value)} · {correction.source}</li>
              ))}
            </ul>
          </details>
        </div>
      )}
      {options && <AdemOperationTimeComparison kind={kind} models={options.models} />}
    </details>
  );
}
