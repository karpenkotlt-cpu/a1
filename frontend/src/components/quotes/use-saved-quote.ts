"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { apiFetch } from "@/lib/api";
import type { QuoteDetail } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

export function useSavedQuote(id: string, page: "print" | "report") {
  const router = useRouter();
  const token = useAuthStore((store) => store.token);
  const hydrated = useAuthStore((store) => store.hydrated);
  const validId = /^\d+$/.test(id) && Number.isSafeInteger(Number(id)) && Number(id) > 0;
  const [response, setResponse] = useState<{
    id: string;
    token: string;
    detail: QuoteDetail | null;
    error: string | null;
  } | null>(null);

  useEffect(() => {
    if (!hydrated || !validId) return;
    if (!token) {
      router.replace(`/login?next=/quotes/${id}/${page}`);
      return;
    }
    const controller = new AbortController();
    apiFetch<QuoteDetail>(`/quotes/${id}`, token, { signal: controller.signal })
      .then((detail) => {
        if (!controller.signal.aborted) {
          setResponse({ id, token, detail, error: null });
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setResponse({
            id,
            token,
            detail: null,
            error: error instanceof Error ? error.message : "Ошибка загрузки расчёта",
          });
        }
      });
    return () => controller.abort();
  }, [hydrated, id, page, router, token, validId]);

  const current = response?.id === id && response.token === token ? response : null;
  return {
    detail: current?.detail ?? null,
    error: validId ? current?.error ?? null : "Неверный номер расчёта.",
    token,
  };
}
