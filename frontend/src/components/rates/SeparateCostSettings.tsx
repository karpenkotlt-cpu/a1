"use client";

import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import { reportNumber } from "@/lib/quote-format";
import {
  COST_ARTICLE_TITLES,
  type CostArticle,
  type CostPolicy,
  type CostPolicyVersion,
  type PercentArticle,
  type SeparateCostReport,
  type SplitCenterProfile,
} from "@/lib/separate-cost";
import type { WorkCenterRow } from "@/lib/types";

const inputClass = "block w-full rounded-md border bg-white px-2 py-1.5 text-sm";
const overhead: CostArticle[] = ["shop_overhead", "plant_overhead", "commercial"];
const direct = (Object.keys(COST_ARTICLE_TITLES) as CostArticle[])
  .filter((code) => code !== "markup" && !overhead.includes(code));
const bases: { article: PercentArticle; allowed: CostArticle[] }[] = [
  { article: "material_tzr", allowed: ["material_purchase", "scrap_credit"] },
  { article: "additional_labor", allowed: ["labor"] },
  { article: "contributions", allowed: ["labor", "additional_labor"] },
  { article: "shop_overhead", allowed: direct },
  { article: "plant_overhead", allowed: [...direct, "shop_overhead"] },
  { article: "commercial", allowed: [...direct, "shop_overhead", "plant_overhead"] },
];
const floor = [...direct, ...overhead];
const blankRule = () => ({ percent: "", base: [] });
const blankPolicy = (): CostPolicy => ({
  name: "", rounding: "HALF_UP", scrap_recovery: "", energy_tariff_per_kwh: "",
  material_tzr: blankRule(), additional_labor: blankRule(), contributions: blankRule(),
  shop_overhead: blankRule(), plant_overhead: blankRule(), commercial: blankRule(),
  floor_articles: [],
});

function toggle(value: CostArticle[], code: CostArticle) {
  return value.includes(code) ? value.filter((item) => item !== code) : [...value, code];
}

function ArticleChoices({ allowed, value, onChange }: {
  allowed: CostArticle[];
  value: CostArticle[];
  onChange: (value: CostArticle[]) => void;
}) {
  return (
    <div className="grid gap-1 sm:grid-cols-2">
      {allowed.map((code) => (
        <label key={code} className="flex items-center gap-2 text-xs">
          <input type="checkbox" checked={value.includes(code)} onChange={() => onChange(toggle(value, code))} />
          {COST_ARTICLE_TITLES[code]}
        </label>
      ))}
    </div>
  );
}

function PolicyForm({ initial, token, saved, close }: {
  initial: CostPolicy;
  token: string;
  saved: (policy: CostPolicyVersion) => void;
  close: () => void;
}) {
  const [draft, setDraft] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!draft.floor_articles.length || bases.some(({ article }) => !draft[article].base.length)) {
      setError("Выберите базы начислений и состав цены отсечения.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      saved(await apiFetch<CostPolicyVersion>("/cost-policies", token, {
        method: "POST", body: draft,
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка публикации политики.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="space-y-4" onSubmit={submit}>
      <fieldset className="space-y-4" disabled={busy}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label>Название
            <input className={inputClass} required maxLength={150} value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
          </label>
          <label>Округление копеек
            <select className={inputClass} value={draft.rounding}
              onChange={(e) => setDraft({ ...draft, rounding: e.target.value as CostPolicy["rounding"] })}>
              <option value="HALF_UP">Половина вверх</option>
              <option value="HALF_EVEN">Половина к чётному</option>
            </select>
          </label>
          <label>Доля возврата отходов от 0 до 1
            <input type="number" className={inputClass} required min={0} max={1} step="0.0001"
              value={draft.scrap_recovery} onChange={(e) => setDraft({ ...draft, scrap_recovery: e.target.value })} />
          </label>
          <label>Тариф электроэнергии, ₽/кВт·ч
            <input type="number" className={inputClass} required min={0} step="0.0001"
              value={draft.energy_tariff_per_kwh} onChange={(e) => setDraft({ ...draft, energy_tariff_per_kwh: e.target.value })} />
          </label>
        </div>
        <div className="grid gap-3 lg:grid-cols-2">
          {bases.map(({ article, allowed }) => (
            <div key={article} className="space-y-2 rounded border p-3">
              <label className="text-sm font-medium">{COST_ARTICLE_TITLES[article]}, %
                <input type="number" className={inputClass} required min={0} step="0.0001"
                  value={draft[article].percent} onChange={(e) => setDraft({
                    ...draft, [article]: { ...draft[article], percent: e.target.value },
                  })} />
              </label>
              <ArticleChoices allowed={allowed} value={draft[article].base}
                onChange={(value) => setDraft({ ...draft, [article]: { ...draft[article], base: value } })} />
            </div>
          ))}
        </div>
        <fieldset className="space-y-2 rounded border p-3">
          <legend className="text-sm font-medium">Состав цены отсечения</legend>
          <ArticleChoices allowed={floor} value={draft.floor_articles}
            onChange={(value) => setDraft({ ...draft, floor_articles: value })} />
        </fieldset>
      </fieldset>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>Опубликовать версию</Button>
        <Button type="button" size="sm" variant="outline" onClick={close} disabled={busy}>Отмена</Button>
      </div>
    </form>
  );
}

export function CostPoliciesSection({ token, isAdmin }: { token: string; isAdmin: boolean }) {
  const [policies, setPolicies] = useState<CostPolicyVersion[]>([]);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    apiFetch<CostPolicyVersion[]>("/cost-policies", token, { signal: controller.signal })
      .then(setPolicies)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Ошибка загрузки политики.");
      });
    return () => controller.abort();
  }, [token]);
  const { version, ...initial } = { ...blankPolicy(), ...policies[0] };
  return (
    <section className="space-y-3">
      <h2 className="font-semibold">Политика раздельной калькуляции</h2>
      {version != null ? <p className="text-sm">Версия №{version} · {initial.name}</p>
        : <p className="text-sm text-zinc-600">Политики пока не опубликованы.</p>}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {isAdmin && (editing ? (
        <PolicyForm initial={initial} token={token} close={() => setEditing(false)}
          saved={(policy) => { setPolicies((current) => [policy, ...current]); setEditing(false); }} />
      ) : (
        <Button size="sm" variant="outline" onClick={() => setEditing(true)}>Подготовить новую версию</Button>
      ))}
    </section>
  );
}

const profileFields = [
  ["operator_rate_per_hour", "Ставка оператора, ₽/ч"],
  ["depreciation_per_hour", "Амортизация, ₽/ч"],
  ["electric_power_kw", "Электрическая мощность, кВт"],
  ["electric_load_factor", "Коэффициент нагрузки от 0 до 1"],
] as const;

function SplitCenterProfileValues({ profile }: { profile: SplitCenterProfile }) {
  return (
    <dl className="my-1 space-y-0.5">
      {profileFields.map(([field, label]) => (
        <div key={field} className="flex justify-between gap-2">
          <dt>{label}</dt><dd className="tabular-nums">{profile[field] ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function DemoCostPreset({ report }: { report: SeparateCostReport }) {
  const { policy, norms, profiles } = report;
  if (!policy || !norms) return null;

  return (
    <details className="rounded-lg border bg-white p-4">
      <summary className="cursor-pointer font-medium">Тестовые исходные данные</summary>
      <div className="mt-4 space-y-4 text-sm">
        <section className="space-y-2" aria-labelledby="demo-policy">
          <h2 id="demo-policy" className="font-semibold">Политика начислений №{policy.version}</h2>
          <dl className="grid gap-x-4 gap-y-2 sm:grid-cols-2">
            <dt className="text-zinc-600">Тариф энергии, ₽/кВт·ч</dt>
            <dd>{reportNumber(Number(policy.energy_tariff_per_kwh))}</dd>
            <dt className="text-zinc-600">Возврат стружки, %</dt>
            <dd>{reportNumber(Number(policy.scrap_recovery) * 100)}</dd>
            <dt className="text-zinc-600">Округление до копеек</dt>
            <dd>{policy.rounding === "HALF_UP" ? "Половина вверх" : "Половина к чётной цифре"}</dd>
            <dt className="text-zinc-600">Статьи цены отсечения</dt>
            <dd>{policy.floor_articles.map((code) => COST_ARTICLE_TITLES[code]).join(", ")}</dd>
          </dl>
          <Table aria-label="Процентные начисления">
            <TableHeader>
              <TableRow>
                <TableHead>Статья</TableHead>
                <TableHead className="text-right">Ставка, %</TableHead>
                <TableHead>База начисления</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {bases.map(({ article }) => (
                <TableRow key={article}>
                  <TableCell className="whitespace-normal">{COST_ARTICLE_TITLES[article]}</TableCell>
                  <TableCell className="text-right tabular-nums">{reportNumber(Number(policy[article].percent))}</TableCell>
                  <TableCell className="whitespace-normal">{policy[article].base.map((code) => COST_ARTICLE_TITLES[code]).join(", ")}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </section>
        <section aria-labelledby="demo-center-profiles">
          <h2 id="demo-center-profiles" className="mb-2 font-semibold">Профили станков</h2>
          <div className="grid gap-2 sm:grid-cols-2">
            {Object.entries(profiles).map(([code, profile]) => (
              <div key={code} className="rounded border p-2 text-xs">
                <p className="font-medium">{code}</p>
                <SplitCenterProfileValues profile={profile} />
              </div>
            ))}
          </div>
        </section>
        <a href="#report-time" className="inline-block underline underline-offset-2">
          Нормы Тшт и Тпз №{norms.version}
        </a>
      </div>
    </details>
  );
}

export function SplitCenterProfilesSection({ centers, isAdmin, save }: {
  centers: WorkCenterRow[];
  isAdmin: boolean;
  save: (id: number, profile: SplitCenterProfile) => Promise<void>;
}) {
  const [editing, setEditing] = useState<number | null>(null);
  const [profile, setProfile] = useState<SplitCenterProfile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const center = centers.find((row) => row.id === editing);

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!center || !profile || busy) return;
    setError(null);
    setBusy(true);
    try {
      await save(center.id, profile);
      setEditing(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения профиля.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="mt-4 space-y-2 border-t pt-4">
      <h3 className="font-semibold">Раздельные ставки рабочих центров</h3>
      <div className="grid gap-2 sm:grid-cols-2">
        {centers.map((row) => (
          <div key={row.id} className="rounded border p-2 text-xs">
            <p className="font-medium">{row.name}</p>
            {row.split_cost_profile ? (
              <SplitCenterProfileValues profile={row.split_cost_profile} />
            ) : <p className="my-1 text-zinc-500">Раздельные ставки ожидают заполнения.</p>}
            {isAdmin && (
              <Button size="xs" variant="outline" disabled={busy} onClick={() => {
                setEditing(row.id);
                setError(null);
                setProfile(row.split_cost_profile ?? {
                  operator_rate_per_hour: Number(row.operator_rate_per_hour) > 0 ? row.operator_rate_per_hour : null,
                  depreciation_per_hour: null, electric_power_kw: null, electric_load_factor: null,
                });
              }}>Настроить ставки</Button>
            )}
          </div>
        ))}
      </div>
      {center && profile && (
        <form className="space-y-2 rounded border p-3" onSubmit={handleSave}>
          <h4 className="text-sm font-medium">{center.name}</h4>
          <p className="text-xs text-zinc-600">Пустое поле означает пропуск. Введите 0 для нулевого расхода.</p>
          <fieldset className="grid gap-2 sm:grid-cols-2" disabled={busy}>
            {profileFields.map(([field, label]) => (
              <label key={field} className="text-sm">{label}
                <input type="number" className={inputClass} value={profile[field] ?? ""}
                  min={0} max={field === "electric_load_factor" ? 1 : undefined} step="0.0001"
                  onChange={(e) => setProfile({ ...profile, [field]: e.target.value || null })} />
              </label>
            ))}
          </fieldset>
          {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          <div className="flex gap-2">
            <Button size="sm" type="submit" disabled={busy}>Сохранить ставки</Button>
            <Button size="sm" type="button" variant="outline" disabled={busy}
              onClick={() => setEditing(null)}>Отмена</Button>
          </div>
        </form>
      )}
    </section>
  );
}
