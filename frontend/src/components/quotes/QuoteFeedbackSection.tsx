import { useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import { formatDate } from "@/lib/quote-format";
import {
  FEEDBACK_STATUS_LABELS,
  REPORT_SECTION_LABELS,
  reportFeedbackAnchor,
  type QuoteFeedback,
  type ReportSection,
} from "@/lib/quote-report";

function mergeFeedback(current: QuoteFeedback[] | null, received: QuoteFeedback[]) {
  const byId = new Map([...(current ?? []), ...received].map((note) => [note.id, note]));
  return [...byId.values()].sort((left, right) => right.id - left.id);
}

type Submission = {
  submission_id: string;
  report_version: string;
  section: ReportSection;
  message: string;
};

export function QuoteFeedbackSection({ quoteId, version, token, sections }: {
  quoteId: number;
  version: string;
  token: string;
  sections: ReportSection[];
}) {
  const path = `/quotes/${quoteId}/feedback`;
  const [notes, setNotes] = useState<QuoteFeedback[] | null>(null);
  const [section, setSection] = useState<ReportSection>("totals");
  const [message, setMessage] = useState("");
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const pending = useRef<Submission | null>(null);
  const container = useRef<HTMLElement>(null);
  const scrolled = useRef(false);

  useEffect(() => {
    if (scrolled.current) return;
    const id = window.location.hash.slice(1);
    const target = id === "report-feedback" ? container.current
      : /^report-feedback-\d+$/.test(id) ? container.current?.querySelector(`#${id}`) : null;
    if (target) {
      target.scrollIntoView({ block: "start" });
      scrolled.current = true;
    }
  }, [notes]);

  useEffect(() => {
    const controller = new AbortController();
    apiFetch<QuoteFeedback[]>(path, token, { signal: controller.signal })
      .then((received) => {
        if (!controller.signal.aborted) {
          setNotes((current) => mergeFeedback(current, received));
          setLoadError(null);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoadError("Не удалось загрузить замечания.");
      });
    return () => controller.abort();
  }, [path, token, loadAttempt]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = message.trim();
    if (saving || !text) return;
    const previous = pending.current;
    const submission = previous?.message === text && previous.section === section && previous.report_version === version
      ? previous
      : { submission_id: crypto.randomUUID(), report_version: version, section, message: text };
    pending.current = submission;
    setSaving(true);
    setSaved(false);
    setSaveError(null);
    try {
      const note = await apiFetch<QuoteFeedback>(path, token, { method: "POST", body: submission });
      setNotes((current) => mergeFeedback(current, [note]));
      setMessage("");
      pending.current = null;
      setSaved(true);
    } catch (error) {
      setSaveError(error instanceof TypeError ? "Не удалось связаться с сервером. Повторите отправку."
        : error instanceof Error ? error.message : "Не удалось сохранить замечание.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section ref={container} id="report-feedback" aria-labelledby="report-feedback-title" className="scroll-mt-28 space-y-4 rounded-lg border bg-white p-4 sm:p-6">
      <div>
        <h2 id="report-feedback-title" className="text-lg font-semibold">Замечания</h2>
        <p className="mt-1 text-xs text-zinc-600" title={version}>Версия отчёта {version.slice(0, 12)}</p>
      </div>
      <form onSubmit={(event) => void submit(event)} className="space-y-3 text-sm">
        <fieldset disabled={saving} className="space-y-3">
          <label className="grid max-w-xs gap-1 font-medium">
            Раздел отчёта
            <select value={section} onChange={(event) => setSection(event.target.value as ReportSection)} className="min-h-9 rounded-md border border-input bg-white px-2 font-normal">
              {sections.map((option) => <option key={option} value={option}>{REPORT_SECTION_LABELS[option]}</option>)}
            </select>
          </label>
          <label className="grid gap-1 font-medium">
            Замечание
            <textarea value={message} onChange={(event) => { setMessage(event.target.value); setSaved(false); }}
              maxLength={2000} required rows={3}
              className="rounded-md border border-input p-2 font-normal focus-visible:outline-2 focus-visible:outline-ring" />
          </label>
        </fieldset>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" size="sm" disabled={saving || !message.trim()}>
            {saving ? "Сохранение…" : "Сохранить замечание"}
          </Button>
          {saved && <p role="status" className="text-emerald-800">Замечание сохранено.</p>}
          {saveError && <p role="alert" className="text-red-700">{saveError}</p>}
        </div>
      </form>
      {loadError ? (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <p role="alert" className="text-red-700">{loadError}</p>
          <Button type="button" size="sm" variant="outline" onClick={() => {
            setLoadError(null);
            setLoadAttempt((attempt) => attempt + 1);
          }}>Повторить загрузку</Button>
        </div>
      ) : notes == null && <p role="status" className="text-sm text-zinc-600">Загрузка замечаний…</p>}
      {notes?.length ? (
        <ul aria-label="Сохранённые замечания" className="divide-y border-t text-sm">
          {notes.map((note) => (
            <li key={note.id} id={reportFeedbackAnchor(note.id)} className="scroll-mt-28 space-y-1 py-3 last:pb-0">
              <div className="flex flex-wrap items-baseline gap-x-2 text-xs text-zinc-600">
                <a href={`#report-${note.section}`} className="font-semibold text-sky-800 underline" title={note.report_version}>
                  {REPORT_SECTION_LABELS[note.section]}
                </a>
                <span className="break-all">{note.author_email}</span>
                <time dateTime={note.created_at}>{formatDate(note.created_at)}</time>
                <span>{FEEDBACK_STATUS_LABELS[note.status]}</span>
                {note.report_version !== version && <span>Версия {note.report_version.slice(0, 12)}</span>}
              </div>
              <p className="whitespace-pre-wrap break-words">{note.message}</p>
              {note.reply && (
                <div className="mt-2 border-l-2 border-zinc-300 pl-3">
                  <p className="break-words text-xs text-zinc-600">
                    Ответ · {note.reply.author_email} · <time dateTime={note.reply.created_at}>{formatDate(note.reply.created_at)}</time>
                  </p>
                  <p className="whitespace-pre-wrap break-words">{note.reply.message}</p>
                </div>
              )}
            </li>
          ))}
        </ul>
      ) : notes?.length === 0 && !loadError && <p className="text-sm text-zinc-600">Замечаний пока нет.</p>}
    </section>
  );
}
