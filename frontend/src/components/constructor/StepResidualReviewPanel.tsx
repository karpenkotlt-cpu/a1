"use client";

import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type {
  CalculateRequest,
  StepResidualApproval,
  StepResidualReview,
} from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

export function StepResidualReviewPanel({
  review,
  request,
  version,
  residualPct,
}: {
  review: StepResidualReview;
  request: CalculateRequest;
  version: string;
  residualPct: number;
}) {
  const token = useAuthStore((s) => s.token);
  const role = useAuthStore((s) => s.user?.role);
  const [evidence, setEvidence] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputId = useId();
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function confirm() {
    if (!token || busy || !evidence.trim()) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError(null);
    try {
      const approval = await apiFetch<StepResidualApproval>("/calculate/step-residual-approval", token, {
        method: "POST",
        body: { request, expected_calculation_version: version, evidence: evidence.trim() },
        signal: controller.signal,
      });
      const store = useConstructorStore.getState();
      if (!controller.signal.aborted && useAuthStore.getState().token === token
        && store.modelStlId === request.model_stl_id) {
        store.setStepResidualApproval(approval);
      }
    } catch (reason) {
      if (!controller.signal.aborted) {
        setError(reason instanceof Error ? reason.message : "Не удалось подтвердить остаток.");
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const residual = residualPct.toLocaleString("ru-RU", { maximumFractionDigits: 3 });
  const { decision } = review;
  return (
    <section aria-label="Подтверждение остатка" className="space-y-2 rounded-md border p-2 text-xs">
      {decision ? (
        <>
          <p>Остаток {residual}% подтверждён технологом {decision.approved_by_name}.</p>
          <p className="break-words whitespace-pre-wrap">{decision.evidence}</p>
        </>
      ) : (
        <>
          <p>Остаток {residual}% требует подтверждения технолога.</p>
          {role === "TECHNOLOGIST" && (
            <form className="space-y-2" onSubmit={(event) => {
              event.preventDefault();
              void confirm();
            }}>
              <label htmlFor={inputId} className="block font-medium">Обоснование решения</label>
              <textarea
                id={inputId}
                value={evidence}
                onChange={(event) => setEvidence(event.target.value)}
                maxLength={1000}
                rows={2}
                required
                disabled={busy}
                className="w-full rounded-md border bg-background px-2 py-1"
              />
              <Button type="submit" variant="outline" size="sm" disabled={busy || !evidence.trim()}>
                {busy ? "Подтверждение…" : "Подтвердить остаток"}
              </Button>
              {error && <p role="alert" className="text-red-700">{error}</p>}
            </form>
          )}
        </>
      )}
    </section>
  );
}
