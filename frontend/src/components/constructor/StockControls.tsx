"use client";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import type { PlateDimensions } from "@/lib/constructor-types";
import { useConstructorStore } from "@/stores/constructor";

const axes = ["X", "Y", "Z"] as const;
const stockNumber = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 4 });

export function PlateStockDimensions({ partDimensions }: { partDimensions: number[] }) {
  const dimensions = useConstructorStore((s) => s.plateDimensionsMm);
  const applyDimensions = useConstructorStore((s) => s.setPlateDimensionsMm);
  const [draft, setDraft] = useState<[string, string, string] | null>(null);

  const values: PlateDimensions | null = draft && [Number(draft[0]), Number(draft[1]), Number(draft[2])];
  const validSides = values?.every((side) => Number.isFinite(side) && side > 0 && side <= 100_000);
  const smallerAxis = validSides && values
    ? axes.find((_, index) => values[index] < partDimensions[index] - 0.0001)
    : undefined;

  return (
    <div className="space-y-2 border-t border-blue-100 pt-2 text-xs text-zinc-600">
      {dimensions && (
        <p>Плита {dimensions.map((side) => stockNumber.format(side)).join(" × ")} мм по X, Y, Z.</p>
      )}
      {draft ? (
        <>
          <p>Габариты детали {partDimensions.map((side) => stockNumber.format(side)).join(" × ")} мм.</p>
          <div className="grid grid-cols-3 gap-2">
            {axes.map((axis, index) => (
              <label key={axis} className="space-y-1">
                <span>{axis}, мм</span>
                <input
                  type="number"
                  step="any"
                  min={0}
                  max={100_000}
                  value={draft[index]}
                  onChange={(event) => {
                    const next: [string, string, string] = [...draft];
                    next[index] = event.target.value;
                    setDraft(next);
                  }}
                  className="h-8 w-full rounded-md border border-input bg-background px-2"
                />
              </label>
            ))}
          </div>
          {smallerAxis && <p role="alert" className="text-red-700">Заготовка по оси {smallerAxis} меньше детали.</p>}
          <p>Заготовка центрируется по габаритам детали.</p>
          <div className="flex flex-wrap gap-2">
            <Button type="button" size="sm" disabled={!validSides || Boolean(smallerAxis)} onClick={() => {
              if (!values || !validSides || smallerAxis) return;
              applyDimensions(values);
              setDraft(null);
            }}>
              Применить размеры
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setDraft(null)}>
              Отмена
            </Button>
          </div>
        </>
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" variant="outline" onClick={() => setDraft(
            dimensions ? [String(dimensions[0]), String(dimensions[1]), String(dimensions[2])] : ["", "", ""],
          )}>
            {dimensions ? "Изменить размеры" : "Указать размеры плиты"}
          </Button>
          {dimensions && (
            <Button type="button" size="sm" variant="ghost" onClick={() => applyDimensions(null)}>
              По припуску
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

export function StockControls({
  showShape = true,
  showAllowance = true,
}: {
  showShape?: boolean;
  showAllowance?: boolean;
}) {
  const blankShape = useConstructorStore((s) => s.blankShape);
  const setBlankShape = useConstructorStore((s) => s.setBlankShape);
  const allowanceMm = useConstructorStore((s) => s.allowanceMm);
  const setAllowanceMm = useConstructorStore((s) => s.setAllowanceMm);
  return (
    <>
      {showShape && (
        <div className="flex items-center gap-2 text-[11px] text-zinc-600">
          <span className="shrink-0 text-zinc-400">Форма заготовки</span>
          {([
            ["AUTO", "Авто"],
            ["ROUND", "Круг"],
            ["PLATE", "Плита"],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={blankShape === value}
              title={value === "AUTO" ? "По геометрии модели" : undefined}
              onClick={() => setBlankShape(value)}
              className="rounded border px-2 py-0.5 hover:bg-zinc-100 aria-pressed:bg-zinc-100 aria-pressed:font-medium"
            >
              {label}
            </button>
          ))}
        </div>
      )}
      {showAllowance && (
        <label className="flex items-center gap-2 text-xs text-zinc-600">
          Припуск на сторону, мм
          <input
            type="number"
            min={0.5}
            max={20}
            step={0.5}
            value={allowanceMm}
            onChange={(event) => setAllowanceMm(Number(event.target.value) || 3)}
            className="h-8 w-20 rounded-md border border-input bg-transparent px-2"
          />
        </label>
      )}
    </>
  );
}
