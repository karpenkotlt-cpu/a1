"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";

import { ProjectSections } from "@/components/navigation/ProjectSections";
import { useSavedQuote } from "@/components/quotes/use-saved-quote";
import { QuoteShaftRoute } from "@/components/quotes/QuoteShaftRoute";
import { QuoteCuttingModes } from "@/components/quotes/QuoteCuttingModes";
import { QuoteCapacityLoad } from "@/components/quotes/QuoteCapacityLoad";
import { PriceStructurePie } from "@/components/constructor/PriceStructurePie";
import { RouteLedgerTable } from "@/components/constructor/RouteLedgerTable";
import { StepToolAccessResult } from "@/components/constructor/StepToolAccessPanel";
import { DrawingRequirementsSummary } from "@/components/quotes/DrawingRequirementsSummary";
import { DrawingViewer } from "@/components/quotes/DrawingViewer";
import { QuoteCostLedger, SeparateCostLevels } from "@/components/quotes/QuoteCostLedger";
import { QuoteProductionPlan } from "@/components/quotes/QuoteProductionPlan";
import { QuoteTimePlan } from "@/components/quotes/QuoteTimePlan";
import { QuoteFeedbackSection } from "@/components/quotes/QuoteFeedbackSection";
import { QuoteRecommendations } from "@/components/quotes/QuoteRecommendations";
import { StockComparison } from "@/components/quotes/StockComparison";
import { StockProcurement } from "@/components/quotes/StockProcurement";
import { Button, buttonVariants } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { apiDownload, apiFetch } from "@/lib/api";
import type { CalculateRequest, CalculationResult } from "@/lib/constructor-types";
import { formatDate, formatMoney, quoteReportSections, reportNumber } from "@/lib/quote-format";
import { REPORT_SECTION_LABELS, reportStepAnchor, visibleReportSections, type ReportSection } from "@/lib/quote-report";
import type { RouteDemo } from "@/lib/route-demo";
import type { DrawingDocument, QuoteDecision, QuoteDetail } from "@/lib/types";
import { DEFAULT_CAPACITY_HORIZON_DAYS } from "@/lib/capacity";
import { hasUnverifiedMachiningNorms } from "@/lib/time-norms";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

function Section({ section, children }: {
  section: ReportSection;
  children: ReactNode;
}) {
  return (
    <section
      id={`report-${section}`}
      aria-labelledby={`report-${section}-title`}
      className="scroll-mt-28 rounded-lg border bg-white p-4 sm:p-6"
    >
      <h2 id={`report-${section}-title`} className="mb-4 text-lg font-semibold">{REPORT_SECTION_LABELS[section]}</h2>
      {children}
    </section>
  );
}

function Fields({ rows }: { rows: readonly [string, string][] }) {
  return (
    <dl className="divide-y divide-zinc-100 text-sm">
      {rows.map(([label, value], index) => (
        <div key={`${label}-${index}`} className="grid gap-1 py-2 first:pt-0 last:pb-0 sm:grid-cols-2">
          <dt className="text-zinc-600">{label}</dt>
          <dd className="break-words font-medium tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

type QuoteReplay = {
  status: "matches" | "mismatch" | "unavailable";
  nsi_revision: number | null;
  batch_total_price: string | null;
};

type QuoteReportProps = {
  request: CalculateRequest;
  result: CalculationResult;
  decision?: QuoteDecision;
  material?: string;
  drawing?: DrawingDocument | null;
  savedQuoteId?: number;
  feedback?: { quoteId: number; version: string; token: string };
};

export function QuoteReportView(props: QuoteReportProps | { demo: RouteDemo }) {
  if ("demo" in props) {
    const { demo } = props;
    return (
      <Section section="time">
        <p className="mb-4 text-sm text-zinc-700">
          Тшт {reportNumber(Number(demo.time_per_unit_work_min))} мин/шт · Тпз {reportNumber(Number(demo.time_plan.setup_minutes_batch))} мин/партия
        </p>
        <QuoteTimePlan plan={demo.time_plan} norms={demo.norms} />
      </Section>
    );
  }

  const { request, result, decision, material, drawing, feedback } = props;
  const report = quoteReportSections({ request, result });
  const shaft = result.report?.stepped_shaft;
  const meshRoute = result.report?.mesh_route;
  const meshSteps = new Map(
    meshRoute?.features.filter((step) => step.feature_id).map((step) => [step.feature_id, step]) ?? [],
  );
  const separate = result.report?.separate_cost;
  const recommendations = result.report?.recommendations;
  const residualDecision = result.report?.step_residual_review?.decision;
  const sections = visibleReportSections(result, Boolean(drawing));
  const warnings = [...new Set([...(result.missing_normatives ?? []), ...(result.warnings ?? [])])]
    .filter((warning) => !decision?.reasons.includes(warning));

  return (
    <div className="space-y-4 text-zinc-900">
      <nav aria-label="Разделы отчёта" className="flex flex-wrap gap-2">
        {sections.map((id) => (
          <a key={id} href={`#report-${id}`} className={buttonVariants({ variant: "outline", size: "sm" })}>
            {REPORT_SECTION_LABELS[id]}
          </a>
        ))}
        {feedback && <a href="#report-feedback" className={buttonVariants({ variant: "outline", size: "sm" })}>Замечания</a>}
      </nav>

      <Section section="totals">
        <div className="grid gap-3 sm:grid-cols-2">
          {report.prices.map(([label, value]) => (
            <div key={label} className="rounded-md bg-zinc-50 p-4">
              <p className="text-sm text-zinc-600">{label}</p>
              <p className="text-2xl font-semibold tracking-tight tabular-nums">{value}</p>
            </div>
          ))}
        </div>
        <p className="mt-3 text-sm text-zinc-600">
          Партия {request.batch_size} шт.
          {result.floor_price_per_part != null &&
            ` · Цена отсечения ${formatMoney(result.floor_price_per_part)} ₽/шт`}
        </p>
        {decision && (
          <div className="mt-4 border-t pt-3">
            <p className="text-sm font-semibold">{decision.title}</p>
            {decision.reasons.length > 0 && (
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-zinc-700">
                {decision.reasons.map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
            )}
          </div>
        )}
        {warnings.length > 0 && (
          <div className="mt-4 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            <p className="font-medium">Предупреждения и пробелы в нормативах</p>
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {warnings.map((warning) => <li key={warning}>{warning}</li>)}
            </ul>
          </div>
        )}
      </Section>

      <Section section="passport">
        <Fields rows={report.part} />
        {result.calculation_version && (
          <p className="mt-3 break-all text-xs text-zinc-600" title={result.calculation_version}>
            Версия расчёта {result.calculation_version.slice(0, 12)}
          </p>
        )}
      </Section>

      <Section section="material">
        <div className="grid gap-6 lg:grid-cols-2">
          <Fields rows={material ? [["Материал", material], ...report.material] : report.material} />
          <Fields rows={report.balance} />
        </div>
        {result.report?.step_tool_access && (
          <div className="mt-4"><StepToolAccessResult report={result.report.step_tool_access} /></div>
        )}
        {residualDecision && (
          <div className="mt-5 space-y-2">
            <h3 className="font-semibold">Подтверждение остатка съёма</h3>
            <Fields rows={[
              ["Остаток, %", reportNumber(result.report?.recognition?.volume_balance?.residual_ratio_pct)],
              ["Технолог", residualDecision.approved_by_name],
              ["Дата подтверждения", formatDate(residualDecision.approved_at)],
              ["Обоснование", residualDecision.evidence],
            ]} />
          </div>
        )}
        {result.report?.stock_comparison && (
          <div className="mt-5 space-y-2">
            <h3 className="font-semibold">Варианты заготовки</h3>
            <StockComparison comparison={result.report.stock_comparison} reportLinks />
          </div>
        )}
        {result.report?.stock_procurement && (
          <div className="mt-5 space-y-2">
            <h3 className="font-semibold">Раскрой и закупка</h3>
            <StockProcurement report={result.report.stock_procurement} />
          </div>
        )}
      </Section>

      <Section section="costs">
        {separate ? (
          <div className="space-y-4">
            <SeparateCostLevels report={separate} />
            <div className="max-w-md"><PriceStructurePie result={result} request={request} /></div>
            <QuoteCostLedger report={separate} />
          </div>
        ) : (
          <>
        <Fields rows={report.costs} />
        {report.operations.length > 0 ? (
          <>
            <p className="mb-2 mt-5 text-sm text-zinc-600">
              Строки текущей сметы. Одна строка может объединять несколько переходов.
            </p>
            <div className="rounded-md border">
              <Table aria-label="Операции по смете">
                <TableHeader className="bg-zinc-50">
                  <TableRow>
                    <TableHead scope="col">Строка сметы</TableHead>
                    <TableHead scope="col" className="text-right">Время, мин/шт</TableHead>
                    <TableHead scope="col" className="text-right">Наладка, мин/партию</TableHead>
                    <TableHead scope="col" className="text-right">Ставка, ₽/мин</TableHead>
                    <TableHead scope="col" className="text-right">Работа, ₽/шт</TableHead>
                    <TableHead scope="col" className="text-right">Инструмент, ₽/шт</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {report.operations.map((op, index) => (
                    <TableRow key={`${op.code}-${index}`} className="tabular-nums">
                      <TableCell>
                        <span className="block font-medium">{op.name}</span>
                        <span className="text-xs text-zinc-600">{op.code}</span>
                        {op.route_step_ids?.map((id) => {
                          const step = meshSteps.get(id);
                          return step && (
                            <a key={id} href={`#${reportStepAnchor(id)}`} className="block text-xs text-blue-800 underline">
                              {step.title}
                            </a>
                          );
                        })}
                        {op.pending_reason && <span className="block text-xs text-amber-800">{op.pending_reason}</span>}
                      </TableCell>
                      <TableCell className="text-right">{reportNumber(op.machine_time_min)}</TableCell>
                      <TableCell className="text-right">{reportNumber(op.setup_time_min)}</TableCell>
                      <TableCell className="text-right">{formatMoney(op.machine_rate_per_min)}</TableCell>
                      <TableCell className="text-right">{op.pending_reason && op.machine_rate_per_min == null ? "—" : formatMoney(op.cost)}</TableCell>
                      <TableCell className="text-right">{op.tool_cost == null ? "—" : formatMoney(op.tool_cost)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </>
        ) : (
          <p className="mt-4 text-sm text-zinc-600">Строки операций отсутствуют в результате расчёта.</p>
        )}
          </>
        )}
      </Section>

      {result.report?.route_ledger && <RouteLedgerTable ledger={result.report.route_ledger} />}

      <Section section="time">
        {hasUnverifiedMachiningNorms(result.rates_snapshot) && (
          <p className="mb-3 text-sm text-zinc-600">Нормы требуют подтверждения производственными данными.</p>
        )}
        {separate ? (
          <QuoteProductionPlan
            report={separate}
            batchSize={request.batch_size}
            capacity={result.report?.capacity_load}
            calendar={shaft && props.savedQuoteId != null
              ? { quoteId: props.savedQuoteId, horizonDays: request.capacity_horizon_days ?? DEFAULT_CAPACITY_HORIZON_DAYS }
              : undefined}
          />
        ) : (
          <div className="space-y-4">
            <Fields rows={report.time} />
            {result.report?.capacity_load && <QuoteCapacityLoad load={result.report.capacity_load} />}
          </div>
        )}
      </Section>

      {shaft && (
        <Section section="route">
          <QuoteShaftRoute shaft={shaft} />
        </Section>
      )}
      {!shaft && meshRoute && meshRoute.features.length > 0 && (
        <Section section="route">
          {meshRoute.diagnostics?.map((note) => (
            <p key={note} className="mb-3 text-sm text-amber-800">{note}</p>
          ))}
          <Table aria-label="План обработки">
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Установ</TableHead>
                <TableHead scope="col">Переход</TableHead>
                <TableHead scope="col" className="text-right">Съём, см³</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {meshRoute.features.map((step) => (
                <TableRow
                  key={step.step_order}
                  id={step.feature_id ? reportStepAnchor(step.feature_id) : undefined}
                  className="scroll-mt-28 target:bg-blue-50"
                >
                  <TableCell>
                    {step.operation_code === "review" ? "Проверка" : step.setup_number || "Подготовка"}
                    {step.setup_title && <span className="block text-xs text-zinc-600">{step.setup_title}</span>}
                  </TableCell>
                  <TableCell>
                    {step.title}
                    {step.method_review && <span className="block text-xs text-amber-800">Способ обработки требует подтверждения</span>}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {step.operation_code === "wall_milling"
                      ? "По площади"
                      : <>{step.exact_volume_mm3 == null ? "≈ " : ""}{reportNumber(step.volume_mm3 / 1000)}</>}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Section>
      )}
      {shaft && separate && (
        <Section section="cutting_modes">
          <QuoteCuttingModes shaft={shaft} report={separate} />
        </Section>
      )}
      {drawing && (
        <Section section="drawing">
          <p className="mb-2 break-all text-sm text-zinc-600">{drawing.filename}</p>
          <DrawingRequirementsSummary requirements={drawing.confirmed_requirements} />
        </Section>
      )}
      {recommendations && recommendations.length > 0 && (
        <Section section="recommendations">
          <QuoteRecommendations items={recommendations} shaft={shaft} />
        </Section>
      )}
      {feedback && <QuoteFeedbackSection key={feedback.version} {...feedback} sections={sections} />}
    </div>
  );
}

export default function SavedQuoteReport({ id }: { id: string }) {
  const { detail, error, token } = useSavedQuote(id, "report");
  const router = useRouter();
  const user = useAuthStore((state) => state.user);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [includeStockOptions, setIncludeStockOptions] = useState(false);
  const [replayState, setReplayState] = useState<{
    id: string;
    pending?: boolean;
    message?: string;
  }>();
  const replay = replayState?.id === id ? replayState : undefined;
  const [recalculation, setRecalculation] = useState<{
    id: string;
    token: string;
    pending?: boolean;
    error?: string;
    preview?: Pick<QuoteDetail, "request" | "result" | "decision">;
  }>();
  const current = recalculation?.id === id && recalculation.token === token ? recalculation : undefined;
  const preview = current?.preview;
  const revision = preview?.result.rates_snapshot?.nsi_revision;
  const displayed = preview ?? detail;
  const materialSource = preview ? preview.result.rates_snapshot?.material_source : detail?.rates_snapshot?.material_source;
  const displayedMaterialId = preview ? preview.request.material_id : detail?.material_id;
  const hasStockOptions = Boolean(detail?.result.report?.stock_comparison);
  const exportOptions = includeStockOptions && hasStockOptions ? "?include_stock_options=1" : "";

  async function download() {
    if (!token) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      await apiDownload(`/quotes/${id}/export.xlsx${exportOptions}`, token, `quote_${id}.xlsx`);
    } catch (error) {
      setDownloadError(error instanceof Error ? error.message : "Ошибка выгрузки XLSX");
    } finally {
      setDownloading(false);
    }
  }

  async function checkSnapshot() {
    if (!token || replay?.pending) return;
    setReplayState({ id, pending: true });
    try {
      const check = await apiFetch<QuoteReplay>(`/quotes/${id}/replay`, token);
      let message = "Для этого КП проверка исторического снимка недоступна.";
      if (check.status === "matches") {
        message = `Снимок НСИ №${check.nsi_revision}. Цена и срок совпали с сохранённым расчётом.`;
      } else if (check.status === "mismatch") {
        message = `Найдено расхождение со снимком. Повторный расчёт партии ${formatMoney(check.batch_total_price)}.`;
      }
      setReplayState({ id, message });
    } catch (error) {
      setReplayState({ id, message: error instanceof Error ? error.message : "Ошибка проверки снимка." });
    }
  }

  async function recalculate() {
    if (!token || current?.pending) return;
    setRecalculation({ id, token, pending: true });
    try {
      const preview = await apiFetch<Pick<QuoteDetail, "request" | "result" | "decision">>(
        `/quotes/${id}/recalculate`, token, { method: "POST" },
      );
      setRecalculation({ id, token, preview });
    } catch (error) {
      setRecalculation({ id, token, error: error instanceof Error ? error.message : "Ошибка пересчёта." });
    }
  }

  function openConstructor() {
    if (!detail || !displayed || !user) return;
    const constructor = useConstructorStore.getState();
    constructor.hydrateFromRequest(
      displayed.request,
      displayedMaterialId ?? null,
      detail.baseline,
      detail.route_declarations,
      detail.drawing ? { userId: user.id, document: detail.drawing } : null,
    );
    constructor.setPartName(detail.name);
    router.push("/constructor");
  }

  return (
    <main className="min-h-screen bg-zinc-50 font-[family-name:var(--font-geist-sans)]">
      <div className="mx-auto max-w-6xl space-y-5 px-4 py-6 sm:px-6 sm:py-8">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Link href="/quotes" className={buttonVariants({ variant: "outline", size: "sm" })}>
            ← Журнал расчётов
          </Link>
          {detail && (
            <div className="flex flex-wrap gap-2">
              {!preview && hasStockOptions && (
                <label className="flex items-center gap-1.5 text-xs text-zinc-700">
                  <input type="checkbox" checked={includeStockOptions} onChange={(event) => setIncludeStockOptions(event.target.checked)} />
                  Варианты заготовки в печати и XLSX
                </label>
              )}
              {detail.drawing && token && <DrawingViewer drawing={detail.drawing} token={token} />}
              {user && (
                <>
                  <Button variant="outline" size="sm" onClick={openConstructor}>
                    Открыть в конструкторе
                  </Button>
                  <Button size="sm" disabled={current?.pending} onClick={() => void recalculate()}>
                    {current?.pending ? "Пересчёт…" : "Пересчитать по текущим нормативам"}
                  </Button>
                </>
              )}
              {preview ? (
                <Button variant="outline" size="sm" onClick={() => setRecalculation(undefined)}>
                  Показать сохранённое КП
                </Button>
              ) : (
                <>
                  <Button variant="outline" size="sm" disabled={replay?.pending} onClick={() => void checkSnapshot()}>
                    {replay?.pending ? "Проверка…" : "Проверить снимок КП"}
                  </Button>
                  <Button variant="outline" size="sm" disabled={downloading} onClick={() => void download()}>
                    {downloading ? "Загрузка…" : "Скачать XLSX"}
                  </Button>
                  <Link href={`/quotes/${id}/print${exportOptions}`} className={buttonVariants({ size: "sm" })}>
                    Печать / PDF
                  </Link>
                </>
              )}
              <ProjectSections />
            </div>
          )}
        </div>

        {error && <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</p>}
        {!preview && replay?.message && <p role="status" className="text-sm text-zinc-700">{replay.message}</p>}
        {current?.error && <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">{current.error}</p>}
        {!preview && downloadError && (
          <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800">
            Не удалось скачать XLSX. {downloadError}
          </p>
        )}
        {!detail && !error && <p role="status" className="text-sm text-zinc-600">Загрузка отчёта…</p>}
        {detail && displayed && (
          <>
            <header>
              <p className="text-sm text-zinc-600">
                Отчёт о расчёте КП-{detail.id} · {formatDate(detail.created_at)} · {detail.author_email}
              </p>
              <h1 className="mt-1 break-words text-2xl font-semibold tracking-tight sm:text-3xl">{detail.name}</h1>
              <p className="mt-2 text-sm text-zinc-700">
                {preview ? "Пересчёт по текущим нормативам" : detail.status === "draft" ? "Черновик" : "Сохранённое КП"}
                {" · "}
                {displayed.result.report?.separate_cost
                  ? "Раздельный расчёт"
                  : "Интегральная ставка"}
                {typeof revision === "number" && ` · НСИ №${revision}`}
              </p>
            </header>
            <QuoteReportView
              key={preview ? "recalculation" : "saved"}
              request={displayed.request}
              result={displayed.result}
              decision={displayed.decision}
              material={materialSource === "manual"
                ? (displayed.request.material_override_reason ?? "Свойства материала из запроса")
                : displayedMaterialId != null ? `№ ${displayedMaterialId} в НСИ` : undefined}
              drawing={detail.drawing}
              savedQuoteId={preview ? undefined : detail.id}
              feedback={!preview && token && detail.report_version
                ? { quoteId: detail.id, version: detail.report_version, token }
                : undefined}
            />
          </>
        )}
      </div>
    </main>
  );
}
