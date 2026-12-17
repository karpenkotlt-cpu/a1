import Link from "next/link";

import { DEMO_REPORTS } from "@/lib/route-demo";

export const PROJECT_SECTIONS = [
  { href: "/constructor", label: "Конструктор" },
  { href: "/quotes", label: "Сохранённые расчёты" },
  { href: "/materials", label: "Материалы" },
  { href: "/tools", label: "Инструмент" },
  { href: "/rates", label: "Нормативы" },
  { href: "/rates#resource-calendar", label: "Ресурсный календарь" },
  { href: DEMO_REPORTS.t1.href, label: DEMO_REPORTS.t1.label },
  { href: DEMO_REPORTS.worm.href, label: DEMO_REPORTS.worm.label },
  { href: "/profile", label: "Профиль" },
  { href: "/billing", label: "Тарифы и оплата" },
  { href: "/support", label: "Поддержка" },
  { href: "/faq", label: "FAQ" },
] as const;

export function ProjectSections() {
  return (
    <details className="relative z-40 shrink-0 print:hidden">
      <summary className="cursor-pointer rounded-md border bg-white px-3 py-1.5 text-sm text-zinc-700 hover:bg-zinc-100">
        Разделы
      </summary>
      <nav aria-label="Разделы проекта" className="absolute right-0 mt-1 w-max min-w-52 rounded-md border bg-white p-1 text-sm text-zinc-900 shadow-lg">
        {PROJECT_SECTIONS.map(({ href, label }) => (
          <Link key={href} href={href} className="block rounded px-3 py-2 hover:bg-zinc-100 focus-visible:bg-zinc-100">
            {label}
          </Link>
        ))}
      </nav>
    </details>
  );
}
