import type { Metadata } from "next";

import { BillingContent } from "@/components/billing/BillingContent";
import { ProjectPageHeader } from "@/components/navigation/ProjectPageHeader";

export const metadata: Metadata = {
  title: "Тарифы и оплата",
};

export default function BillingPage() {
  return (
    <div className="min-h-screen bg-zinc-50 text-zinc-900">
      <ProjectPageHeader title="Тарифы и оплата" />
      <BillingContent />
    </div>
  );
}
