import type { Metadata } from "next";
import { Suspense } from "react";

import { CadEditor } from "@/components/constructor/CadEditor";

export const metadata: Metadata = { title: "Редактор" };

export default function CadPage() {
  return (
    <Suspense fallback={<p className="p-4 text-sm">Загрузка редактора…</p>}>
      <CadEditor />
    </Suspense>
  );
}
