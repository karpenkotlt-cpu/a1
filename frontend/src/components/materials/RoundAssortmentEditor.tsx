"use client";

import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { StockProcurementEditor, type RoundAssortmentRow } from "@/components/materials/StockProcurementEditor";
import { apiFetch } from "@/lib/api";
import { reportNumber } from "@/lib/quote-format";

const empty = { size_mm: "", standard: "" };

export function RoundAssortmentEditor({ materialId, token, canEdit }: {
  materialId: number;
  token: string;
  canEdit: boolean;
}) {
  const path = `/materials/${materialId}/round-assortment`;
  const [rows, setRows] = useState<RoundAssortmentRow[] | null>(null);
  const [draft, setDraft] = useState(empty);
  const [editing, setEditing] = useState<number | null>(null);
  const [editingProcurement, setEditingProcurement] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const procurementRow = rows?.find((row) => row.id === editingProcurement);

  useEffect(() => {
    const controller = new AbortController();
    apiFetch<RoundAssortmentRow[]>(path, token, { signal: controller.signal })
      .then(setRows)
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Не удалось загрузить сортамент.");
      });
    return () => controller.abort();
  }, [path, token]);

  function clear() {
    setEditing(null);
    setDraft(empty);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const row = await apiFetch<RoundAssortmentRow>(editing == null ? path : `${path}/${editing}`, token, {
        method: editing == null ? "POST" : "PATCH", body: draft,
      });
      setRows((current) => [...(current ?? []).filter((item) => item.id !== row.id), row]
        .sort((a, b) => Number(a.size_mm) - Number(b.size_mm) || a.id - b.id));
      clear();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить позицию.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(rowId: number) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await apiFetch(`${path}/${rowId}`, token, { method: "DELETE" });
      setRows((current) => current?.filter((item) => item.id !== rowId) ?? null);
      if (editing === rowId) clear();
      if (editingProcurement === rowId) setEditingProcurement(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось удалить позицию.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 whitespace-normal rounded-md border bg-white p-3 text-sm" aria-label="Сортамент кругов">
      <h2 className="font-semibold">Круглый прокат</h2>
      {rows == null && !error && <p role="status" className="text-xs text-zinc-600">Загрузка сортамента…</p>}
      {rows?.length === 0 && <p className="text-xs text-zinc-600">Круги для материала пока не указаны.</p>}
      {!!rows?.length && (
        <ul className="grid gap-1 sm:grid-cols-2">
          {rows.map((row) => (
            <li key={row.id} className="flex flex-wrap items-center gap-2 rounded border px-2 py-1.5">
              <span>Ø{reportNumber(Number(row.size_mm))} мм · {row.standard ?? "стандарт не указан"}</span>
              {canEdit && (
                <div className="ml-auto flex gap-1">
                  <Button type="button" size="xs" variant="outline" disabled={busy} onClick={() => {
                    setEditing(row.id);
                    setDraft({ size_mm: row.size_mm, standard: row.standard ?? "" });
                  }}>Изменить круг</Button>
                  <Button type="button" size="xs" variant="outline" disabled={busy}
                    aria-expanded={editingProcurement === row.id} onClick={() => setEditingProcurement((current) => current === row.id ? null : row.id)}>
                    Условия закупки
                  </Button>
                  <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => void remove(row.id)}>Удалить круг</Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
      {canEdit && procurementRow && (
        <StockProcurementEditor key={procurementRow.id} row={procurementRow} path={path} token={token}
          onSave={(saved) => {
            setRows((current) => current?.map((row) => row.id === saved.id ? saved : row) ?? null);
            setEditingProcurement(null);
          }}
          onCancel={() => setEditingProcurement(null)} />
      )}
      {canEdit && rows != null && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => void save(event)}>
          <label className="grid gap-1 text-xs">Диаметр, мм
            <Input type="number" required step="0.001" min="0.001" max="99999.999" disabled={busy} value={draft.size_mm}
              onChange={(event) => setDraft((current) => ({ ...current, size_mm: event.target.value }))} />
          </label>
          <label className="grid gap-1 text-xs">Стандарт проката
            <Input required maxLength={80} disabled={busy} value={draft.standard} onChange={(event) => setDraft((current) => ({ ...current, standard: event.target.value }))} />
          </label>
          <Button type="submit" size="sm" disabled={busy}>{editing == null ? "Добавить круг" : "Сохранить круг"}</Button>
          {editing != null && <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={clear}>Отмена</Button>}
        </form>
      )}
    </section>
  );
}
