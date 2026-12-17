"use client";

import { useEffect, useRef, useState } from "react";

import { DrawingRequirementsForm } from "@/components/constructor/DrawingRequirementsForm";
import { DrawingRequirementsSummary } from "@/components/quotes/DrawingRequirementsSummary";
import { DrawingViewer } from "@/components/quotes/DrawingViewer";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type { DrawingDocument } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

export function DrawingUpload() {
  const token = useAuthStore((state) => state.token);
  const user = useAuthStore((state) => state.user);
  const selection = useConstructorStore((state) => state.drawing);
  const setDrawing = useConstructorStore((state) => state.setDrawing);
  const busy = useConstructorStore((state) => state.drawingUploadPending);
  const setBusy = useConstructorStore((state) => state.setDrawingUploadPending);
  const drawing = selection?.userId === user?.id ? selection?.document : undefined;
  const drawingId = drawing?.id;
  const userId = user?.id;
  const input = useRef<HTMLInputElement>(null);
  const uploadRequest = useRef<AbortController | null>(null);
  const [editing, setEditing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canConfirm = user?.role === "TECHNOLOGIST" || user?.role === "ADMIN";

  useEffect(() => () => uploadRequest.current?.abort(), []);

  useEffect(() => {
    if (!drawingId || !token || userId == null) return;
    const current = useConstructorStore.getState().drawing;
    const controller = new AbortController();
    apiFetch<DrawingDocument>(`/drawings/${drawingId}`, token, { signal: controller.signal })
      .then((document) => {
        if (!controller.signal.aborted && current === useConstructorStore.getState().drawing) {
          setDrawing({ userId, document });
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Не удалось проверить чертёж.");
        }
      });
    return () => controller.abort();
  }, [drawingId, token, userId, setDrawing]);

  async function upload(file: File) {
    if (!token || userId == null || busy) return;
    const data = new FormData();
    data.append("file", file);
    const controller = new AbortController();
    const previous = useConstructorStore.getState().drawing;
    uploadRequest.current = controller;
    setError(null);
    setBusy(true);
    try {
      const document = await apiFetch<DrawingDocument>("/drawings", token, {
        method: "POST", body: data, signal: controller.signal,
      });
      const current = useConstructorStore.getState().drawing;
      if (!controller.signal.aborted && useAuthStore.getState().token === token
          && current?.document.id === previous?.document.id && current?.userId === previous?.userId) {
        setDrawing({ userId, document });
        setEditing(false);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "Не удалось загрузить чертёж.");
      }
    } finally {
      uploadRequest.current = null;
      setBusy(false);
    }
  }

  return (
    <section aria-label="Чертёж детали" className="mb-3 space-y-2 rounded-md border bg-zinc-50/60 p-2.5">
      {drawing && <p className="break-all text-sm font-medium">{drawing.filename}</p>}
      <input ref={input} type="file" accept=".jpg,.jpeg,.png,image/jpeg,image/png" aria-label="Файл чертежа" className="hidden"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void upload(file);
        }} />
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" size="sm" variant="outline" disabled={busy || !token || editing} onClick={() => input.current?.click()}>
          {busy ? "Загрузка…" : drawing ? "Заменить" : "Загрузить чертёж JPG/PNG"}
        </Button>
        {drawing && token && <DrawingViewer drawing={drawing} token={token} />}
        {drawing && (
          <Button type="button" size="xs" variant="ghost" disabled={busy || editing} onClick={() => { setDrawing(null); setError(null); }}>
            Открепить
          </Button>
        )}
      </div>
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
      {drawing && token && userId != null && (
        <details className="space-y-2 text-sm">
          <summary className="cursor-pointer font-medium">Требования чертежа</summary>
          {editing && canConfirm ? (
            <DrawingRequirementsForm key={`${drawing.id}-${drawing.confirmed_requirements?.version}`} drawing={drawing} token={token}
              onClose={() => setEditing(false)} onRead={(document) => {
                const current = useConstructorStore.getState().drawing;
                if (current?.userId === userId && current.document.id === document.id) setDrawing({ userId, document });
              }} />
          ) : (
            <>
              <DrawingRequirementsSummary requirements={drawing.confirmed_requirements} />
              {canConfirm && <Button type="button" size="xs" variant="outline" disabled={busy} onClick={() => setEditing(true)}>Указать требования</Button>}
            </>
          )}
        </details>
      )}
    </section>
  );
}
