import Link from "next/link";
import type { ReactNode } from "react";

import { ProjectSections } from "@/components/navigation/ProjectSections";
import { buttonVariants } from "@/components/ui/button";

export function ProjectPageHeader({ title, actions }: { title: string; actions?: ReactNode }) {
  return (
    <header className="border-b bg-white">
      <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-6">
        <h1 className="text-xl font-semibold">{title}</h1>
        <div className="flex flex-wrap items-center gap-2">
          <Link href="/" className={buttonVariants({ variant: "outline", size: "sm" })}>Главная</Link>
          <ProjectSections />
          {actions}
        </div>
      </div>
    </header>
  );
}
