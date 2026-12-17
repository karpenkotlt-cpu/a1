"use client";

import { Fragment, useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import { formatMoney } from "@/lib/quote-format";
import { TOOL_RESOURCE_LABELS, type ToolRegistryItem } from "@/lib/tool-registry";

function ToolBudgetForm({ item, token, onSaved, onCancel }: {
  item: ToolRegistryItem;
  token: string;
  onSaved: (item: ToolRegistryItem) => void;
  onCancel: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canRegrind = !item.regrind_notes.startsWith("Нет");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = new FormData(event.currentTarget);
    setSaving(true);
    setError(null);
    try {
      const updated = await apiFetch<ToolRegistryItem>(`/tool-registry/${item.id}/budget`, token, {
        method: "PUT",
        body: {
          price: String(form.get("price")),
          resource: String(form.get("resource")),
          stock_qty: Number(form.get("stock_qty")),
          regrind_count: Number(form.get("regrind_count") ?? 0),
          regrind_price_fraction: String(form.get("regrind_price_fraction") ?? "0"),
        },
      });
      onSaved(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения позиции");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="space-y-2 rounded-md border p-3 whitespace-normal" onSubmit={submit}>
      <fieldset disabled={saving} className="grid gap-2 sm:grid-cols-3">
        <legend className="mb-2 font-medium">Нормативы для {item.designation}</legend>
        <label>Цена за единицу, ₽
          <Input name="price" type="number" min="0" max="9999999999.99" step="0.01" required defaultValue={item.price} />
        </label>
        <label>Базовый ресурс, {TOOL_RESOURCE_LABELS[item.resource_unit]}
          <Input name="resource" type="number" min="0.0001" max="999999.9999" step="0.0001" required defaultValue={item.resource} />
        </label>
        <label>Количество на складе, {item.stock_unit}
          <Input name="stock_qty" type="number" min={0} max={1_000_000} step={1} required defaultValue={item.stock_qty} />
        </label>
        {canRegrind && (
          <>
            <label>Циклов восстановления в расчёте
              <Input name="regrind_count" type="number" min={0} max={30} step={1} required defaultValue={item.regrind_count} />
            </label>
            <label>Стоимость восстановления (доля цены)
              <Input name="regrind_price_fraction" type="number" min={0} max={1} step="0.0001" required defaultValue={item.regrind_price_fraction} />
            </label>
          </>
        )}
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={saving}>{saving ? "Сохранение…" : "Сохранить"}</Button>
        <Button type="button" size="sm" variant="outline" disabled={saving} onClick={onCancel}>Отмена</Button>
      </div>
    </form>
  );
}

export function ToolRegistrySection({ token, isAdmin }: { token: string; isAdmin: boolean }) {
  const [items, setItems] = useState<ToolRegistryItem[] | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void apiFetch<ToolRegistryItem[]>("/tool-registry", token, { signal: controller.signal }).then(
      (rows) => { setItems(rows); setError(null); },
      (err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Ошибка загрузки реестра");
      },
    );
    return () => controller.abort();
  }, [token]);

  return (
    <section id="tool-registry" className="space-y-3 rounded-md border bg-white p-4">
      <h2 className="font-semibold">Реестр инструмента и оснастки</h2>
      <p className="text-sm text-zinc-600">
        В раздельном расчёте выберите реестр в режиме «По позициям». Для стали ISO P сверла из реестра
        подставляются по типу, диаметру и рабочей глубине.
      </p>
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {!items && !error && <p role="status" className="text-sm text-zinc-600">Загрузка реестра…</p>}
      {items && (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Инструмент и оснастка</TableHead>
              <TableHead className="text-right">Цена, ₽</TableHead>
              <TableHead className="text-right">Базовый ресурс</TableHead>
              <TableHead className="text-right">На складе</TableHead>
              {isAdmin && <TableHead className="text-right">Действия</TableHead>}
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.length === 0 && <TableRow><TableCell colSpan={isAdmin ? 5 : 4}>Реестр пуст.</TableCell></TableRow>}
            {items.map((item) => (
              <Fragment key={item.id}>
                <TableRow>
                  <TableCell className="min-w-56 whitespace-normal">
                    <p className="font-medium">{item.designation}</p>
                    <p>{item.name}</p>
                    {item.blocked_reason && <p className="text-xs text-amber-800">{item.blocked_reason}</p>}
                    <details className="mt-1 text-xs text-zinc-600">
                      <summary className="cursor-pointer">Параметры и исходные диапазоны</summary>
                      <p className="mt-1">Позиция {item.id} · {item.category} · {item.application}</p>
                      <p>{item.material} · {item.dimensions}</p>
                      <p>Цена по реестру {item.price_range}</p>
                      <p>Ресурс по реестру {item.resource_range}</p>
                      <p>Перезаточка {item.regrind_notes}</p>
                      <p>{item.compatibility}</p>
                      {item.linked_insert_id && <p>Смены рассчитываются по ресурсу пластины из позиции {item.linked_insert_id}.</p>}
                      {item.max_drill_depth_mm && <p>Глубина для автоматической калькуляции до {item.max_drill_depth_mm} мм.</p>}
                    </details>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{formatMoney(item.price)}</TableCell>
                  <TableCell className="text-right tabular-nums">
                    {Number(item.resource).toLocaleString("ru-RU", { maximumFractionDigits: 4 })} {TOOL_RESOURCE_LABELS[item.resource_unit]}
                    {item.regrind_count > 0 && <p className="text-xs text-zinc-600">Циклов восстановления {item.regrind_count}</p>}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{item.stock_qty} {item.stock_unit}</TableCell>
                  {isAdmin && <TableCell className="text-right">
                    <Button type="button" size="sm" variant="outline" onClick={() => setEditingId(item.id)}>Изменить нормы</Button>
                  </TableCell>}
                </TableRow>
                {isAdmin && editingId === item.id && <TableRow>
                  <TableCell colSpan={5}>
                    <ToolBudgetForm item={item} token={token} onCancel={() => setEditingId(null)} onSaved={(saved) => {
                      setItems((rows) => rows?.map((row) => row.id === saved.id ? saved : row) ?? null);
                      setEditingId((current) => current === saved.id ? null : current);
                    }} />
                  </TableCell>
                </TableRow>}
              </Fragment>
            ))}
          </TableBody>
        </Table>
      )}
    </section>
  );
}
