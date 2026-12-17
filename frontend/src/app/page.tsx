import Link from "next/link";
import { PROJECT_SECTIONS } from "@/components/navigation/ProjectSections";

export default function Home() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-6 bg-zinc-50 px-4 py-8">
      <h1 className="text-center text-3xl font-semibold">
        Smart Quote &amp; CAM-Costing System
      </h1>
      <p className="max-w-md text-center text-zinc-600">
        Быстрая оценка стоимости механообработки и точная технологическая
        калькуляция
      </p>
      <nav aria-label="Разделы проекта" className="flex max-w-3xl flex-wrap justify-center gap-2">
        {PROJECT_SECTIONS.map(({ href, label }) => (
          <Link key={href} href={href} className={`rounded-md border px-4 py-2.5 text-sm font-medium ${
            href === "/constructor" ? "bg-zinc-900 text-white hover:bg-zinc-700" : "bg-white hover:bg-zinc-100"
          }`}>
            {label}
          </Link>
        ))}
      </nav>
    </div>
  );
}
