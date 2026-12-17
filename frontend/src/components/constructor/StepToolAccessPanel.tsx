"use client";

import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type { StepToolAccessPlan, StepToolAccessReport } from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

export function StepToolAccessAttachment({ modelId }: { modelId: string }) {
  const token = useAuthStore((s) => s.token);
  const plan = useConstructorStore((s) => s.stepToolAccess);
  const setPlan = useConstructorStore((s) => s.setStepToolAccess);
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function attach(file: File) {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      const body: unknown = JSON.parse(await file.text());
      const verified = await apiFetch<StepToolAccessPlan>(`/calculate/step-tool-access/${modelId}`, token, {
        method: "POST",
        body,
      });
      const state = useConstructorStore.getState();
      if (state.modelStlId === modelId && useAuthStore.getState().token === token) {
        setPlan(verified);
        state.setRightTab("breakdown");
        state.setCalculationView("plan");
      }
    } catch (reason) {
      setError(reason instanceof SyntaxError
        ? "Выберите JSON плана проверки доступа."
        : reason instanceof Error ? reason.message : "Не удалось прикрепить план проверки.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-1">
      <input ref={input} type="file" accept=".json,application/json" className="hidden"
        aria-label="JSON плана проверки доступа" onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void attach(file);
        }} />
      {plan && <p>План проверки доступа · сценариев {plan.cases.length}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" disabled={!token || busy}
          onClick={() => input.current?.click()}>
          {busy ? "Сверка ревизии…" : plan ? "Заменить план доступа" : "Прикрепить план доступа (JSON)"}
        </Button>
        {plan && (
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => {
            setPlan(null);
            setError(null);
          }}>
            Открепить план
          </Button>
        )}
      </div>
      {error && <p role="alert" className="text-red-700">{error}</p>}
    </div>
  );
}

const STATUS = {
  clear: "Осевой подвод свободен",
  blocked: "Обнаружена коллизия",
  incomplete: "Проверка не завершена",
};
const COMPONENT = {
  setup: "Закрепление",
  cutter: "Режущая часть",
  shank: "Хвостовик",
  holder: "Оправка",
};
const OBSTACLE = {
  finished_part: "готовая деталь",
  workpiece: "заготовка",
  fixture: "оснастка",
};
const formatVolume = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 6 });

export function StepToolAccessResult({ report }: { report: StepToolAccessReport }) {
  return (
    <section aria-label="Доступ инструмента" className="space-y-2 rounded-md border p-2 text-xs">
      <h3 className="font-semibold">Доступ инструмента</h3>
      {report.detail && <p>{report.detail}</p>}
      {report.cases.map((check) => (
        <details key={check.name} open={check.status !== "clear"}>
          <summary className="cursor-pointer">
            {check.setup_id} / {check.operation_id} · {check.name} · {STATUS[check.status]}
          </summary>
          {check.detail && <p className="break-words">{check.detail}</p>}
          {check.collisions.length > 0 && (
            <ul className="list-disc space-y-1 pl-4">
              {check.collisions.map((hit) => (
                <li key={JSON.stringify([hit.component, hit.obstacle, hit.fixture_id])}>
                  {COMPONENT[hit.component]} · {OBSTACLE[hit.obstacle]}
                  {hit.fixture_id && ` «${hit.fixture_id}»`}
                  {" · "}{formatVolume.format(hit.intersection_mm3)} мм³
                </li>
              ))}
            </ul>
          )}
        </details>
      ))}
    </section>
  );
}
