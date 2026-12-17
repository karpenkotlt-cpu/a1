"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { DrawingViewer } from "@/components/quotes/DrawingViewer";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import type { DrawingDocument, DrawingOcrSource, DrawingRecognition, DrawingRequirement } from "@/lib/types";

const dimensions = [
  ["nominal_mm", "Размер, мм"],
  ["lower_deviation_mm", "Нижнее откл., мм"],
  ["upper_deviation_mm", "Верхнее откл., мм"],
  ["roughness_ra", "Ra, мкм"],
] as const;

const emptyZone: DrawingRequirement = {
  zone: "", nominal_mm: null, lower_deviation_mm: null, upper_deviation_mm: null,
  roughness_ra: null, hardness: null, note: null,
};
const inputClass = "block w-full rounded border bg-white px-1.5 py-1";
const maxZones = 50;

function sameSource(left: DrawingOcrSource | null | undefined, right: DrawingOcrSource) {
  return left?.text === right.text &&
    left.box.left === right.box.left && left.box.top === right.box.top &&
    left.box.right === right.box.right && left.box.bottom === right.box.bottom;
}

export function DrawingRequirementsForm({ drawing, token, onRead, onClose }: {
  drawing: DrawingDocument;
  token: string;
  onRead: (document: DrawingDocument) => void;
  onClose: () => void;
}) {
  const [zones, setZones] = useState(() => drawing.confirmed_requirements?.zones ?? []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [recognition, setRecognition] = useState<DrawingRecognition | null>(null);
  const [recognitionError, setRecognitionError] = useState<string | null>(null);
  const [recognizing, setRecognizing] = useState(false);
  const recognitionRequest = useRef<AbortController | null>(null);

  useEffect(() => () => recognitionRequest.current?.abort(), []);

  async function recognize() {
    if (recognitionRequest.current) return;
    const controller = new AbortController();
    recognitionRequest.current = controller;
    setRecognitionError(null);
    setRecognizing(true);
    try {
      const result = await apiFetch<DrawingRecognition>(`/drawings/${drawing.id}/recognize`, token, {
        method: "POST", signal: controller.signal,
      });
      if (!controller.signal.aborted) setRecognition(result);
    } catch (err) {
      if (!controller.signal.aborted) {
        setRecognitionError(err instanceof Error ? err.message : "Не удалось распознать требования.");
      }
    } finally {
      recognitionRequest.current = null;
      if (!controller.signal.aborted) setRecognizing(false);
    }
  }

  function edit(index: number, patch: Partial<DrawingRequirement>) {
    setZones((items) => items.map((zone, i) => i === index ? { ...zone, ...patch } : zone));
  }

  async function reload() {
    setBusy(true);
    try {
      onRead(await apiFetch<DrawingDocument>(`/drawings/${drawing.id}`, token));
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось обновить требования.");
    } finally {
      setBusy(false);
    }
  }

  async function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || stale) return;
    const cleanZones = zones.map((zone) => ({
      ...zone, zone: zone.zone.trim(), hardness: zone.hardness?.trim() || null, note: zone.note?.trim() || null,
    }));
    for (const zone of cleanZones) {
      const { nominal_mm, lower_deviation_mm, upper_deviation_mm, roughness_ra, hardness, note } = zone;
      if (!zone.zone || [nominal_mm, lower_deviation_mm, upper_deviation_mm, roughness_ra, hardness, note].every((value) => value == null)) {
        setError("Укажите название зоны и хотя бы одно требование.");
        return;
      }
      if (lower_deviation_mm != null && upper_deviation_mm != null && Number(lower_deviation_mm) > Number(upper_deviation_mm)) {
        setError(`Проверьте порядок отклонений в зоне «${zone.zone}».`);
        return;
      }
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await apiFetch<DrawingDocument>(`/drawings/${drawing.id}/requirements`, token, {
        method: "PATCH",
        body: { zones: cleanZones, expected_version: drawing.confirmed_requirements?.version ?? null },
      });
      onRead(updated);
      onClose();
    } catch (err) {
      setStale(err instanceof ApiError && err.status === 409);
      setError(err instanceof Error ? err.message : "Не удалось подтвердить требования.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="space-y-2 text-xs" onSubmit={(event) => void confirm(event)}>
      <fieldset className="space-y-2" disabled={busy || stale}>
        <div className="space-y-2">
          <Button type="button" size="xs" variant="outline" disabled={recognizing} onClick={() => void recognize()}>
            {recognizing ? "Распознаём…" : "Распознать требования"}
          </Button>
          {recognitionError && <p role="alert" className="text-red-700">{recognitionError}</p>}
          {recognition?.zones.length === 0 && (
            <p role="status" className="text-zinc-600">Обозначения не распознаны. Требования можно ввести вручную.</p>
          )}
          {recognition && recognition.zones.length > 0 && (
            <div className="space-y-2 rounded border bg-white p-2">
              <p className="text-zinc-700">Сверьте распознанные значения с чертежом. Добавленные зоны можно исправить перед подтверждением.</p>
              <ul className="space-y-2">
                {recognition.zones.map((zone, index) => {
                  const source = zone.source;
                  if (!source) return null;
                  const added = zones.some((item) => sameSource(item.source, source));
                  return (
                    <li key={index} className="flex flex-wrap items-center gap-2 border-b pb-2 last:border-b-0">
                      <span className="min-w-0 flex-1 break-words font-medium">{source.text}</span>
                      <DrawingViewer drawing={drawing} token={token} marks={[source]} triggerLabel="Показать область" />
                      <Button type="button" size="xs" variant="outline" disabled={added || zones.length >= maxZones}
                        onClick={() => setZones((items) => [...items, zone])}>
                        {added ? "Добавлено" : "Добавить"}
                      </Button>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </div>
        {zones.map((zone, index) => (
          <div key={index} className="space-y-2 rounded border p-2">
            {zone.source && <p className="break-words text-zinc-600">Распознано «{zone.source.text}»</p>}
            <label className="block">Зона
              <input className={inputClass} value={zone.zone} required maxLength={120}
                onChange={(event) => edit(index, { zone: event.target.value })} />
            </label>
            <div className="grid grid-cols-2 gap-2">
              {dimensions.map(([field, label]) => (
                <label key={field}>{label}
                  <input className={inputClass} type="number" step="0.0001"
                    min={field === "nominal_mm" || field === "roughness_ra" ? 0.0001 : undefined}
                    value={zone[field] ?? ""} onChange={(event) => edit(index, { [field]: event.target.value || null })} />
                </label>
              ))}
            </div>
            <label className="block">Твёрдость
              <input className={inputClass} maxLength={80} value={zone.hardness ?? ""}
                onChange={(event) => edit(index, { hardness: event.target.value || null })} />
            </label>
            <label className="block">Примечание
              <textarea className={inputClass} maxLength={500} value={zone.note ?? ""}
                onChange={(event) => edit(index, { note: event.target.value || null })} />
            </label>
            <Button type="button" size="xs" variant="ghost" onClick={() => setZones((items) => items.filter((_, i) => i !== index))}>
              Убрать зону
            </Button>
          </div>
        ))}
        <Button type="button" size="xs" variant="outline" disabled={zones.length >= maxZones} onClick={() => setZones((items) => [...items, emptyZone])}>
          Добавить зону
        </Button>
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex flex-wrap gap-2">
        {stale ? (
          <Button type="button" size="xs" disabled={busy} onClick={() => void reload()}>Загрузить актуальные требования</Button>
        ) : (
          <Button type="submit" size="xs" disabled={busy || (!zones.length && !drawing.confirmed_requirements)}>
            {busy ? "Подтверждаем…" : "Подтвердить требования"}
          </Button>
        )}
        <Button type="button" size="xs" variant="ghost" onClick={onClose} disabled={busy}>Отмена</Button>
      </div>
    </form>
  );
}
