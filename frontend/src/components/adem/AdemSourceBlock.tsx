"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import {
  ADEM_FIELD_LABELS,
  ADEM_STATUS_LABELS,
  bindingRows,
  notableDifferences,
  publishedLabel,
} from "@/lib/adem";
import type { AdemCandidate, AdemSource } from "@/lib/types";

interface AdemSourceBlockProps {
  source: AdemSource | null | undefined;
  entity: "material" | "work_center";
  entityId: number;
  /** Токен пользователя с правом привязки; null — только просмотр. */
  token: string | null;
  onChanged?: () => void;
}

const selectClass = "h-9 rounded-md border border-input bg-transparent px-2 text-sm";

function candidateKey(item: AdemCandidate): string {
  return `${item.table_name}:${item.row_key}`;
}

/** Источник карточки НСИ из пакета ADEM90: версия, отличия, привязки, предложения. */
export function AdemSourceBlock({
  source,
  entity,
  entityId,
  token,
  onChanged,
}: AdemSourceBlockProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [choice, setChoice] = useState("");
  const [broad, setBroad] = useState<AdemCandidate[] | null>(null);

  if (!source) {
    return <p className="text-xs text-zinc-500">Нет опубликованной версии пакета ADEM.</p>;
  }

  const offered = (broad ?? source.suggestions).filter((item) => !item.bound);
  const differences = notableDifferences(source);

  async function run(request: () => Promise<unknown>) {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      await request();
      setChoice("");
      setBroad(null);
      onChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось изменить привязку.");
    } finally {
      setBusy(false);
    }
  }

  function confirm() {
    const candidate = offered.find((item) => candidateKey(item) === choice);
    if (!candidate) return;
    void run(() =>
      apiFetch("/adem90/bindings", token, {
        method: "POST",
        body: {
          entity,
          entity_id: entityId,
          source_path: candidate.source_path,
          table_name: candidate.table_name,
          row_key: candidate.row_key,
        },
      }),
    );
  }

  async function showWholeGroup() {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      const items = await apiFetch<AdemCandidate[]>(
        `/adem90/suggestions?entity=work_center&entity_id=${entityId}&broad=true`,
        token,
      );
      setBroad(Array.isArray(items) ? items : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить паспорта ADEM.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 text-xs">
      <p className="text-zinc-600">
        Пакет ADEM {source.package_version} · опубликован {publishedLabel(source)}
      </p>
      {differences.length > 0 && (
        <dl>
          {differences.map((item) => (
            <div key={item.code} className="flex flex-wrap gap-x-2">
              <dt className="text-zinc-500">
                {ADEM_FIELD_LABELS[item.field] ?? item.field}
              </dt>
              <dd className="tabular-nums">
                проект {item.project_value ?? "—"} {item.project_unit ?? ""} · ADEM{" "}
                {item.adem_value ?? "—"} {item.adem_unit ?? ""} ·{" "}
                <span className={item.status === "conflict" ? "text-amber-800" : "text-zinc-600"}>
                  {ADEM_STATUS_LABELS[item.status]}
                </span>
              </dd>
              {item.note && <p className="w-full text-zinc-500">{item.note}</p>}
            </div>
          ))}
        </dl>
      )}
      {source.bindings.map((binding) => (
        <div key={binding.id} className="space-y-1 rounded border p-2">
          <p className="font-medium">
            Привязано: {binding.title}{" "}
            <span className="font-normal text-zinc-500">
              ({binding.table_name} · {binding.row_key})
            </span>
          </p>
          <dl>
            {bindingRows(binding).map(([label, value]) => (
              <div key={label} className="flex gap-2">
                <dt className="text-zinc-500">{label}</dt>
                <dd className="tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          {token && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() =>
                void run(() =>
                  apiFetch(`/adem90/bindings/${binding.id}`, token, { method: "DELETE" }),
                )
              }
            >
              Отвязать
            </Button>
          )}
        </div>
      ))}
      {source.form && <p className="text-zinc-500">Форма паспорта: {source.form.title}</p>}
      {token && offered.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <select
            className={selectClass}
            value={choice}
            aria-label="Запись ADEM для привязки"
            onChange={(event) => setChoice(event.currentTarget.value)}
          >
            <option value="">Выбрать запись ADEM</option>
            {offered.map((item) => (
              <option key={candidateKey(item)} value={candidateKey(item)}>
                {item.title} · {item.table_name} · {item.row_key}
              </option>
            ))}
          </select>
          <Button type="button" size="sm" disabled={busy || !choice} onClick={confirm}>
            Подтвердить привязку
          </Button>
        </div>
      )}
      {token && entity === "work_center" && offered.length === 0 && source.bindings.length === 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-zinc-500">Модель станка в ADEM не найдена.</p>
          <Button type="button" size="sm" variant="outline" disabled={busy} onClick={showWholeGroup}>
            Показать все паспорта группы
          </Button>
        </div>
      )}
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </div>
  );
}
