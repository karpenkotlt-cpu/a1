"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { useAuthStore } from "@/stores/auth";

export function useProjectResource<T>(path: string, page: string, loadError: string) {
  const router = useRouter();
  const token = useAuthStore((store) => store.token);
  const hydrated = useAuthStore((store) => store.hydrated);
  const logout = useAuthStore((store) => store.logout);
  const [attempt, setAttempt] = useState(0);
  const [response, setResponse] = useState<{
    token: string;
    data: T | null;
    error: string | null;
  } | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      router.replace(`/login?next=${encodeURIComponent(page)}`);
      return;
    }
    const controller = new AbortController();
    apiFetch<T>(path, token, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setResponse({ token, data, error: null });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 401 && path === "/auth/me") {
          logout();
          router.replace(`/login?next=${encodeURIComponent(page)}`);
          return;
        }
        setResponse({ token, data: null, error: loadError });
      });
    return () => controller.abort();
  }, [attempt, hydrated, loadError, logout, page, path, router, token]);

  const current = response?.token === token ? response : null;
  return {
    data: current?.data ?? null,
    error: current?.error ?? null,
    token,
    reload: () => setAttempt((value) => value + 1),
  };
}
