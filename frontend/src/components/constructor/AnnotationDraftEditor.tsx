"use client";

import { type FormEvent, useEffect, useRef, useState } from "react";

import { downloadBlob } from "@/lib/api";
import {
  addDraftAnchor,
  confirmAnnotationDraft,
  findAnnotationDraft,
  isPilotFeatureKind,
  listDraftFeatures,
  PILOT_DIMENSIONS,
  PILOT_FEATURES,
  readAnnotationFile,
  replaceDraftAnchors,
  reviewAnnotationDraft,
  type AnnotationAnchorCheck,
  type AnnotationFormat,
  type AnnotationModel,
  type PickedAnnotation,
  type PilotAnnotationFile,
} from "@/lib/pilot-annotation";

const fieldClass = "block w-full rounded border bg-background px-2 py-1 text-xs";

export function AnnotationDraftEditor({
  file,
  model,
  pick,
  canReplace,
  onChange,
  onShowAnchor,
  anchorExists,
}: {
  file: PilotAnnotationFile | null;
  model: AnnotationModel;
  pick: PickedAnnotation | null;
  canReplace: boolean;
  onChange: (file: PilotAnnotationFile) => void;
  onShowAnchor: (format: AnnotationFormat, anchor: number) => boolean;
  anchorExists: AnnotationAnchorCheck;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const readSequence = useRef(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);

  useEffect(() => () => { readSequence.current += 1; }, []);

  let binding: ReturnType<typeof findAnnotationDraft> = null;
  let bindingError: string | null = null;
  if (file) {
    try {
      binding = findAnnotationDraft(file, model);
      if (!binding) bindingError = "В файле нет черновика для этой ревизии и позиции модели.";
    } catch (reason) {
      bindingError = reason instanceof Error ? reason.message : "Проверьте манифест.";
    }
  }
  const features = binding ? listDraftFeatures(binding) : [];
  const pairedFeatures = features.filter((feature) => feature.step && feature.stl).length;
  const reviewIssues = binding && reviewOpen ? reviewAnnotationDraft(binding, anchorExists) : [];

  async function load(selected: File) {
    const request = ++readSequence.current;
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const loaded = readAnnotationFile(selected.name, await selected.text());
      if (request === readSequence.current) onChange(loaded);
    } catch (reason) {
      if (request === readSequence.current) {
        setError(reason instanceof SyntaxError ? "Выберите корректный файл JSON."
          : reason instanceof Error ? reason.message : "Не удалось открыть черновик.");
      }
    } finally {
      if (request === readSequence.current) setBusy(false);
    }
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || !pick || !binding) return;
    const fields = new FormData(event.currentTarget);
    const labelId = String(fields.get("label_id") ?? "").trim();
    const kind = String(fields.get("kind") ?? "");
    setError(null);
    setMessage(null);
    try {
      if (!isPilotFeatureKind(kind)) throw new Error("Выберите тип признака.");
      const dimensions = Object.fromEntries(Object.keys(PILOT_DIMENSIONS).flatMap((key) => {
        const value = String(fields.get(key) ?? "").trim();
        return value ? [[key, Number(value.replace(",", "."))]] : [];
      }));
      onChange(addDraftAnchor(file, model, pick, labelId, kind, dimensions));
      setMessage(`Признак «${labelId}» записан в черновик.`);
      event.currentTarget.reset();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось записать опору.");
    }
  }

  function showAnchor(format: AnnotationFormat, anchor: number) {
    setMessage(null);
    setError(onShowAnchor(format, anchor) ? null : "Опора недоступна на текущей сетке.");
  }

  function replace(id: string) {
    if (!file || !canReplace || !pick) return;
    setError(null);
    setMessage(null);
    try {
      onChange(replaceDraftAnchors(file, model, pick, id));
      setMessage(`Опоры признака «${id}» обновлены.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Не удалось заменить опору.");
    }
  }

  function download(annotation: PilotAnnotationFile, suffix: string) {
    const blob = new Blob([JSON.stringify(annotation.parts, null, 2) + "\n"], { type: "application/json" });
    downloadBlob(blob, annotation.filename.replace(/\.json$/i, "") + suffix + ".json");
  }

  function confirm(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || !binding) return;
    const fields = new FormData(event.currentTarget);
    setError(null);
    setMessage(null);
    try {
      const source = String(fields.get("annotation_source") ?? "");
      const confirmed = confirmAnnotationDraft(
        file, model, source, fields.has("review_confirmed"), anchorExists,
      );
      download(confirmed, "-independent");
      setMessage("Подготовлена отдельная копия с независимой разметкой.");
      event.currentTarget.reset();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Проверьте разметку.");
    }
  }

  return (
    <details className="mt-1 border-t pt-1">
      <summary className="cursor-pointer">Черновик разметки</summary>
      <div className="mt-1 max-h-[45vh] space-y-2 overflow-y-auto">
        <input ref={fileInput} type="file" accept=".json,application/json" className="hidden"
          aria-label="JSON черновика разметки" onChange={(event) => {
            const selected = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (selected) void load(selected);
          }} />
        <div className="flex flex-wrap gap-x-3 gap-y-1">
          <button type="button" className="text-blue-800 underline" disabled={busy}
            onClick={() => fileInput.current?.click()}>
            {busy ? "Читаем файл…" : file ? "Сменить черновик" : "Открыть черновик"}
          </button>
          {file && (
            <button type="button" className="text-blue-800 underline" onClick={() => download(file, "-edited")}>
              Скачать черновик
            </button>
          )}
        </div>
        {file && <p className="break-all text-muted-foreground">{file.filename}</p>}
        {binding && features.length > 0 && (
          <details className="rounded border px-2 py-1">
            <summary className="cursor-pointer">Признаки черновика · {pairedFeatures} из {features.length} с обеими опорами</summary>
            <ul className="mt-1 divide-y">
              {features.map((feature) => {
                const kind = feature.step?.kind ?? feature.stl?.kind;
                const available = binding.formats.filter((format) => feature[format]);
                const changed = pick && available.some((format) =>
                  feature[format]?.anchor !== (format === "step" ? pick.stepFaceId : pick.triangleIndex),
                );
                const formats = available.map((format) => format.toUpperCase()).join(" и ");
                return (
                  <li key={feature.id} aria-label={`Признак ${feature.id}`} className="space-y-1 py-1.5">
                    <p className="break-words font-medium">{feature.id}{kind && ` · ${PILOT_FEATURES[kind]}`}</p>
                    {(["step", "stl"] as const).map((format) => {
                      const label = feature[format];
                      if (!label) return <p key={format} className="text-muted-foreground">Требуется опора {format.toUpperCase()}</p>;
                      const dimensions = Object.entries(label.dimensions_mm ?? {});
                      return (
                        <div key={format} className="space-y-0.5">
                          <div className="flex flex-wrap gap-x-2">
                            <span>{format === "step" ? "Грань STEP" : "Треугольник STL"} <code>{label.anchor}</code></span>
                            {binding.formats.includes(format) && (
                              <button type="button" className="text-blue-800 underline"
                                aria-label={`Показать опору ${format.toUpperCase()} признака ${feature.id}`}
                                onClick={() => showAnchor(format, label.anchor)}>
                                Показать
                              </button>
                            )}
                          </div>
                          {label.kind !== kind && <p>Тип {format.toUpperCase()} · {PILOT_FEATURES[label.kind]}</p>}
                          {dimensions.length > 0 && (
                            <p className="text-muted-foreground">{dimensions.map(([key, value]) =>
                              `${PILOT_DIMENSIONS[key as keyof typeof PILOT_DIMENSIONS]} ${String(value).replace(".", ",")} мм`,
                            ).join(" · ")}</p>
                          )}
                        </div>
                      );
                    })}
                    {formats && (
                      <button type="button" className="text-blue-800 underline disabled:opacity-50"
                        aria-label={`Заменить опоры ${formats} признака ${feature.id}`}
                        title="Выберите новую опору щелчком по модели"
                        disabled={!canReplace || !changed || busy} onClick={() => replace(feature.id)}>
                        Заменить {available.length === 1 ? "опору" : "опоры"} {formats}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          </details>
        )}
        {binding && (
          <details className="rounded border px-2 py-1" onToggle={(event) => setReviewOpen(event.currentTarget.open)}>
            <summary className="cursor-pointer">Независимая разметка</summary>
            {reviewOpen && (
              <form onSubmit={confirm} className="mt-1 space-y-2">
                {reviewIssues.length > 0 ? (
                  <ul aria-label="Замечания к разметке" className="max-h-32 list-disc space-y-1 overflow-y-auto pl-4 text-amber-900">
                    {reviewIssues.map((issue, index) => <li key={index}>{issue}</li>)}
                  </ul>
                ) : (
                  <p className="text-muted-foreground">
                    Опоры сверены по текущей сетке {binding.formats.map((format) => format.toUpperCase()).join(" и ")}.
                  </p>
                )}
                <label className="block space-y-1">
                  <span>Источник независимой разметки</span>
                  <input name="annotation_source" required className={fieldClass} />
                </label>
                <label className="flex items-start gap-1.5">
                  <input type="checkbox" name="review_confirmed" required className="mt-0.5" />
                  <span>Подтверждаю независимую сверку полного набора признаков STEP и STL.</span>
                </label>
                <button type="submit" className="rounded border px-2 py-1 font-medium text-blue-800 disabled:opacity-50"
                  disabled={reviewIssues.length > 0 || busy}>
                  Скачать независимую разметку
                </button>
              </form>
            )}
          </details>
        )}
        {binding && (
          <form onSubmit={add} className="space-y-2">
            <p className="break-words text-muted-foreground">
              Запись в {binding.formats.map((format) => format.toUpperCase()).join(" и ")}
            </p>
            <label className="block space-y-1">
              <span>Идентификатор признака</span>
              <input name="label_id" required className={fieldClass} />
            </label>
            <label className="block space-y-1">
              <span>Тип признака</span>
              <select name="kind" required defaultValue="" className={fieldClass}>
                <option value="">Выберите тип</option>
                {Object.entries(PILOT_FEATURES).map(([kind, label]) => (
                  <option key={kind} value={kind}>{label}</option>
                ))}
              </select>
            </label>
            <fieldset>
              <legend className="mb-1">Размеры, мм</legend>
              <div className="grid grid-cols-2 gap-1">
                {Object.entries(PILOT_DIMENSIONS).map(([key, label]) => (
                  <label key={key} className="space-y-1">
                    <span>{label}</span>
                    <input name={key} inputMode="decimal" className={fieldClass} />
                  </label>
                ))}
              </div>
            </fieldset>
            <button type="submit" className="rounded border px-2 py-1 font-medium text-blue-800 disabled:opacity-50"
              disabled={!pick || busy}>
              Добавить опору
            </button>
          </form>
        )}
        {(error || bindingError) && <p role="alert" className="text-red-700">{error ?? bindingError}</p>}
        {message && <p role="status">{message}</p>}
      </div>
    </details>
  );
}
