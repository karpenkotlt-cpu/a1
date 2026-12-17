"use client";

import { useRouter } from "next/navigation";

import { ProjectPageHeader } from "@/components/navigation/ProjectPageHeader";
import { useProjectResource } from "@/components/navigation/use-project-resource";
import { Button } from "@/components/ui/button";
import type { Role, User } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";

const ROLES: Record<Role, string> = {
  MANAGER: "Менеджер",
  TECHNOLOGIST: "Технолог",
  ADMIN: "Администратор",
};

export default function ProfilePage() {
  const router = useRouter();
  const logout = useAuthStore((store) => store.logout);
  const { data: profile, error, token, reload } = useProjectResource<User>(
    "/auth/me", "/profile", "Не удалось загрузить профиль.",
  );

  return (
    <div className="min-h-screen bg-zinc-50 text-zinc-900">
      <ProjectPageHeader title="Профиль" actions={token && (
        <Button variant="outline" size="sm" onClick={() => { logout(); router.replace("/login"); }}>
          Выйти
        </Button>
      )} />
      <main className="mx-auto max-w-5xl px-4 py-6 sm:px-6">
        {error ? (
          <div className="space-y-2">
            <p role="alert" className="text-sm text-red-700">{error}</p>
            <Button type="button" variant="outline" size="sm" onClick={reload}>Повторить</Button>
          </div>
        ) : profile ? (
          <dl className="max-w-lg divide-y rounded-lg border bg-white px-4">
            {[
              ["Имя", profile.full_name.trim() || "Не указано"],
              ["Email", profile.email],
              ["Роль", ROLES[profile.role]],
            ].map(([label, value]) => (
              <div key={label} className="grid gap-1 py-3 text-sm sm:grid-cols-[8rem_1fr]">
                <dt className="text-zinc-600">{label}</dt>
                <dd className="break-words font-medium">{value}</dd>
              </div>
            ))}
          </dl>
        ) : <p role="status" className="text-sm text-zinc-600">Загрузка профиля…</p>}
      </main>
    </div>
  );
}
