"use client";

import Link from "next/link";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch } from "@/lib/api";
import type { CalculateRequest, CalculationResult } from "@/lib/constructor-types";
import { formatMoney } from "@/lib/quote-format";
import type { DrawingDocument } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

export function SaveQuote({
  request,
  result,
  materialId,
  loading,
  onRecalculate,
}: {
  request: CalculateRequest | null;
  result: CalculationResult | null;
  materialId: number | null;
  loading: boolean;
  onRecalculate: () => void;
}) {
  const token = useAuthStore((s) => s.token);
  const userId = useAuthStore((s) => s.user?.id);
  const baseline = useConstructorStore((s) => s.baseline);
  const drawing = useConstructorStore((s) => s.drawing?.userId === userId ? s.drawing?.document : undefined);
  const uploading = useConstructorStore((s) => s.drawingUploadPending);
  const routeDeclarations = useConstructorStore((s) =>
    request?.model_stl_id ? s.modelRouteDeclarations : s.scadRouteDeclarations,
  );
  // Название детали из топ-бара — дефолт имени КП (CAD-Workbench, Э2)
  const partName = useConstructorStore((s) => s.partName);
  const [name, setName] = useState("");
  // Этап 3: управленческие параметры КП для совещания Go/No-Go
  const [targetPrice, setTargetPrice] = useState("");
  const [marginPct, setMarginPct] = useState("25");
  const [saving, setSaving] = useState(false);
  const [savedVersion, setSavedVersion] = useState<string | null>(null);
  const [error, setError] = useState<{ message: string; status?: number } | null>(null);

  const effectiveName = name.trim() !== "" ? name.trim() : partName.trim();
  const version = result?.calculation_version ?? null;
  const draft = result?.price_per_part == null || Boolean(result.missing_normatives?.length);
  const drawingVersion = drawing?.confirmed_requirements?.version ?? null;
  const saveKey = version == null ? null : JSON.stringify([version, drawing?.id, drawingVersion]);
  const saved = saveKey !== null && savedVersion === saveKey;

  async function handleSave() {
    if (!token || !request || !version || loading || uploading || saving || effectiveName === "") return;
    const amount = targetPrice.trim().replace(/\s/g, "").replace(",", ".");
    const margin = marginPct.trim().replace(",", ".") || "0";
    if (amount && !/^\d{1,10}(\.\d{1,2})?$/.test(amount)) {
      setError({ message: "Укажите цену заказчика с точностью до копеек." });
      return;
    }
    if (!/^\d{1,3}(\.\d{1,2})?$/.test(margin) || Number(margin) > 200) {
      setError({ message: "Укажите плановую маржу от 0 до 200%." });
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await apiFetch("/quotes", token, {
        method: "POST",
        // Базовый вариант «что-если» уходит в снапшот КП: печатная форма
        // покажет блок «Сравнение вариантов» по его наличию (P2)
        body: {
          name: effectiveName,
          material_id: materialId,
          request,
          baseline,
          route_declarations: routeDeclarations,
          ...(drawing ? { drawing_id: drawing.id, expected_drawing_requirements_version: drawingVersion } : {}),
          status: draft ? "draft" : "final",
          expected_calculation_version: version,
          target_price_per_unit: amount || null,
          margin_pct: margin,
        },
      });
      setSavedVersion(saveKey);
    } catch (err) {
      setError({
        message: err instanceof Error ? err.message : "Ошибка сохранения",
        status: err instanceof ApiError ? err.status : undefined,
      });
      if (err instanceof ApiError && err.status === 409) {
        onRecalculate();
        if (drawing && userId != null) {
          const latest = await apiFetch<DrawingDocument>(`/drawings/${drawing.id}`, token).catch(() => null);
          const state = useConstructorStore.getState();
          if (latest && state.drawing?.document === drawing && state.drawing.userId === userId) {
            state.setDrawing({ userId, document: latest });
          }
        }
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="space-y-3 p-3">
      <h2 className="font-semibold">Сохранить расчёт</h2>
      <div className="space-y-1">
        <Label className="text-xs text-zinc-500">Название</Label>
        <Input
          placeholder={partName.trim() || "Корпус подшипника, заказ №123"}
          value={name}
          disabled={saving}
          onChange={(event) => {
            setName(event.target.value);
            setSavedVersion(null);
          }}
        />
        {name.trim() === "" && partName.trim() !== "" && (
          <p className="text-[11px] text-zinc-400">
            Будет сохранено как «{partName.trim()}»
          </p>
        )}
      </div>
      <div className="grid grid-cols-2 gap-2">
        <div className="space-y-1">
          <Label className="text-xs text-zinc-500">
            Цена заказчика, ₽/шт
          </Label>
          <Input
            inputMode="decimal"
            placeholder="—"
            value={targetPrice}
            disabled={saving}
            onChange={(event) => {
              setTargetPrice(event.target.value);
              setSavedVersion(null);
            }}
          />
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-zinc-500">Плановая маржа, %</Label>
          <Input
            inputMode="decimal"
            value={marginPct}
            disabled={saving}
            onChange={(event) => {
              setMarginPct(event.target.value);
              setSavedVersion(null);
            }}
          />
        </div>
      </div>
      {result && (
        <p className="text-sm font-medium">
          {result.price_per_part == null
            ? "Цена КП ожидает заполнения нормативов."
            : `${formatMoney(result.price_per_part)} ₽/шт · ${formatMoney(result.batch_total_price)} ₽ за партию`}
        </p>
      )}
      {uploading ? (
        <p role="status" className="text-xs text-zinc-600">Чертёж загружается…</p>
      ) : drawing && (
        <div className="text-xs text-zinc-600">
          <p className="break-all">Чертёж · {drawing.filename}</p>
          {!!drawing.confirmed_requirements?.zones.length && (
            <p>Подтверждённых зон {drawing.confirmed_requirements.zones.length}</p>
          )}
        </div>
      )}
      {draft && (
        <p className="text-xs text-amber-700">
          Для итогового КП заполните недостающие нормативы из сметы.
        </p>
      )}
      {!result && (
        <p className="text-xs text-zinc-500">
          {loading ? "Обновляем расчёт…" : "Для сохранения нужен готовый расчёт."}
        </p>
      )}
      {error && (
        <p role="alert" className="text-xs text-red-600">
          {error.message}
          {error.status === 402 && (
            <> <Link href="/billing" className="underline underline-offset-2">Тарифы и оплата</Link></>
          )}
        </p>
      )}
      {saved ? (
        <p className="text-sm text-green-700">
          {draft ? "Черновик сохранён." : "КП сохранено."}{" "}
          <Link href="/quotes" className="underline">Все расчёты →</Link>
        </p>
      ) : (
        <Button
          type="button"
          className="w-full"
          disabled={!request || !version || effectiveName === "" || loading || uploading || saving}
          onClick={() => void handleSave()}
        >
          {saving ? "Сохранение…" : draft ? "Сохранить черновик" : "Подтвердить цену и сохранить"}
        </Button>
      )}
    </section>
  );
}
