"use client";

import { useEffect, useRef, useState } from "react";

import { RiskLight } from "@/components/constructor/RiskLight";
import { SaveQuote } from "@/components/constructor/SaveQuote";
import { ProjectSections } from "@/components/navigation/ProjectSections";
import { Label } from "@/components/ui/label";
import type {
  BaselineSnapshot,
  CalculateRequest,
  CalculationResult,
} from "@/lib/constructor-types";
import type { Material } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

/** Пресеты быстрой партии (ТЗ CAD-Workbench, Э2). */
const BATCH_PRESETS = [1, 10, 50, 100];

/**
 * Верхняя панель глобального контекста (ТЗ CAD-Workbench, зона 1):
 * название детали, материал, партия, светофор риска и сохранение КП
 * всегда перед глазами — смена любого поля сразу пересчитывает экономику.
 */
export function TopContextBar({
  materials,
  request,
  result,
  baseline,
  loading,
  onRecalculate,
}: {
  materials: Material[];
  request: CalculateRequest | null;
  result: CalculationResult | null;
  baseline: BaselineSnapshot | null;
  loading: boolean;
  onRecalculate: () => void;
}) {
  const user = useAuthStore((s) => s.user);
  const logout = useAuthStore((s) => s.logout);

  const partName = useConstructorStore((s) => s.partName);
  const setPartName = useConstructorStore((s) => s.setPartName);
  const materialId = useConstructorStore((s) => s.materialId);
  const setMaterialId = useConstructorStore((s) => s.setMaterialId);
  const batchSize = useConstructorStore((s) => s.batchSize);
  const setBatchSize = useConstructorStore((s) => s.setBatchSize);

  const [quoteOpen, setQuoteOpen] = useState(false);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  // Клик мимо поповера сохранения КП закрывает его
  useEffect(() => {
    if (!quoteOpen) return;
    const onDown = (event: MouseEvent) => {
      if (!popoverRef.current?.contains(event.target as Node)) {
        setQuoteOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [quoteOpen]);

  return (
    <header className="flex h-14 shrink-0 items-center justify-between gap-4 border-b bg-background px-4">
      <div className="flex min-w-0 items-center gap-3">
        <div className="flex items-center gap-2">
          <Label className="hidden shrink-0 text-xs text-zinc-500 xl:block">
            Деталь
          </Label>
          <input
            value={partName}
            onChange={(event) => setPartName(event.target.value)}
            placeholder="Название детали / чертежа"
            title="Название подставится в сохраняемое КП"
            className="h-9 w-40 rounded-md border border-input bg-transparent px-3 text-sm xl:w-52"
          />
        </div>
        <div className="flex items-center gap-2">
          <Label className="hidden shrink-0 text-xs text-zinc-500 xl:block">
            Материал
          </Label>
          <select
            value={materialId ?? ""}
            onChange={(event) =>
              setMaterialId(
                event.target.value === "" ? null : Number(event.target.value),
              )
            }
            className="h-9 w-40 rounded-md border border-input bg-transparent px-2 text-sm xl:w-48"
          >
            <option value="">— выберите материал —</option>
            {materials.map((m) => (
              <option key={m.id} value={m.id}>
                {m.grade} ({m.iso_group})
              </option>
            ))}
          </select>
        </div>
        <div className="flex items-center gap-1.5">
          <input
            type="number"
            min={1}
            value={batchSize}
            onChange={(event) =>
              setBatchSize(Math.max(1, Number(event.target.value) || 1))
            }
            title="Размер партии, шт"
            className="h-9 w-20 rounded-md border border-input bg-transparent px-2 text-sm"
          />
          <span className="text-xs text-zinc-400">шт</span>
          <div className="hidden items-center gap-1 lg:flex">
            {BATCH_PRESETS.map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => setBatchSize(preset)}
                className={`rounded border px-1.5 py-0.5 text-[11px] ${
                  batchSize === preset
                    ? "border-zinc-900 bg-zinc-900 text-white"
                    : "text-zinc-500 hover:bg-zinc-100"
                }`}
              >
                {preset}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="flex min-w-0 items-center gap-3 text-sm">
        {loading && (
          <span className="animate-pulse text-xs text-zinc-400">
            пересчёт…
          </span>
        )}
        {request && (
          <div className="hidden md:block">
            <RiskLight request={request} result={result} baseline={baseline} />
          </div>
        )}
        <div className="relative" ref={popoverRef}>
          <button
            type="button"
            onClick={() => setQuoteOpen((open) => !open)}
            className={`rounded-md border px-3 py-1.5 text-sm font-medium ${
              quoteOpen
                ? "border-zinc-900 bg-zinc-900 text-white"
                : "hover:bg-zinc-100"
            }`}
          >
            Сохранить КП
          </button>
          {quoteOpen && (
            <div className="absolute right-0 top-11 z-30 w-80 rounded-lg border bg-white p-1 shadow-lg">
              <SaveQuote
                request={request}
                result={result}
                materialId={materialId}
                loading={loading}
                onRecalculate={onRecalculate}
              />
            </div>
          )}
        </div>
        <ProjectSections />
        <div className="hidden flex-col text-[11px] leading-tight text-zinc-400 xl:flex">
          <span className="text-zinc-500">{user?.email}</span>
          <span>{user?.role}</span>
        </div>
        <button
          type="button"
          className="rounded-md border px-3 py-1.5 text-zinc-600 hover:bg-zinc-100"
          onClick={() => logout()}
        >
          Выйти
        </button>
      </div>
    </header>
  );
}
