"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { DrawingUpload } from "@/components/constructor/DrawingUpload";
import { EconomicsDock } from "@/components/constructor/EconomicsDock";
import { FeatureTree } from "@/components/constructor/FeatureTree";
import { ModelPanel } from "@/components/constructor/ModelPanel";
import { ScadPanel } from "@/components/constructor/ScadPanel";
import { TopContextBar } from "@/components/constructor/TopContextBar";
import { StockComparison } from "@/components/quotes/StockComparison";
import { StockProcurement } from "@/components/quotes/StockProcurement";
import { Button } from "@/components/ui/button";
import {
  ApiError,
  apiFetch,
  isServerUnreachable,
  SERVER_UNREACHABLE_MESSAGE,
} from "@/lib/api";
import { isScadCalculationFeature } from "@/lib/feature-auto";
import { autoTemplateFromScad } from "@/lib/scadGenerator";
import { shaftSuggestedRoute } from "@/lib/shaft-route";
import type {
  BatchPrice,
  CalculateFeature,
  CalculateRequest,
  CalculationResult,
  MaterialInput,
  UploadedStlMeta,
} from "@/lib/constructor-types";
import type { CooperationService, Material } from "@/lib/types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

const Viewport25d = dynamic(
  () => import("@/components/constructor/Viewport25d"),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-full items-center justify-center text-sm text-zinc-400">
        Загрузка 3D…
      </div>
    ),
  },
);

const ALLOWED_ROLES = ["MANAGER", "TECHNOLOGIST", "ADMIN"];

/** Источники геометрии и дерево конструктора. */
const LEFT_TABS = [
  { value: "model", label: "Модель" },
  { value: "scad", label: "SCAD" },
  { value: "tree", label: "Конструктив" },
] as const;

function materialToInput(material: Material): MaterialInput {
  return {
    iso_group: material.iso_group,
    k_mach_rough: material.machinability_factor,
    k_mach_finish: material.k_mach_finish ?? material.machinability_factor,
    density_g_cm3: material.density_g_cm3,
    cost_per_kg: material.cost_per_kg,
    scrap_price_per_kg: material.scrap_price_per_kg,
    tool_wear: material.tool_wear ?? "1.00",
  };
}

interface CompletedCalculation {
  request: CalculateRequest;
  token: string;
  attempt: number;
  calculationDone: boolean;
  result: CalculationResult | null;
  ladder: BatchPrice[];
  ladderError: string | null;
  error: string | null;
}

export default function ConstructorPage() {
  const router = useRouter();
  const token = useAuthStore((s) => s.token);
  const hydrated = useAuthStore((s) => s.hydrated);
  const user = useAuthStore((s) => s.user);

  const templateType = useConstructorStore((s) => s.templateType);
  const t1 = useConstructorStore((s) => s.t1);
  const t2 = useConstructorStore((s) => s.t2);
  const t3 = useConstructorStore((s) => s.t3);
  const t4 = useConstructorStore((s) => s.t4);
  const t5 = useConstructorStore((s) => s.t5);
  const features = useConstructorStore((s) => s.features);
  const mode = useConstructorStore((s) => s.mode);
  const scadCode = useConstructorStore((s) => s.scadCode);
  const scadMeta = useConstructorStore((s) => s.scadMeta);
  const scadPreviewCode = useConstructorStore((s) => s.scadPreviewCode);
  const blankStrategy = useConstructorStore((s) => s.blankStrategy);
  const plateDimensionsMm = useConstructorStore((s) => s.plateDimensionsMm);
  const stepHoleReview = useConstructorStore((s) => s.stepHoleReview);
  const stepResidualApproval = useConstructorStore((s) => s.stepResidualApproval);
  const stepToolAccess = useConstructorStore((s) => s.stepToolAccess);
  const setupReference = useConstructorStore((s) => s.setupReference);
  const allowanceMm = useConstructorStore((s) => s.allowanceMm);
  const modelStlId = useConstructorStore((s) => s.modelStlId);
  const modelMeta = useConstructorStore((s) => s.modelMeta);
  const modelRouteDeclarations = useConstructorStore((s) => s.modelRouteDeclarations);
  const scadRouteDeclarations = useConstructorStore((s) => s.scadRouteDeclarations);
  const restoreModelStl = useConstructorStore((s) => s.restoreModelStl);
  const materialId = useConstructorStore((s) => s.materialId);
  const batchSize = useConstructorStore((s) => s.batchSize);
  const marginPercent = useConstructorStore((s) => s.marginPercent);
  const specialToolCost = useConstructorStore((s) => s.specialToolCost);
  const roughness = useConstructorStore((s) => s.surfaceRoughnessRa);
  const calculationMode = useConstructorStore((s) => s.calculationMode);
  const costPolicyVersion = useConstructorStore((s) => s.costPolicyVersion);
  const capacityHorizonDays = useConstructorStore((s) => s.capacityHorizonDays);
  const shaftRouteEdit = useConstructorStore((s) => s.shaftRouteEdit);
  const stockAssortmentId = useConstructorStore((s) => s.stockAssortmentId);
  const setStockAssortmentId = useConstructorStore((s) => s.setStockAssortmentId);
  const stockPurchase = useConstructorStore((s) => s.stockPurchase);
  const setStockPurchase = useConstructorStore((s) => s.setStockPurchase);
  const cooperationSelections = useConstructorStore(
    (s) => s.cooperationSelections,
  );
  const baseline = useConstructorStore((s) => s.baseline);
  const leftTab = useConstructorStore((s) => s.leftTab);
  const setLeftTab = useConstructorStore((s) => s.setLeftTab);
  const blankShape = useConstructorStore((s) => s.blankShape);

  const [materials, setMaterials] = useState<Material[]>([]);
  const [cooperationServices, setCooperationServices] = useState<
    CooperationService[]
  >([]);
  const [completed, setCompleted] = useState<CompletedCalculation | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [capability, setCapability] = useState<boolean | null>(null);
  const [restoreFailure, setRestoreFailure] = useState<{
    id: string;
    message: string;
  } | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    if (!token) {
      router.replace("/login?next=/constructor");
      return;
    }
    if (user && !ALLOWED_ROLES.includes(user.role)) {
      router.replace("/materials");
    }
  }, [hydrated, token, user, router]);

  useEffect(() => {
    if (!token) return;
    apiFetch<Material[]>("/materials", token)
      .then(setMaterials)
      .catch(() => setMaterials([]));
    apiFetch<CooperationService[]>("/cooperation-services", token)
      .then(setCooperationServices)
      .catch(() => setCooperationServices([]));
  }, [token]);

  // OpenSCAD может быть выключен в конфигурации сервера.
  useEffect(() => {
    apiFetch<{ scad_available: boolean }>("/scad/capability", null)
      .then((res) => setCapability(res.scad_available))
      .catch(() => setCapability(false));
  }, []);

  useEffect(() => {
    if (!hydrated || !token || mode !== "MODEL" || !modelStlId || modelMeta) return;
    const controller = new AbortController();
    apiFetch<UploadedStlMeta & { stl_base64: string }>(
      `/scad/upload/${modelStlId}/restore`,
      token,
      { method: "POST", body: modelRouteDeclarations, signal: controller.signal },
    )
      .then(({ stl_base64, ...meta }) => {
        if (controller.signal.aborted) return;
        restoreModelStl(modelStlId, stl_base64, meta);
        setRestoreFailure(null);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setRestoreFailure({
          id: modelStlId,
          message: err instanceof ApiError && err.status === 404
            ? "Файл сохранённой модели недоступен."
            : "Не удалось восстановить модель. Откройте расчёт повторно.",
        });
      });
    return () => controller.abort();
  }, [hydrated, token, mode, modelStlId, modelMeta, modelRouteDeclarations, restoreModelStl]);

  const material = materials.find((m) => m.id === materialId) ?? null;
  const validStl = modelMeta?.valid_for_calculation === true;
  const restoreError = restoreFailure?.id === modelStlId ? restoreFailure.message : null;
  const surfaceRoughnessRa = roughness === "" ? null : Number(roughness);
  const invalidRoughness = surfaceRoughnessRa != null && (
    !Number.isFinite(surfaceRoughnessRa) || surfaceRoughnessRa <= 0 || surfaceRoughnessRa > 25
  );

  const request = useMemo<CalculateRequest | null>(() => {
    if (!material || invalidRoughness) return null;
    if (mode === "MODEL") {
      if (!modelStlId || !validStl) return null;
      const modelFeatures = features
        .filter((feature) => feature.enabled && !isScadCalculationFeature(feature))
        .map((feature) => {
          const { id: _id, enabled: _enabled, origin: _origin, ...rest } =
            feature;
          return rest;
        });
      return {
        project_id: crypto.randomUUID(),
        batch_size: batchSize,
        material: materialToInput(material),
        material_id: material.id,
        ...(blankStrategy === "BAR_OR_PLATE" ? {
          blank_shape: blankShape,
          stock_assortment_id: stockAssortmentId,
          ...(blankShape === "PLATE" && plateDimensionsMm
            ? { plate_dimensions_mm: plateDimensionsMm }
            : {}),
        } : {}),
        base_template: null,
        calculation_mode: calculationMode,
        features: modelFeatures,
        margin_percent: marginPercent,
        special_tool_cost: specialToolCost || "0.00",
        surface_roughness_ra: surfaceRoughnessRa,
        cooperation: Object.entries(cooperationSelections).map(
          ([serviceId, qty]) => ({
            service_id: Number(serviceId),
            qty_override: qty === "" ? null : qty,
          }),
        ),
        blank_strategy: blankStrategy,
        allowance_mm: allowanceMm,
        model_stl_id: modelStlId,
        ...(stepHoleReview && blankStrategy === "BAR_OR_PLATE" && blankShape !== "ROUND"
          ? { step_hole_review: stepHoleReview }
          : {}),
        ...(setupReference ? { setup_reference: setupReference } : {}),
        ...(stepResidualApproval ? { step_residual_approval: stepResidualApproval } : {}),
        ...(stepToolAccess ? { step_tool_access: stepToolAccess } : {}),
        route_declarations: modelRouteDeclarations,
      };
    }
    if (scadPreviewCode !== scadCode || !scadMeta?.valid_for_calculation) return null;
    const activeFeatures: CalculateFeature[] = features
      .filter(isScadCalculationFeature)
      .filter((feature) => feature.enabled)
      .map((feature) => {
        const {
          id: _id,
          enabled: _enabled,
          origin: _origin,
          source_line: _sourceLine,
          source_var: _sourceVar,
          ...rest
        } = feature;
        return rest;
      });
    const baseTemplate = autoTemplateFromScad(
      templateType,
      scadCode,
      scadMeta.bbox_mm,
      { t1, t2, t3, t4, t5 },
      scadMeta.detected_morphology,
    );
    const simpleShaft = baseTemplate?.type === "T1_STEPPED_SHAFT"
      && activeFeatures.length === 0
      && blankShape !== "PLATE"
      && !scadMeta.suggested_route?.gear;
    return {
      project_id: crypto.randomUUID(),
      batch_size: batchSize,
      material: materialToInput(material),
      material_id: material.id,
      stock_assortment_id: stockAssortmentId,
      ...(!simpleShaft ? { blank_shape: blankShape, allowance_mm: allowanceMm } : {}),
      stock_purchase: stockAssortmentId != null && calculationMode === "separate"
        ? stockPurchase
        : undefined,
      base_template: baseTemplate,
      features: activeFeatures,
      margin_percent: marginPercent,
      special_tool_cost: specialToolCost || "0.00",
      surface_roughness_ra: surfaceRoughnessRa,
      calculation_mode: calculationMode,
      cost_policy_version: calculationMode === "separate" ? costPolicyVersion : null,
      capacity_horizon_days: calculationMode === "separate" ? capacityHorizonDays : undefined,
      shaft_route_edit: simpleShaft ? shaftRouteEdit : null,
      cooperation: Object.entries(cooperationSelections).map(
        ([serviceId, qty]) => ({
          service_id: Number(serviceId),
          qty_override: qty === "" ? null : qty,
        }),
      ),
      scad_code: scadCode,
      route_declarations: scadRouteDeclarations,
    };
  }, [
    material,
    templateType,
    t1,
    t2,
    t3,
    t4,
    t5,
    features,
    batchSize,
    marginPercent,
    specialToolCost,
    surfaceRoughnessRa,
    invalidRoughness,
    calculationMode,
    costPolicyVersion,
    capacityHorizonDays,
    shaftRouteEdit,
    stockAssortmentId,
    stockPurchase,
    cooperationSelections,
    scadCode,
    scadMeta,
    scadPreviewCode,
    mode,
    validStl,
    modelStlId,
    modelRouteDeclarations,
    scadRouteDeclarations,
    blankStrategy,
    plateDimensionsMm,
    stepHoleReview,
    stepResidualApproval,
    stepToolAccess,
    setupReference,
    allowanceMm,
    blankShape,
  ]);

  const current = completed?.request === request
    && completed.token === token
    && completed.attempt === attempt
    ? completed
    : null;
  const result = current?.result ?? null;
  const loading = Boolean(request && token && !current?.calculationDone);
  const shaft = result?.report?.stepped_shaft;
  const meshRoute = result?.report?.mesh_route;
  const stockComparison = result?.report?.stock_comparison;
  const procurement = result?.report?.stock_procurement;
  useEffect(() => {
    if (!shaft && !meshRoute) return;
    const { setCalculatedRoute } = useConstructorStore.getState();
    setCalculatedRoute(shaft ? shaftSuggestedRoute(shaft) : meshRoute ?? null);
    return () => setCalculatedRoute(null);
  }, [shaft, meshRoute]);

  useEffect(() => {
    if (!request || !token) return;
    const controller = new AbortController();
    const initial: CompletedCalculation = {
      request, token, attempt, calculationDone: false,
      result: null, ladder: [], ladderError: null, error: null,
    };
    function complete(update: Partial<CompletedCalculation>) {
      if (controller.signal.aborted) return;
      setCompleted((previous) => {
        const sameRequest = previous?.request === request && previous.token === token && previous.attempt === attempt;
        return { ...(sameRequest ? previous : initial), ...update };
      });
    }
    const timer = setTimeout(() => {
      const options = { method: "POST", body: request, signal: controller.signal };
      apiFetch<CalculationResult>("/calculate/25d-feature", token, options)
        .then((result) => complete({ result, calculationDone: true }))
        .catch((err: unknown) => complete({
          calculationDone: true,
          error: isServerUnreachable(err)
            ? SERVER_UNREACHABLE_MESSAGE
            : err instanceof ApiError ? err.message : "Ошибка расчёта, проверьте параметры",
        }));
      apiFetch<BatchPrice[]>("/calculate/25d-feature/ladder", token, options)
        .then((ladder) => complete({ ladder }))
        .catch((err: unknown) => {
          complete({ ladderError: err instanceof ApiError ? err.message : "Ошибка расчёта тиражей." });
        });
    }, 400);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [request, token, attempt]);

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-muted/20">
      <TopContextBar
        materials={materials}
        request={request}
        result={result}
        baseline={baseline}
        loading={loading}
        onRecalculate={() => setAttempt((previous) => previous + 1)}
      />

      <main className="flex min-h-0 flex-1 overflow-hidden">
        {/* 2. Левый док: вкладки способов задания геометрии */}
        <div className="flex h-full min-h-0 w-72 shrink-0 flex-col overflow-hidden border-r bg-background xl:w-80 2xl:w-96">
          <div className="grid shrink-0 grid-cols-4 border-b">
            {LEFT_TABS.map((tab) => (
              <button
                key={tab.value}
                type="button"
                onClick={() => setLeftTab(tab.value)}
                className={`px-1 py-2 text-xs font-medium transition-colors ${
                  leftTab === tab.value
                    ? "border-b-2 border-zinc-900 text-zinc-900"
                    : "text-zinc-500 hover:bg-zinc-50"
                }`}
              >
                {tab.label}
              </button>
            ))}
            <Link
              href="/constructor/cad"
              prefetch={false}
              className="bg-primary px-1 py-2 text-center text-xs font-medium text-primary-foreground hover:bg-primary/80"
            >
              Новая деталь
            </Link>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            <DrawingUpload />
            {request?.material_id != null && (shaft || stockComparison || loading || stockAssortmentId != null) && (
              <details className="mb-3 rounded-md border bg-zinc-50/60 p-2.5 text-sm">
                <summary className="cursor-pointer font-medium">Сравнить заготовки</summary>
                <div className="mt-2 space-y-2">
                  {stockComparison ? (
                    <StockComparison comparison={stockComparison} onSelect={(variant) => {
                      setStockAssortmentId(variant.assortment_id);
                      setStockPurchase(variant.stock_purchase ?? null);
                    }} />
                  ) : loading ? <p role="status" className="text-xs text-zinc-600">Пересчёт заготовки…</p> : stockAssortmentId != null && (
                    <Button type="button" size="xs" variant="outline" onClick={() => setStockAssortmentId(null)}>Вернуться к расчётному кругу</Button>
                  )}
                  {!loading && !stockComparison?.variants.some((variant) => variant.assortment_id != null) && (
                    <Link href="/materials" className="block text-xs text-sky-800 underline underline-offset-2">Открыть сортамент материала</Link>
                  )}
                </div>
              </details>
            )}
            {(shaft || (request?.stock_assortment_id != null && (procurement || stockPurchase))) && (
              <details className="mb-3 rounded-md border bg-zinc-50/60 p-2.5 text-sm">
                <summary className="cursor-pointer font-medium">Раскрой и закупка</summary>
                <div className="mt-2 space-y-2">
                  {procurement ? (
                    <>
                      <StockProcurement report={procurement} onSelect={calculationMode === "separate" ? setStockPurchase : undefined} />
                      {calculationMode === "integral" && <p className="text-xs text-zinc-600">Применить способ закупки к смете можно в раздельном режиме.</p>}
                    </>
                  ) : loading ? <p role="status" className="text-xs text-zinc-600">Пересчёт закупки…</p> : (
                    <>
                      {request?.stock_assortment_id == null
                        ? <p className="text-xs text-zinc-600">Выберите круг из сортамента в разделе «Сравнить заготовки».</p>
                        : (
                          <p className="text-xs text-zinc-600">
                            Для выбранного круга заполните условия закупки в{" "}
                            <Link href="/materials" className="text-sky-800 underline underline-offset-2">сортаменте материала</Link>.
                          </p>
                        )}
                      {stockPurchase && <Button type="button" size="xs" variant="outline" onClick={() => setStockPurchase(null)}>Вернуть расчёт по кг</Button>}
                    </>
                  )}
                </div>
              </details>
            )}
            {leftTab === "tree" && <FeatureTree result={result} />}
            {leftTab === "scad" && <ScadPanel showAllowance={request?.blank_shape != null} />}
            {leftTab === "model" && (
              <ModelPanel restoreError={restoreError} calculatedRecognition={result?.report?.recognition} />
            )}
          </div>
        </div>

        {/* 3. Центральный холст: вьюпорт на всё свободное место + HUD */}
        <div className="relative flex min-w-0 flex-1 flex-col overflow-hidden">
          <Viewport25d result={result} capability={capability} />
        </div>

        {/* 4. Правый док экономики: KPI + вкладки аналитики */}
        <EconomicsDock
          result={result}
          loading={loading}
          error={invalidRoughness ? "Укажите Ra больше 0 и не выше 25 мкм." : current?.error ?? null}
          invalidRoughness={invalidRoughness}
          ladder={current?.ladder ?? []}
          ladderError={current?.ladderError}
          requiresGeometry={Boolean(material && !request)}
          batchSize={batchSize}
          request={request}
          materialName={material?.grade}
          baseline={baseline}
          cooperationServices={cooperationServices}
          token={token}
          onRecalculate={() => setAttempt((previous) => previous + 1)}
        />
      </main>
    </div>
  );
}
