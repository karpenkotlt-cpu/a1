"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import type { ManualSetupLink, SetupReference } from "@/lib/constructor-types";
import { useConstructorStore } from "@/stores/constructor";

function draftFor(reference: SetupReference, operationId: string) {
  const manual = reference.manual_links?.find((link) => link.operation_id === operationId);
  const fromCard = reference.geometry_links.find((link) => link.operation_id === operationId);
  return {
    operationId,
    faces: (manual?.step_face_ids ?? fromCard?.step_face_ids ?? []).join(", "),
    evidence: manual?.evidence ?? "",
    status: manual?.status ?? ("candidate" as const),
  };
}

export function SetupReferenceLinkEditor({ reference, firstUnlinked }: {
  reference: SetupReference;
  firstUnlinked?: string;
}) {
  const source = useConstructorStore((s) => s.modelMeta?.recognition?.source);
  const route = useConstructorStore((s) => s.suggestedRoute);
  const selected = useConstructorStore((s) => s.selectedRouteFeature);
  const operations = reference.setups.flatMap((setup) => setup.operations);
  const [draft, setDraft] = useState(() => draftFor(reference, firstUnlinked ?? operations[0]?.id ?? ""));
  const ranges = source?.face_triangle_ranges;
  if (!operations.length || !ranges?.length) return null;

  const known = new Set(ranges.map(([face]) => face));
  const tokens = draft.faces.trim().split(/[\s,;]+/).filter(Boolean);
  const validFaces = tokens.length > 0 && tokens.every((token) => /^\d+$/.test(token) && known.has(Number(token)));
  const faces = [...new Set(tokens.map(Number))].sort((a, b) => a - b);
  const selectedRanges = route?.route_source === "calculation" && route.mesh_sha256 === source?.mesh_sha256
    ? selected?.face_ranges : null;
  const selectedFaces = selectedRanges
    ? ranges.filter(([, first, last]) => selectedRanges.some(([start, end]) => start < last && end > first))
      .map(([face]) => face)
    : [];
  const existing = reference.manual_links?.some((link) => link.operation_id === draft.operationId);

  function apply(link: ManualSetupLink | null) {
    const state = useConstructorStore.getState();
    if (state.setupReference !== reference) return;
    const manual = (reference.manual_links ?? []).filter((item) => item.operation_id !== draft.operationId);
    if (link) manual.push(link);
    state.setSetupReference({ ...reference, manual_links: manual });
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.operationId || !validFaces || !draft.evidence.trim()) return;
    apply({
      operation_id: draft.operationId,
      step_face_ids: faces,
      status: draft.status,
      evidence: draft.evidence.trim(),
    });
  }

  return (
    <details className="rounded border p-2">
      <summary className="cursor-pointer font-medium">Привязать переход карты</summary>
      <form className="space-y-2 pt-2" onSubmit={save}>
        <label className="block space-y-1">
          <span>Переход карты</span>
          <select value={draft.operationId}
            className="block w-full rounded border bg-background px-2 py-1"
            onChange={(event) => setDraft(draftFor(reference, event.target.value))}>
            {operations.map((operation) => (
              <option key={operation.id} value={operation.id}>{operation.id} · {operation.cam_name}</option>
            ))}
          </select>
        </label>
        <label className="block space-y-1">
          <span>Номера граней STEP</span>
          <input value={draft.faces} onChange={(event) => setDraft({ ...draft, faces: event.target.value })}
            className="block w-full rounded border bg-background px-2 py-1"
            placeholder="Номера через запятую" required />
        </label>
        {draft.faces.trim() && !validFaces && (
          <p role="alert" className="text-red-700">Укажите номера граней текущей модели через запятую или пробел.</p>
        )}
        <div className="flex flex-wrap gap-2">
          {!!selectedFaces.length && (
            <Button type="button" size="sm" variant="outline"
              onClick={() => setDraft({ ...draft, faces: selectedFaces.join(", ") })}>
              Взять грани выбранного перехода
            </Button>
          )}
          {validFaces && (
            <Button type="button" size="sm" variant="outline"
              onClick={() => useConstructorStore.getState().setStepReviewSelection(faces)}>
              Подсветить грани
            </Button>
          )}
        </div>
        <label className="block space-y-1">
          <span>Основание привязки</span>
          <input value={draft.evidence} onChange={(event) => setDraft({ ...draft, evidence: event.target.value })}
            className="block w-full rounded border bg-background px-2 py-1"
            placeholder="Лист карты, вид установа или траектория CAM" required maxLength={500} />
        </label>
        <label className="block space-y-1">
          <span>Статус привязки</span>
          <select value={draft.status} className="block w-full rounded border bg-background px-2 py-1"
            onChange={(event) => setDraft({ ...draft, status: event.target.value === "confirmed" ? "confirmed" : "candidate" })}>
            <option value="candidate">Кандидат</option>
            <option value="confirmed">Грани проверены</option>
          </select>
        </label>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" size="sm" disabled={!validFaces || !draft.evidence.trim()}>
            Сохранить привязку
          </Button>
          {existing && (
            <Button type="button" size="sm" variant="ghost" onClick={() => apply(null)}>
              Снять ручную привязку
            </Button>
          )}
        </div>
      </form>
    </details>
  );
}
