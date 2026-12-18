import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import type { StockLengthOffer, StockProcurementTerms } from "@/lib/stock-procurement";

export interface RoundAssortmentRow {
  id: number;
  size_mm: string;
  standard: string | null;
  procurement?: StockProcurementTerms | null;
}

type OfferDraft = { key: string; length_mm: string; price: string; supplier_url: string };

const offerDrafts = (offers: StockLengthOffer[] | undefined): OfferDraft[] =>
  (offers ?? []).map((offer, index) => ({
    key: String(index),
    length_mm: offer.length_mm,
    price: offer.price ?? "",
    supplier_url: offer.supplier_url ?? "",
  }));

function OfferFields({ kind, offers, onChange }: {
  kind: "bar" | "piece";
  offers: OfferDraft[];
  onChange: (offers: OfferDraft[]) => void;
}) {
  const isBar = kind === "bar";
  function update(key: string, field: "length_mm" | "price" | "supplier_url", value: string) {
    onChange(offers.map((row) => row.key === key ? { ...row, [field]: value } : row));
  }
  return (
    <fieldset className="space-y-2">
      <legend className="font-medium">{isBar ? "Хлысты" : "Готовые отрезки"}</legend>
      {offers.map((offer) => (
        <div key={offer.key} className="grid items-end gap-2 rounded border p-2 sm:grid-cols-[1fr_1fr_2fr_auto]">
          <label className="grid gap-1">
            {isBar ? "Длина хлыста, мм" : "Длина готового отрезка, мм"}
            <Input type="number" min="0.001" max="999999.999" step="0.001" required value={offer.length_mm}
              onChange={(event) => update(offer.key, "length_mm", event.target.value)} />
          </label>
          <label className="grid gap-1">
            {isBar ? "Цена, ₽/хлыст" : "Цена, ₽/отрезок"}
            <Input type="number" min="0" step="0.01" value={offer.price}
              onChange={(event) => update(offer.key, "price", event.target.value)} />
          </label>
          <label className="grid gap-1">
            Ссылка на предложение
            <Input type="url" value={offer.supplier_url} onChange={(event) => update(offer.key, "supplier_url", event.target.value)} />
          </label>
          <Button type="button" size="sm" variant="ghost" onClick={() => onChange(offers.filter((row) => row.key !== offer.key))}>Убрать</Button>
        </div>
      ))}
      <Button type="button" size="sm" variant="outline" onClick={() => onChange([
        ...offers, { key: crypto.randomUUID(), length_mm: "", price: "", supplier_url: "" },
      ])}>
        {isBar ? "Добавить длину хлыста" : "Добавить готовый отрезок"}
      </Button>
    </fieldset>
  );
}

export function StockProcurementEditor({ path, token, row, onSave, onCancel }: {
  path: string;
  token: string;
  row: RoundAssortmentRow;
  onSave: (row: RoundAssortmentRow) => void;
  onCancel: () => void;
}) {
  const current = row.procurement;
  const [bars, setBars] = useState(() => offerDrafts(current?.bars));
  const [pieces, setPieces] = useState(() => offerDrafts(current?.cut_pieces));
  const [kerf, setKerf] = useState(current?.saw_kerf_mm ?? "4");
  const [clamp, setClamp] = useState(current?.clamp_allowance_mm ?? "");
  const [reusableFrom, setReusableFrom] = useState(current?.reusable_from_mm ?? "");
  const [hasService, setHasService] = useState(Boolean(current?.cutting_service));
  const [servicePrice, setServicePrice] = useState(current?.cutting_service?.price_per_cut ?? "");
  const [serviceUrl, setServiceUrl] = useState(current?.cutting_service?.supplier_url ?? "");
  const [returnsOffcuts, setReturnsOffcuts] = useState(current?.cutting_service?.returns_offcuts ?? false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const offer = ({ length_mm, price, supplier_url }: OfferDraft): StockLengthOffer => ({
      length_mm,
      price: price || null,
      supplier_url: supplier_url.trim() || null,
    });
    const body: StockProcurementTerms = {
      saw_kerf_mm: kerf || "4",
      clamp_allowance_mm: clamp || "0",
      reusable_from_mm: reusableFrom || null,
      bars: bars.map(offer),
      cut_pieces: pieces.map(offer),
      cutting_service: hasService && bars.length ? {
        price_per_cut: servicePrice || null,
        supplier_url: serviceUrl.trim() || null,
        returns_offcuts: returnsOffcuts,
      } : null,
    };
    setBusy(true);
    setError(null);
    try {
      const saved = await apiFetch<RoundAssortmentRow>(`${path}/${row.id}/procurement`, token, { method: "PUT", body });
      onSave(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось сохранить условия закупки.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form aria-label="Условия закупки" onSubmit={(event) => void save(event)} className="space-y-3 rounded-md border p-3 text-xs">
      <h3 className="text-sm font-semibold">Закупка круга Ø{Number(row.size_mm)} мм</h3>
      <fieldset disabled={busy} className="space-y-3">
        <OfferFields kind="bar" offers={bars} onChange={setBars} />
        {bars.length > 0 && (
          <>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="grid gap-1">
                Ширина пропила, мм
                <Input type="number" min="0.001" max="999999.999" step="0.001" required value={kerf} onChange={(event) => setKerf(event.target.value)} />
              </label>
              <label className="grid gap-1">
                Зажим на хлыст, мм
                <Input type="number" min="0" max="999999.999" step="0.001" value={clamp} onChange={(event) => setClamp(event.target.value)} />
              </label>
              <label className="grid gap-1">
                Деловой остаток от, мм
                <Input type="number" min="0.001" max="999999.999" step="0.001" placeholder="Без зачёта" value={reusableFrom} onChange={(event) => setReusableFrom(event.target.value)} />
              </label>
            </div>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={hasService} onChange={(event) => setHasService(event.target.checked)} />
              Резка у поставщика
            </label>
            {hasService && (
              <div className="grid items-end gap-2 sm:grid-cols-[1fr_2fr]">
                <label className="grid gap-1">
                  Цена, ₽/рез
                  <Input type="number" min="0" step="0.01" value={servicePrice} onChange={(event) => setServicePrice(event.target.value)} />
                </label>
                <label className="grid gap-1">
                  Ссылка на услугу резки
                  <Input type="url" value={serviceUrl} onChange={(event) => setServiceUrl(event.target.value)} />
                </label>
                <label className="flex items-center gap-2 sm:col-span-2">
                  <input type="checkbox" checked={returnsOffcuts} onChange={(event) => setReturnsOffcuts(event.target.checked)} />
                  Поставщик возвращает остаток хлыста
                </label>
              </div>
            )}
          </>
        )}
        <OfferFields kind="piece" offers={pieces} onChange={setPieces} />
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>Сохранить условия закупки</Button>
        <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={onCancel}>Отмена</Button>
      </div>
    </form>
  );
}
