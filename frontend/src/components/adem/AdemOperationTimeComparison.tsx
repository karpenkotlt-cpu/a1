"use client";

import { useState, type FormEvent } from "react";

import { apiFetch } from "@/lib/api";
import { reportNumber } from "@/lib/quote-format";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

type MachiningKind = "drilling" | "milling" | "grinding";
type NormKind = "installation" | "measurement" | "action" | "setup" | "preparation";

interface Norm {
  row_id: number;
  label: string;
  unit_minutes: string;
}

interface Options {
  machine_size_mm: string;
  machine_size_source: string;
  norms: Partial<Record<NormKind, Norm[]>>;
}

interface TimeResult {
  package_version: string;
  to_min_per_part: string;
  tv_min_per_part: string;
  tv_factor: string;
  operational_min_per_part: string;
  service_and_rest_percent: string;
  service_and_rest_min_per_part: string;
  piece_min_per_part: string;
  setup_min_per_batch: string;
  preparation_min_per_batch: string;
  tpz_min_per_batch: string;
  piece_calculation_min_per_part: string;
  total_min_per_batch: string;
  project_time_min: string | null;
  delta_min_per_part: string | null;
  lines: { label: string; basis: "cycle" | "batch"; minutes: string; source: string }[];
  sources: Record<string, string>;
}

interface Choice extends Norm {
  kind: NormKind;
  count: string;
}

const groups: [NormKind, string][] = [
  ["installation", "Установка и снятие"],
  ["measurement", "Измерение"],
  ["action", "Вспомогательные действия"],
  ["setup", "Наладка"],
  ["preparation", "Организационная подготовка"],
];
const sizeLabels: Record<MachiningKind, string> = {
  drilling: "Максимальный диаметр сверления",
  milling: "Длина стола",
  grinding: "Максимальный диаметр устанавливаемого изделия",
};
const normInputs = [
  "machine_model", "confirmed_machine_size_mm", "simultaneous_parts",
  "part_mass_kg", "measured_length_mm", "lever",
];
const fieldClass = "block w-full rounded border bg-white px-2 py-1";
const format = (value: string) => reportNumber(Number(value));

export function AdemOperationTimeComparison({ kind, models }: {
  kind: MachiningKind;
  models: string[];
}) {
  const token = useAuthStore((state) => state.token);
  const batchSize = useConstructorStore((state) => state.batchSize);
  const [options, setOptions] = useState<Options | null>(null);
  const [choices, setChoices] = useState<Choice[]>([]);
  const [result, setResult] = useState<TimeResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function addChoice(kind: NormKind, norm: Norm) {
    setChoices((current) => [
      ...current.filter((choice) => kind !== "installation" || choice.kind !== kind),
      { ...norm, kind, count: "1" },
    ]);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token || busy) return;
    const form = new FormData(event.currentTarget);
    const get = (name: string) => String(form.get(name) ?? "");
    setBusy(true);
    setError("");
    setResult(null);
    try {
      if (!options) {
        const query = new URLSearchParams({ kind });
        for (const name of normInputs) {
          if (get(name)) query.set(name, get(name));
        }
        setOptions(await apiFetch<Options>(`/adem90/calc/time/options?${query}`, token));
        return;
      }

      const selected = (kind: NormKind) => choices.filter((choice) => choice.kind === kind)
        .map(({ row_id, count }) => ({ row_id, count: Number(count) }));
      const [installation] = selected("installation");
      setResult(await apiFetch<TimeResult>("/adem90/calc/time", token, {
        method: "POST",
        body: {
          kind,
          machine_model: get("machine_model"),
          confirmed_machine_size_mm: get("confirmed_machine_size_mm") || null,
          batch_size: Number(get("batch_size")),
          simultaneous_parts: Number(get("simultaneous_parts")),
          piece_factor: get("piece_factor"),
          operation_cutting_min: get("operation_cutting_min"),
          project_time_min: get("project_time_min") || null,
          installation: installation ? { ...installation, part_mass_kg: get("part_mass_kg") } : null,
          measurements: selected("measurement").map((measurement) => ({
            ...measurement, measured_length_mm: get("measured_length_mm"), lever: get("lever") === "true",
          })),
          actions: selected("action"),
          setup: selected("setup"),
          preparation: selected("preparation"),
        },
      }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось получить нормы ADEM.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="border-t py-1">
      <summary className="cursor-pointer font-medium text-blue-900">Сравнить норму времени операции</summary>
      <form className="space-y-2 py-2" onSubmit={(event) => void submit(event)}
        onChange={(event) => {
          setResult(null);
          setError("");
          if (event.target instanceof HTMLElement && normInputs.includes(event.target.getAttribute("name") ?? "")) {
            setOptions(null);
            setChoices([]);
          }
        }}>
        <fieldset disabled={busy} className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <label>Модель станка
              <select name="machine_model" required defaultValue="" className={fieldClass}>
                <option value="" disabled>Выберите станок</option>
                {models.map((model) => <option key={model}>{model}</option>)}
              </select>
            </label>
            {([
              ["confirmed_machine_size_mm", `${sizeLabels[kind]}, мм (если в паспорте нет)`, undefined, false, false],
              ["operation_cutting_min", "Основное время всех переходов за цикл, мин", undefined, false, true],
              ["project_time_min", "Штучно-калькуляционное время проекта, мин/дет.", undefined, false, false],
              ["batch_size", "Размер партии, шт.", batchSize, true, true],
              ["simultaneous_parts", "Деталей за цикл", 1, true, true],
              ["piece_factor", "Коэффициент штучного времени", 1, false, true],
              ["part_mass_kg", "Масса детали для нормы установки, кг", undefined, false, false],
              ["measured_length_mm", "Длина поверхности для измерения, мм", undefined, false, false],
            ] as const).map(([name, label, initial, integer, required]) => (
              <label key={name}>{label}
                <input name={name} type="number" step={integer ? 1 : "any"} defaultValue={initial}
                  min={integer ? 1 : name === "project_time_min" ? 0 : 0.000001}
                  required={required} className={fieldClass} />
              </label>
            ))}
            <label>Микрометр
              <select name="lever" defaultValue="false" className={fieldClass}>
                <option value="false">Обычный</option>
                <option value="true">Рычажный</option>
              </select>
            </label>
          </div>
          {options && <div className="space-y-2">
            <p>{sizeLabels[kind]} · {format(options.machine_size_mm)} мм · {options.machine_size_source}</p>
            {groups.map(([kind, label]) => {
              const norms = options.norms[kind];
              if (!norms) return null;
              if (!norms.length) return <p key={kind}>{label} · нет подходящих норм</p>;
              const available = norms.filter((norm) => !choices.some(
                (choice) => choice.kind === kind && choice.row_id === norm.row_id,
              ));
              return (
                <div key={kind} className="space-y-1">
                  <label>{label}
                    <select className={fieldClass} value="" disabled={!available.length} onChange={(event) => {
                      const norm = available.find((norm) => norm.row_id === Number(event.target.value));
                      if (norm) addChoice(kind, norm);
                    }}>
                      <option value="" disabled>Выберите строку ADEM</option>
                      {available.map((norm) => <option key={norm.row_id} value={norm.row_id}>
                        {norm.label} · {format(norm.unit_minutes)} мин · код {norm.row_id}
                      </option>)}
                    </select>
                  </label>
                  {choices.filter((choice) => choice.kind === kind).map((choice) => {
                    const match = (item: Choice) => item.kind === kind && item.row_id === choice.row_id;
                    return (
                      <div key={choice.row_id} className="flex items-start gap-2">
                        <span className="grow">{choice.label}</span>
                        <input type="number" min={1} step={1} required value={choice.count}
                          aria-label={`Кратность · ${choice.label}`} className="w-16 rounded border px-1"
                          onChange={(event) => {
                            const count = event.target.value;
                            setChoices((current) => current.map((item) => match(item) ? { ...item, count } : item));
                          }} />
                        <button type="button" className="text-blue-800 underline" onClick={() => {
                          setChoices((current) => current.filter((item) => !match(item)));
                          setResult(null);
                        }}>Убрать</button>
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>}
          <button type="submit" className="rounded border bg-white px-2 py-1 font-medium">
            {busy ? "Загрузка…" : options ? "Рассчитать время" : "Подобрать нормы"}
          </button>
        </fieldset>
      </form>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      {result && (
        <div className="space-y-1 pb-1 tabular-nums" aria-live="polite">
          <p>Основное {format(result.to_min_per_part)} · вспомогательное {format(result.tv_min_per_part)}
            {" "}(коэф. {format(result.tv_factor)})
            {" · "}оперативное {format(result.operational_min_per_part)} мин/дет.</p>
          <p>Обслуживание и отдых {format(result.service_and_rest_min_per_part)}
            {" "}({format(result.service_and_rest_percent)}%)
            {" · "}штучное {format(result.piece_min_per_part)} мин/дет.</p>
          <p>Наладка {format(result.setup_min_per_batch)}
            {" · "}организационная подготовка {format(result.preparation_min_per_batch)} мин/партию</p>
          <p>Подготовительно-заключительное {format(result.tpz_min_per_batch)}
            {" · "}итого {format(result.total_min_per_batch)} мин/партию</p>
          <p className="font-medium">Штучно-калькуляционное · {format(result.piece_calculation_min_per_part)} мин/дет.</p>
          {result.project_time_min != null && result.delta_min_per_part != null && (
            <p>Проект · {format(result.project_time_min)} мин/дет. · Δ {format(result.delta_min_per_part)} мин/дет.</p>
          )}
          <details>
            <summary className="cursor-pointer">Состав нормы и источники · {result.package_version}</summary>
            <ul className="space-y-1">
              {result.lines.map((line) => <li key={line.source}>
                {line.label} · {format(line.minutes)} мин/{line.basis === "batch" ? "партию" : "цикл"} · {line.source}
              </li>)}
              {Array.from(new Set(Object.values(result.sources))).map((source) => <li key={source}>{source}</li>)}
            </ul>
          </details>
        </div>
      )}
    </details>
  );
}
