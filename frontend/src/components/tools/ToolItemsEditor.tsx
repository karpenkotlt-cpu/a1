"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import { formatMoney } from "@/lib/quote-format";
import type { ToolBasket, ToolItem } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

export function ToolItemsEditor({ basket, title, canEdit, onSave }: {
  basket: ToolBasket;
  title: string;
  canEdit: boolean;
  onSave: (basket: ToolBasket) => void;
}) {
  const token = useAuthStore((state) => state.token);
  const [items, setItems] = useState(basket.items ?? []);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function updateItem(id: string, changes: Partial<ToolItem>) {
    setItems((current) => current.map((item) => item.id === id ? { ...item, ...changes } : item));
  }

  function addItem() {
    const item: ToolItem = {
      id: crypto.randomUUID(),
      name: "",
      designation: null,
      price: "",
      resource: "",
      resource_unit: "parts",
    };
    setItems((current) => [...current, item]);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit || !token || saving) return;
    const normalized = items.map((item) => ({
      ...item,
      name: item.name.trim(),
      designation: item.designation?.trim() || null,
    }));
    if (normalized.some((item) => !item.name)) {
      setError("Укажите наименование каждой позиции.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const saved = await apiFetch<ToolBasket>(`/tool-baskets/${basket.id}`, token, {
        method: "PATCH",
        body: { items: normalized },
      });
      setItems(saved.items ?? []);
      onSave(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка сохранения позиций");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section id="tool-basket-items" className="space-y-3 rounded-md border bg-white p-4">
      <h2 className="font-semibold">Позиции корзины · {title} · ISO {basket.material_iso_group}</h2>
      {items.length === 0 && <p className="text-sm text-zinc-600">В корзине пока нет отдельных позиций.</p>}
      {canEdit ? (
        <form className="space-y-3 text-sm" onSubmit={save}>
          <p className="text-zinc-600">Укажите цену за единицу и ресурс до поправок корзины.</p>
          <fieldset disabled={saving} className="space-y-3">
            {items.map((item, index) => (
              <div key={item.id} role="group" aria-label={item.name || `Позиция ${index + 1}`}
                className="grid items-end gap-2 rounded border p-2 sm:grid-cols-2 lg:grid-cols-[2fr_2fr_1fr_1fr_1fr_auto]">
                <label>Наименование
                  <Input value={item.name} required maxLength={120}
                    onChange={(event) => updateItem(item.id, { name: event.target.value })} />
                </label>
                <label>Типоразмер
                  <Input value={item.designation ?? ""} maxLength={120}
                    onChange={(event) => updateItem(item.id, { designation: event.target.value })} />
                </label>
                <label>Цена, ₽
                  <Input type="number" min="0" max="9999999999.99" step="0.01" required value={item.price}
                    onChange={(event) => updateItem(item.id, { price: event.target.value })} />
                </label>
                <label>Ресурс
                  <Input type="number" min="0.0001" max="999999.9999" step="0.0001" required value={item.resource}
                    onChange={(event) => updateItem(item.id, { resource: event.target.value })} />
                </label>
                <label>Единица ресурса
                  <select className="block h-9 w-full rounded-md border border-input bg-white px-2"
                    value={item.resource_unit}
                    onChange={(event) => updateItem(item.id, { resource_unit: event.target.value === "parts" ? "parts" : "minutes" })}>
                    <option value="parts">детали</option>
                    <option value="minutes">минуты</option>
                  </select>
                </label>
                <Button variant="outline" type="button" size="sm"
                  aria-label={`Убрать позицию ${item.name || index + 1}`}
                  onClick={() => setItems((current) => current.filter((row) => row.id !== item.id))}>
                  Убрать
                </Button>
              </div>
            ))}
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" type="button" size="sm" onClick={addItem}>Добавить позицию</Button>
              <Button type="submit" size="sm">{saving ? "Сохранение…" : "Сохранить позиции"}</Button>
            </div>
          </fieldset>
          {error && <p role="alert" className="text-red-700">{error}</p>}
        </form>
      ) : items.length > 0 && (
        <ul className="space-y-1 text-sm">
          {items.map((item) => (
            <li key={item.id}>
              {item.name}{item.designation && ` · ${item.designation}`} · {formatMoney(item.price)} ₽
              {" · "}{item.resource} {item.resource_unit === "parts" ? "дет." : "мин"}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
