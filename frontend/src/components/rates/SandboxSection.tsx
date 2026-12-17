"use client";

import { useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, isServerUnreachable, SERVER_UNREACHABLE_MESSAGE } from "@/lib/api";
import type { CalculationResult } from "@/lib/constructor-types";
import {
  NEEDS_OPERATION,
  SANDBOX_KIND_TITLES,
  SANDBOX_REQUEST,
  type SandboxKind,
  type SandboxOverride,
} from "@/lib/sandbox";
import { deltaTone, formatDelta, moneyDelta, numDelta } from "@/lib/what-if";
import type { DrillingRate, OperationRow, WorkCenterRow } from "@/lib/types";

const KINDS: SandboxKind[] = [
  "Q_ROUGH",
  "S_FINISH",
  "MACHINE_RATE",
  "KIT",
  "DRILL_FEED",
];

/** P4 «Песочница норматива»: пересчёт эталонной детали с подменой одного
 * норматива ДО сохранения в НСИ — «Проверить влияние». Сервер не трогает
 * БД и кеш: override живёт только внутри запроса. */
export function SandboxSection({
  token,
  operations,
  centers,
  drilling,
}: {
  token: string;
  operations: OperationRow[];
  centers: WorkCenterRow[];
  drilling: DrillingRate[];
}) {
  const [kind, setKind] = useState<SandboxKind>("Q_ROUGH");
  const [operationCode, setOperationCode] = useState(
    operations[0]?.code ?? "TURN_CNC_EXT",
  );
  const [drillType, setDrillType] = useState<"CARBIDE" | "HSS">("CARBIDE");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [base, setBase] = useState<CalculationResult | null>(null);
  const [withOverride, setWithOverride] = useState<CalculationResult | null>(
    null,
  );

  const needsOperation = NEEDS_OPERATION.includes(kind);

  /** Текущее значение выбранного норматива из справочника — предзаполнение. */
  const currentValue = useMemo(() => {
    if (kind === "KIT") return "1.0";
    if (kind === "DRILL_FEED") {
      const band = drilling[0];
      if (!band) return "";
      return drillType === "CARBIDE"
        ? band.carbide_feed_mm_min
        : band.hss_feed_mm_min;
    }
    const operation = operations.find((op) => op.code === operationCode);
    if (!operation) return "";
    if (kind === "MACHINE_RATE") {
      const rate = centers
        .filter((c) => c.group_code === operation.work_center_group && c.is_active)
        .map((c) => c.machine_rate_per_min)
        .filter((r): r is string => r !== null)
        .sort((a, b) => parseFloat(a) - parseFloat(b))[0];
      return rate ?? "";
    }
    const rates = operation.rates[0];
    if (!rates) return "";
    return kind === "Q_ROUGH"
      ? rates.q_rough_cm3_min
      : rates.s_finish_dm2_min;
  }, [kind, drillType, drilling, operations, operationCode, centers]);

  const shownValue = value === "" ? currentValue : value;

  async function run() {
    setBusy(true);
    setError(null);
    try {
      const override: SandboxOverride = {
        kind,
        value: shownValue,
        ...(needsOperation ? { operation_code: operationCode } : {}),
        ...(kind === "DRILL_FEED" ? { drill_type: drillType } : {}),
      };
      const [baseResult, overridden] = await Promise.all([
        apiFetch<CalculationResult>("/calculate/25d-feature", token, {
          method: "POST",
          body: SANDBOX_REQUEST,
        }),
        apiFetch<CalculationResult>("/calculate/25d-feature/sandbox", token, {
          method: "POST",
          body: { request: SANDBOX_REQUEST, override },
        }),
      ]);
      setBase(baseResult);
      setWithOverride(overridden);
    } catch (err) {
      setBase(null);
      setWithOverride(null);
      setError(
        isServerUnreachable(err)
          ? SERVER_UNREACHABLE_MESSAGE
          : err instanceof ApiError
            ? err.message
            : "Ошибка песочницы",
      );
    } finally {
      setBusy(false);
    }
  }

  const priceDelta =
    base?.price_per_part != null && withOverride?.price_per_part != null
      ? moneyDelta(
          withOverride.price_per_part,
          base.price_per_part,
        )
      : null;
  const timeDelta =
    base && withOverride
      ? numDelta(withOverride.machine_time_min, base.machine_time_min)
      : null;

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
        <div className="space-y-1">
          <Label className="text-xs text-zinc-500">Норматив</Label>
          <select
            value={kind}
            onChange={(event) => {
              setKind(event.target.value as SandboxKind);
              setValue("");
            }}
            className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
          >
            {KINDS.map((item) => (
              <option key={item} value={item}>
                {SANDBOX_KIND_TITLES[item]}
              </option>
            ))}
          </select>
        </div>
        {needsOperation && (
          <div className="space-y-1">
            <Label className="text-xs text-zinc-500">Операция</Label>
            <select
              value={operationCode}
              onChange={(event) => {
                setOperationCode(event.target.value);
                setValue("");
              }}
              className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
            >
              {operations.length === 0 && (
                <option value={operationCode}>{operationCode}</option>
              )}
              {operations.map((op) => (
                <option key={op.code} value={op.code}>
                  {op.name} ({op.code})
                </option>
              ))}
            </select>
          </div>
        )}
        {kind === "DRILL_FEED" && (
          <div className="space-y-1">
            <Label className="text-xs text-zinc-500">Тип сверла</Label>
            <select
              value={drillType}
              onChange={(event) => {
                setDrillType(event.target.value as "CARBIDE" | "HSS");
                setValue("");
              }}
              className="h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm"
            >
              <option value="CARBIDE">Тв. сплав</option>
              <option value="HSS">Быстрорез (HSS)</option>
            </select>
          </div>
        )}
        <div className="space-y-1">
          <Label className="text-xs text-zinc-500">
            Новое значение{" "}
            {currentValue && (
              <span className="font-normal text-zinc-400">
                (сейчас: {currentValue})
              </span>
            )}
          </Label>
          <Input
            type="number"
            step="0.1"
            min="0.1"
            placeholder={currentValue || "—"}
            value={value}
            onChange={(event) => setValue(event.target.value)}
          />
        </div>
      </div>
      <div className="flex items-center gap-3">
        <Button
          type="button"
          size="sm"
          disabled={busy || !shownValue}
          onClick={() => void run()}
        >
          {busy ? "Расчёт…" : "Проверить влияние"}
        </Button>
        <span className="text-xs text-zinc-400">
          Эталон: втулка Ø160×80, сталь P, партия 20 шт — без сохранения в
          справочник
        </span>
      </div>
      {error && <p className="text-sm text-red-600">{error}</p>}
      {base && withOverride && (
        <div className="space-y-1 rounded-md border bg-zinc-50 p-3 text-sm">
          <div className="flex items-baseline justify-between">
            <span className="text-zinc-500">Цена за деталь</span>
            <span className="tabular-nums">
              {base.price_per_part} ₽ →{" "}
              <b>{withOverride.price_per_part} ₽</b>
              {priceDelta && deltaTone(priceDelta) !== "flat" && (
                <span
                  className={`ml-2 text-xs ${
                    deltaTone(priceDelta) === "up"
                      ? "text-red-600"
                      : "text-emerald-600"
                  }`}
                >
                  Δ {formatDelta(priceDelta, "₽")}
                </span>
              )}
            </span>
          </div>
          <div className="flex items-baseline justify-between">
            <span className="text-zinc-500">Машинное время Tшт</span>
            <span className="tabular-nums">
              {base.machine_time_min} мин →{" "}
              <b>{withOverride.machine_time_min} мин</b>
              {timeDelta && deltaTone(timeDelta) !== "flat" && (
                <span
                  className={`ml-2 text-xs ${
                    deltaTone(timeDelta) === "up"
                      ? "text-red-600"
                      : "text-emerald-600"
                  }`}
                >
                  Δ {formatDelta(timeDelta, "мин")}
                </span>
              )}
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
