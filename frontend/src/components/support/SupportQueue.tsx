"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { useProjectResource } from "@/components/navigation/use-project-resource";
import { Button } from "@/components/ui/button";
import { ApiError, apiFetch } from "@/lib/api";
import { formatDate } from "@/lib/quote-format";
import {
  FEEDBACK_STATUS_LABELS,
  REPORT_SECTION_LABELS,
  reportFeedbackAnchor,
  type FeedbackStatus,
  type SupportFeedback,
} from "@/lib/quote-report";

const statuses = Object.keys(FEEDBACK_STATUS_LABELS) as FeedbackStatus[];
const controlClass = "rounded-md border bg-white px-2 py-1.5";

function ReviewForm({ note, token, onSaved, onClose, onReload }: {
  note: SupportFeedback;
  token: string;
  onSaved: () => void;
  onClose: () => void;
  onReload: () => void;
}) {
  const [status, setStatus] = useState(note.status);
  const [reply, setReply] = useState(note.reply?.message ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const replyText = reply.trim() || null;
  const changed = status !== note.status || replyText !== (note.reply?.message ?? null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || conflict || !changed) return;
    setSaving(true);
    setError(null);
    try {
      await apiFetch<SupportFeedback>(`/support/feedback/${note.id}`, token, {
        method: "PATCH",
        body: { expected_review_version: note.review_version, status, reply: replyText },
      });
      onSaved();
    } catch (err) {
      const outdated = err instanceof ApiError && (err.status === 409 || err.status === 404);
      setConflict(outdated);
      setError(outdated && err instanceof ApiError ? err.message : "Не удалось сохранить изменения.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="space-y-2 rounded-md border bg-zinc-50 p-3 text-sm" onSubmit={(event) => void save(event)}>
      <fieldset disabled={saving || conflict} className="space-y-2">
        <label className="grid max-w-xs gap-1">
          Статус замечания
          <select className={controlClass} value={status} onChange={(event) => setStatus(event.target.value as FeedbackStatus)}>
            {statuses.map((value) => <option key={value} value={value}>{FEEDBACK_STATUS_LABELS[value]}</option>)}
          </select>
        </label>
        <label className="grid gap-1">
          Ответ
          <textarea className={controlClass} rows={3} maxLength={2000} value={reply} onChange={(event) => setReply(event.target.value)} />
        </label>
      </fieldset>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex flex-wrap gap-2">
        {conflict ? (
          <Button type="button" size="sm" onClick={onReload}>Обновить очередь</Button>
        ) : (
          <Button type="submit" size="sm" disabled={saving || !changed}>
            {saving ? "Сохранение…" : "Сохранить изменения"}
          </Button>
        )}
        <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={onClose}>Отмена</Button>
      </div>
    </form>
  );
}

export function SupportQueue({ token }: { token: string }) {
  const { data, error, reload } = useProjectResource<SupportFeedback[]>(
    "/support/feedback", "/support", "Не удалось загрузить очередь замечаний.",
  );
  const [filter, setFilter] = useState<FeedbackStatus | "all">("all");
  const [editing, setEditing] = useState<number | null>(null);
  const [saved, setSaved] = useState(false);
  const visible = data?.filter((note) => filter === "all" || note.status === filter);

  function refresh() {
    setEditing(null);
    reload();
  }

  return (
    <section id="support-queue" aria-labelledby="support-queue-title" className="space-y-3 rounded-lg border bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="support-queue-title" className="font-semibold">Очередь замечаний</h2>
        <label className="flex items-center gap-2 text-sm">
          Фильтр по статусу
          <select className={controlClass} value={filter} onChange={(event) => setFilter(event.target.value as typeof filter)}>
            <option value="all">Все</option>
            {statuses.map((value) => <option key={value} value={value}>{FEEDBACK_STATUS_LABELS[value]}</option>)}
          </select>
        </label>
      </div>
      {saved && <p role="status" className="text-sm text-emerald-800">Замечание обновлено.</p>}
      {error ? (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-red-700">{error}</p>
          <Button type="button" size="sm" variant="outline" onClick={refresh}>Повторить</Button>
        </div>
      ) : visible == null ? (
        <p role="status" className="text-sm text-zinc-600">Загрузка замечаний…</p>
      ) : visible.length === 0 ? (
        <p className="text-sm text-zinc-600">{filter === "all" ? "Замечаний пока нет." : "Замечаний с этим статусом пока нет."}</p>
      ) : (
        <ul className="divide-y">
          {visible.map((note) => (
            <li key={note.id} className="space-y-2 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Link href={`/quotes/${note.quote_id}/report#${reportFeedbackAnchor(note.id)}`}
                  className="break-words text-sm font-medium text-sky-800 underline underline-offset-2">
                  КП №{note.quote_id} · {note.quote_name}
                </Link>
                <span className="rounded bg-zinc-100 px-2 py-1 text-xs">{FEEDBACK_STATUS_LABELS[note.status]}</span>
              </div>
              <p className="break-words text-xs text-zinc-600">
                {REPORT_SECTION_LABELS[note.section]} · {note.author_email} · <time dateTime={note.created_at}>{formatDate(note.created_at)}</time>
              </p>
              <p className="whitespace-pre-wrap break-words text-sm">{note.message}</p>
              {note.reply && editing !== note.id && (
                <div className="border-l-2 border-zinc-300 pl-3 text-sm">
                  <p className="break-words text-xs text-zinc-600">Ответ · {note.reply.author_email} · {formatDate(note.reply.created_at)}</p>
                  <p className="whitespace-pre-wrap break-words">{note.reply.message}</p>
                </div>
              )}
              {editing === note.id ? (
                <ReviewForm key={note.review_version} note={note} token={token}
                  onSaved={() => {
                    setSaved(true);
                    setEditing((current) => current === note.id ? null : current);
                    reload();
                  }} onClose={() => setEditing(null)} onReload={refresh} />
              ) : (
                <Button type="button" size="sm" variant="outline" onClick={() => { setSaved(false); setEditing(note.id); }}>
                  Обработать
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
