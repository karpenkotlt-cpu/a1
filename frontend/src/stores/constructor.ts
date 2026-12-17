"use client";

import { create } from "zustand";
import { persist } from "zustand/middleware";

import { DEFAULT_CAPACITY_HORIZON_DAYS } from "@/lib/capacity";
import type {
  BaselineSnapshot,
  BlankShape,
  BlankStrategy,
  CalculateRequest,
  ConstructorFeature,
  ConstructorMode,
  LeftTab,
  PlateDimensions,
  RecognizedRouteFeature,
  RouteDeclarations,
  RightTab,
  ScadPreviewMeta,
  SetupReference,
  StepHoleReview,
  StepResidualApproval,
  StepToolAccessPlan,
  StepReviewSelection,
  SuggestedRoute,
  T1Dimensions,
  T2Dimensions,
  T3Dimensions,
  T4Dimensions,
  T5Dimensions,
  TemplateType,
  UploadedStlMeta,
  ViewportMode,
} from "@/lib/constructor-types";
import { generateScadFromStore } from "@/lib/scadGenerator";
import { extractScadFeatures, linkScadParamsToRoute } from "@/lib/scadFeatureExtractor";
import { isScadCalculationFeature, synchronizeScadFeatures } from "@/lib/feature-auto";
import { sameStockPurchase, type StockPurchaseSelection } from "@/lib/stock-procurement";
import type { DrawingDocument } from "@/lib/types";

/** Выбранные услуги кооперации: service_id → кол-во ("" = авто по единице). */
export type CooperationSelections = Record<number, string>;

/** Форма заготовки для SCAD-режима (Ф3): AUTO — по морфологии кода,
 * ROUND — принудительно круг ГОСТ, PLATE — принудительно плита. */

interface DrawingSelection {
  userId: number;
  document: DrawingDocument;
}

interface ConstructorState {
  templateType: TemplateType;
  t1: T1Dimensions;
  t2: T2Dimensions;
  t3: T3Dimensions;
  t4: T4Dimensions;
  t5: T5Dimensions;
  features: ConstructorFeature[];
  /** Исключения из распознавания, сохранённые в старых черновиках. */
  dismissedAuto: string[];
  materialId: number | null;
  batchSize: number;
  marginPercent: string;
  specialToolCost: string;
  surfaceRoughnessRa: string;
  calculationMode: NonNullable<CalculateRequest["calculation_mode"]>;
  costPolicyVersion: number | null;
  capacityHorizonDays: number;
  shaftRouteEdit: CalculateRequest["shaft_route_edit"];
  stockAssortmentId: number | null;
  stockPurchase: StockPurchaseSelection | null;
  cooperationSelections: CooperationSelections;
  mode: ConstructorMode;
  scadCode: string;
  /** Кэш последнего превью (не персистится: STL тяжёлый). */
  scadStl: string | null;
  scadPreviewCode: string | null;
  scadMeta: ScadPreviewMeta | null;
  scadError: string | null;
  /** --- Система определения этапов: маршрут КТЭ из превью/загрузки
   * STL (SequenceEngine; UI-состояние, не персистится) --- */
  suggestedRoute: SuggestedRoute | null;
  setCalculatedRoute: (route: SuggestedRoute | null) => void;
  hoveredRouteFeature: RecognizedRouteFeature | null;
  selectedRouteFeature: RecognizedRouteFeature | null;
  routeCutRequest: { feature: RecognizedRouteFeature; ref: string } | null;
  residualSetupOperationId: string | null;
  stepReviewSelection: StepReviewSelection;
  setStepReviewSelection: (selection: StepReviewSelection) => void;
  scadRouteDeclarations: RouteDeclarations | null;
  modelRouteDeclarations: RouteDeclarations | null;
  setScadRouteDeclarations: (declarations: RouteDeclarations | null) => void;
  setModelRoute: (
    id: string,
    route: SuggestedRoute | null,
    declarations: RouteDeclarations,
  ) => void;
  setHoveredRouteFeature: (feature: RecognizedRouteFeature | null) => void;
  toggleRouteFeatureSelection: (feature: RecognizedRouteFeature) => void;
  showRouteCut: (feature: RecognizedRouteFeature, setupOperationId?: string) => void;
  hideRouteCut: () => void;
  clearRouteHighlight: () => void;
  /** --- MODEL-режим (план замены шаблонов на модели, M4) --- */
  blankStrategy: BlankStrategy;
  allowanceMm: number;
  plateDimensionsMm: PlateDimensions | null;
  stepHoleReview: StepHoleReview | null;
  stepResidualApproval: StepResidualApproval | null;
  stepToolAccess: StepToolAccessPlan | null;
  setupReference: SetupReference | null;
  modelStlId: string | null;
  /** base64 загруженного STL для локального рендера (не персистится). */
  modelStlBase64: string | null;
  modelMeta: UploadedStlMeta | null;
  /** --- P2 «Что-если»: зафиксированный базовый вариант (персистится) --- */
  baseline: BaselineSnapshot | null;
  pinBaseline: (snapshot: BaselineSnapshot) => void;
  unpinBaseline: () => void;
  /** --- P3: выделенный конструктивный элемент (вьюпорт↔дерево↔цена).
   * UI-состояние, не персистится. */
  selectedFeatureId: string | null;
  setSelectedFeatureId: (id: string | null) => void;
  /** --- CAD-Workbench: название детали (дефолт имени КП), персистится --- */
  partName: string;
  setPartName: (name: string) => void;
  drawing: DrawingSelection | null;
  setDrawing: (drawing: DrawingSelection | null) => void;
  drawingUploadPending: boolean;
  setDrawingUploadPending: (pending: boolean) => void;
  /** --- Ф3: отображение контейнера заготовки во вьюпорте (UI, не
   * персистится) и форма заготовки SCAD-режима (персистится). */
  blankVisible: boolean;
  setBlankVisible: (visible: boolean) => void;
  blankShape: BlankShape;
  setBlankShape: (shape: BlankShape) => void;
  /** Элемент под курсором: подсветка «чертёж ↔ дерево ↔ смета»
   * (UI-состояние, не персистится). */
  hoveredFeatureId: string | null;
  setHoveredFeature: (id: string | null) => void;
  /** Активная вкладка левого дока геометрии (синхронизирована с mode). */
  leftTab: LeftTab;
  setLeftTab: (tab: LeftTab) => void;
  /** Активная вкладка правого дока экономики. */
  rightTab: RightTab;
  setRightTab: (tab: RightTab) => void;
  calculationView: "charges" | "plan";
  setCalculationView: (view: "charges" | "plan") => void;
  /** Режим центрального вьюпорта: 2.5D-чертёж / 3D / рядом. */
  viewportMode: ViewportMode;
  setViewportMode: (mode: ViewportMode) => void;
  setMaterialId: (materialId: number | null) => void;
  setBatchSize: (batchSize: number) => void;
  setMarginPercent: (marginPercent: string) => void;
  setSpecialToolCost: (specialToolCost: string) => void;
  setSurfaceRoughnessRa: (value: string) => void;
  setCalculationMode: (value: NonNullable<CalculateRequest["calculation_mode"]>) => void;
  setCostPolicyVersion: (value: number | null) => void;
  setCapacityHorizonDays: (days: number) => void;
  setShaftRouteEdit: (route: CalculateRequest["shaft_route_edit"]) => void;
  setStockAssortmentId: (stockAssortmentId: number | null) => void;
  setStockPurchase: (selection: StockPurchaseSelection | null) => void;
  toggleCooperation: (serviceId: number) => void;
  setCooperationQty: (serviceId: number, qty: string) => void;
  setMode: (mode: ConstructorMode) => void;
  setScadCode: (scadCode: string) => void;
  setScadPreview: (code: string, stlBase64: string, meta: ScadPreviewMeta) => void;
  setScadError: (error: string | null) => void;
  setBlankStrategy: (strategy: BlankStrategy) => void;
  setAllowanceMm: (mm: number) => void;
  setPlateDimensionsMm: (dimensions: PlateDimensions | null) => void;
  setStepHoleReview: (review: StepHoleReview | null) => void;
  setStepResidualApproval: (approval: StepResidualApproval) => void;
  setStepToolAccess: (plan: StepToolAccessPlan | null) => void;
  setSetupReference: (reference: SetupReference | null) => void;
  setModelStl: (
    id: string,
    base64: string,
    meta: UploadedStlMeta,
    transfer?: {
      preserveStock: boolean;
      keepScad: boolean;
      fromScad: boolean;
      newPart?: boolean;
    },
  ) => void;
  restoreModelStl: (id: string, base64: string, meta: UploadedStlMeta) => void;
  applyPreparedStep: (previousId: string, base64: string, meta: UploadedStlMeta) => void;
  clearModelStl: () => void;
  hydrateFromRequest: (
    request: CalculateRequest,
    materialId: number | null,
    baseline?: BaselineSnapshot | null,
    routeDeclarations?: RouteDeclarations | null,
    drawing?: DrawingSelection | null,
  ) => void;
}

const clearedRouteHighlight = {
  hoveredRouteFeature: null,
  selectedRouteFeature: null,
  routeCutRequest: null,
  residualSetupOperationId: null,
};

export function selectActiveRouteFeature(state: ConstructorState) {
  return state.selectedRouteFeature ?? state.hoveredRouteFeature;
}

function routeOnSourceChange(state: ConstructorState, mode: ConstructorMode) {
  const isModel = mode === "MODEL";
  if (isModel === (state.mode === "MODEL")) return {};
  return {
    suggestedRoute: (isModel ? state.modelMeta : state.scadMeta)?.suggested_route ?? null,
    stepReviewSelection: null,
    ...clearedRouteHighlight,
  };
}

const DOCX_T2: T2Dimensions = {
  outer_steps: [
    { diameter: 160, length: 20 },
    { diameter: 100, length: 60 },
  ],
  inner_steps: [
    { diameter: 72, length: 35 },
    { diameter: 60, length: 45 },
  ],
};

/** Персистим только данные черновика; кэши превью/STL — в памяти сессии. */
type ConstructorPersisted = Pick<
  ConstructorState,
  | "templateType"
  | "t1"
  | "t2"
  | "t3"
  | "t4"
  | "t5"
  | "features"
  | "dismissedAuto"
  | "materialId"
  | "batchSize"
  | "marginPercent"
  | "specialToolCost"
  | "surfaceRoughnessRa"
  | "calculationMode"
  | "costPolicyVersion"
  | "capacityHorizonDays"
  | "shaftRouteEdit"
  | "stockAssortmentId"
  | "stockPurchase"
  | "cooperationSelections"
  | "mode"
  | "scadCode"
  | "scadRouteDeclarations"
  | "modelRouteDeclarations"
  | "blankStrategy"
  | "plateDimensionsMm"
  | "stepHoleReview"
  | "stepResidualApproval"
  | "stepToolAccess"
  | "setupReference"
  | "allowanceMm"
  | "modelStlId"
  | "baseline"
  | "partName"
  | "leftTab"
  | "blankShape"
>;

export const useConstructorStore = create<ConstructorState>()(
  persist<ConstructorState, [], [], ConstructorPersisted>(
    (set, _get, store) => ({
      templateType: "T2_BUSHING",
      t1: { steps: [{ diameter: 50, length: 100 }] },
      t2: DOCX_T2,
      t3: { outer_diameter: 200, thickness: 30, center_hole_diameter: 60 },
      t4: { length: 200, width: 100, height: 40 },
      t5: { length: 200, width: 100, height: 60, removal_ratio: 0.6 },
      features: [],
      dismissedAuto: [],
      materialId: null,
      batchSize: 20,
      marginPercent: "35.00",
      specialToolCost: "0.00",
      surfaceRoughnessRa: "",
      calculationMode: "integral",
      costPolicyVersion: null,
      capacityHorizonDays: DEFAULT_CAPACITY_HORIZON_DAYS,
      shaftRouteEdit: null,
      stockAssortmentId: null,
      stockPurchase: null,
      cooperationSelections: {},
      mode: "MODEL",
      scadCode: "",
      scadStl: null,
      scadPreviewCode: null,
      scadMeta: null,
      scadError: null,
      blankStrategy: "BAR_OR_PLATE",
      plateDimensionsMm: null,
      stepHoleReview: null,
      stepResidualApproval: null,
      stepToolAccess: null,
      setupReference: null,
      allowanceMm: 3,
      modelStlId: null,
      modelStlBase64: null,
      modelMeta: null,
      baseline: null,
      selectedFeatureId: null,
      partName: "",
      hoveredFeatureId: null,
      leftTab: "model",
      blankVisible: true,
      blankShape: "AUTO",
      /** Авто-этапы обработки (Система определения этапов): приходит с
       * превью/загрузкой STL, не персистится. */
      suggestedRoute: null,
      setCalculatedRoute: (route) => set((state) => {
        const preview = state.mode === "MODEL" ? state.modelMeta : state.scadMeta;
        const next = route
          ? { ...route, route_source: "calculation" as const }
          : preview?.suggested_route ?? null;
        if (state.suggestedRoute === next) return state;
        return {
          suggestedRoute: next && route && state.mode !== "MODEL" && state.scadCode
            ? linkScadParamsToRoute(next, state.scadCode)
            : next,
          ...clearedRouteHighlight,
        };
      }),
      ...clearedRouteHighlight,
      stepReviewSelection: null,
      setStepReviewSelection: (stepReviewSelection) => set((state) => {
        if (stepReviewSelection != null) {
          const recognition = state.modelMeta?.recognition;
          if (state.mode !== "MODEL" || recognition?.source.format !== "step") return state;
          if (Array.isArray(stepReviewSelection)) {
            const known = new Set(recognition.source.face_triangle_ranges?.map(([id]) => id));
            if (!stepReviewSelection.length || !stepReviewSelection.every((id) => known.has(id))) {
              return state;
            }
          } else {
            const faces = recognition.step_inspection?.unresolved_face_ids;
            if (!faces?.length || (stepReviewSelection !== "all" && !faces.includes(stepReviewSelection))) {
              return state;
            }
          }
        }
        return { ...clearedRouteHighlight, stepReviewSelection };
      }),
      scadRouteDeclarations: null,
      modelRouteDeclarations: null,
      setScadRouteDeclarations: (scadRouteDeclarations) => set({ scadRouteDeclarations }),
      setModelRoute: (id, suggestedRoute, modelRouteDeclarations) => set((state) => {
        if (state.modelStlId !== id || state.mode !== "MODEL") return state;
        return {
          suggestedRoute,
          modelRouteDeclarations,
          ...clearedRouteHighlight,
          modelMeta: state.modelMeta
            ? { ...state.modelMeta, suggested_route: suggestedRoute }
            : null,
        };
      }),
      setHoveredRouteFeature: (feature) => set((state) => {
        const route = state.suggestedRoute;
        if (feature && (
          state.selectedRouteFeature || state.stepReviewSelection != null
          || !route?.features.includes(feature)
        )) {
          return state;
        }
        return state.hoveredRouteFeature === feature ? state : { hoveredRouteFeature: feature };
      }),
      toggleRouteFeatureSelection: (feature) => set((state) => {
        if (!state.suggestedRoute?.features.includes(feature)) return state;
        return {
          ...clearedRouteHighlight,
          selectedRouteFeature: state.selectedRouteFeature === feature ? null : feature,
          stepReviewSelection: null,
        };
      }),
      showRouteCut: (feature, setupOperationId) => set((state) => {
        const route = state.suggestedRoute;
        if (!route?.cut_ref || !route.features.includes(feature)
          || !(Number(feature.exact_volume_mm3) > 0)) return state;
        if (setupOperationId && (state.mode !== "MODEL" || route.route_source !== "calculation"
          || feature.operation_code !== "review")) return state;
        const current = state.routeCutRequest;
        const reuseCut = current?.feature === feature && current.ref === route.cut_ref
          && state.residualSetupOperationId !== (setupOperationId ?? null);
        return {
          ...clearedRouteHighlight,
          selectedRouteFeature: feature,
          stepReviewSelection: null,
          routeCutRequest: reuseCut ? current : { feature, ref: route.cut_ref },
          residualSetupOperationId: setupOperationId ?? null,
        };
      }),
      hideRouteCut: () => set({ routeCutRequest: null, residualSetupOperationId: null }),
      clearRouteHighlight: () => set({ ...clearedRouteHighlight, stepReviewSelection: null }),
      setBlankVisible: (blankVisible) => set({ blankVisible }),
      setBlankShape: (blankShape) => set((state) => ({
        blankShape,
        plateDimensionsMm: blankShape === "PLATE" ? state.plateDimensionsMm : null,
        shaftRouteEdit: state.blankShape === blankShape ? state.shaftRouteEdit : null,
        stockAssortmentId: state.blankShape === blankShape ? state.stockAssortmentId : null,
        stockPurchase: state.blankShape === blankShape ? state.stockPurchase : null,
      })),
      rightTab: "breakdown",
      calculationView: "charges",
      setCalculationView: (calculationView) => set({ calculationView }),
      viewportMode: "3d",
      setPartName: (partName) => set({ partName }),
      setHoveredFeature: (id) => set({ hoveredFeatureId: id }),
      setRightTab: (rightTab) => set({ rightTab }),
      setViewportMode: (viewportMode) => set({ viewportMode }),
      setMaterialId: (materialId) => set((state) => (
        materialId !== state.materialId && state.stockAssortmentId != null
          ? { materialId, stockAssortmentId: null, stockPurchase: null, shaftRouteEdit: null, ...clearedRouteHighlight }
          : { materialId }
      )),
      setBatchSize: (batchSize) => set({ batchSize }),
      setMarginPercent: (marginPercent) => set({ marginPercent }),
      setSpecialToolCost: (specialToolCost) => set({ specialToolCost }),
      setSurfaceRoughnessRa: (surfaceRoughnessRa) => set({ surfaceRoughnessRa }),
      setCalculationMode: (calculationMode) => set((state) => (
        calculationMode === "integral" && state.stockPurchase
          ? { calculationMode, stockPurchase: null, shaftRouteEdit: null, ...clearedRouteHighlight }
          : { calculationMode }
      )),
      setCostPolicyVersion: (costPolicyVersion) => set({ costPolicyVersion }),
      setCapacityHorizonDays: (capacityHorizonDays) => set({ capacityHorizonDays }),
      setShaftRouteEdit: (shaftRouteEdit) => set({ shaftRouteEdit }),
      setStockAssortmentId: (stockAssortmentId) => set((state) => (
        state.stockAssortmentId === stockAssortmentId
          ? state
          : { stockAssortmentId, stockPurchase: null, shaftRouteEdit: null, ...clearedRouteHighlight }
      )),
      setStockPurchase: (stockPurchase) => set((state) => {
        if (sameStockPurchase(state.stockPurchase, stockPurchase)) return state;
        return state.stockPurchase?.mode === stockPurchase?.mode
          ? { stockPurchase }
          : { stockPurchase, shaftRouteEdit: null, ...clearedRouteHighlight };
      }),
      toggleCooperation: (serviceId) =>
        set((state) => {
          const next = { ...state.cooperationSelections };
          if (serviceId in next) {
            delete next[serviceId];
          } else {
            next[serviceId] = "";
          }
          return { cooperationSelections: next };
        }),
      setCooperationQty: (serviceId, qty) =>
        set((state) => ({
          cooperationSelections: {
            ...state.cooperationSelections,
            [serviceId]: qty,
          },
        })),
      /** Вкладка левого дока задаёт источник геометрии (mode);
       * «Дерево» работает в любом режиме и mode не меняет.
       * (TEMPLATE-вкладки больше нет — «правки.md», Блок 1.) */
      setLeftTab: (tab) =>
        set((state) => {
          const mode =
            tab === "scad"
              ? state.mode === "SCAD_RAW_CODE"
                ? "SCAD_RAW_CODE"
                : "SCAD_CUSTOMIZER"
              : tab === "model"
                ? "MODEL"
                : state.mode;
          return { leftTab: tab, mode, ...routeOnSourceChange(state, mode) };
        }),
      /** Смена режима (программная/гидрация) подтягивает вкладку дока. */
      setMode: (mode) =>
        set((state) => ({
          mode,
          ...routeOnSourceChange(state, mode),
          leftTab:
            mode === "MODEL"
              ? "model"
              : state.leftTab === "model"
                ? "scad"
                : state.leftTab,
        })),
      setScadCode: (scadCode) => set((state) => ({
        scadCode,
        scadRouteDeclarations: null,
        shaftRouteEdit: state.scadCode.trim() === scadCode.trim() ? state.shaftRouteEdit : null,
        stockAssortmentId: state.scadCode.trim() === scadCode.trim() ? state.stockAssortmentId : null,
        stockPurchase: state.scadCode.trim() === scadCode.trim() ? state.stockPurchase : null,
      })),
      setScadPreview: (code, stlBase64, meta) =>
        set((state) => {
          if (state.mode === "MODEL" || state.scadCode !== code) return state;
          // Parameter Linker: приоритет маршрута бэкенда + метаданные
          // переменных OpenSCAD для подсветки «операция ↔ код»
          const suggestedRoute = meta.suggested_route && code
            ? linkScadParamsToRoute(meta.suggested_route, code)
            : meta.suggested_route ?? null;
          return {
            features: synchronizeScadFeatures(state.features, extractScadFeatures(code), state.dismissedAuto),
            scadStl: stlBase64,
            scadPreviewCode: code,
            scadMeta: { ...meta, suggested_route: suggestedRoute },
            scadError: null,
            suggestedRoute,
            ...clearedRouteHighlight,
          };
        }),
      setScadError: (scadError) => set({ scadError, scadPreviewCode: null }),
      setBlankStrategy: (blankStrategy) => set((state) => ({
        blankStrategy,
        ...(blankStrategy !== state.blankStrategy
          ? { stockAssortmentId: null, stockPurchase: null, plateDimensionsMm: null }
          : {}),
      })),
      setAllowanceMm: (allowanceMm) => set({ allowanceMm }),
      setPlateDimensionsMm: (plateDimensionsMm) => set({ plateDimensionsMm, ...clearedRouteHighlight }),
      setStepHoleReview: (stepHoleReview) => set({ stepHoleReview }),
      setStepResidualApproval: (stepResidualApproval) => set({ stepResidualApproval }),
      setStepToolAccess: (stepToolAccess) => set({ stepToolAccess }),
      setSetupReference: (setupReference) => set({ setupReference }),
      setModelStl: (id, base64, meta, transfer) =>
        set((previous) => {
          const replacesPart = transfer?.newPart && Boolean(previous.modelStlId || previous.scadCode.trim());
          const state = replacesPart ? store.getInitialState() : previous;
          const switchToModel = meta.cad_revision_id === id && !transfer?.keepScad;
          const features = state.features.filter(isScadCalculationFeature);
          return {
            ...(replacesPart ? state : {}),
            modelStlId: id,
            modelStlBase64: base64,
            modelMeta: meta,
            plateDimensionsMm: state.modelStlId === id && transfer?.preserveStock
              ? state.plateDimensionsMm : null,
            stepHoleReview: state.modelStlId === id ? state.stepHoleReview : null,
            stepResidualApproval: state.modelStlId === id ? state.stepResidualApproval : null,
            stepToolAccess: state.modelStlId === id ? state.stepToolAccess : null,
            setupReference: state.modelStlId === id ? state.setupReference : null,
            stepReviewSelection: null,
            modelRouteDeclarations: meta.route_declarations ?? null,
            ...(!transfer?.preserveStock ? {
              stockAssortmentId: null,
              stockPurchase: null,
              blankShape: "AUTO" as const,
            } : {}),
            ...(transfer?.fromScad || state.blankStrategy === "REWORK_ONLY"
              ? { blankStrategy: "BAR_OR_PLATE" as const }
              : {}),
            ...(features.length !== state.features.length ? { features } : {}),
            ...(switchToModel ? { mode: "MODEL" as const, leftTab: "model" as const } : {}),
            ...(switchToModel || state.mode === "MODEL" ? {
              scadError: null,
              suggestedRoute: meta.suggested_route ?? null,
              selectedFeatureId: null,
              hoveredFeatureId: null,
              ...clearedRouteHighlight,
            } : {}),
          };
        }),
      restoreModelStl: (id, base64, meta) =>
        set((state) => {
          if (state.modelStlId !== id || state.mode !== "MODEL") return state;
          return {
            modelStlBase64: base64,
            modelMeta: meta,
            stepReviewSelection: null,
            modelRouteDeclarations: meta.route_declarations ?? state.modelRouteDeclarations,
            suggestedRoute: meta.suggested_route ?? null,
            ...clearedRouteHighlight,
          };
        }),
      applyPreparedStep: (previousId, base64, meta) => set((state) => {
        const previous = state.modelMeta?.recognition?.source;
        const next = meta.recognition?.source;
        if (state.modelStlId !== previousId || state.mode !== "MODEL"
          || previous?.format !== "step" || next?.format !== "step"
          || previous.revision_sha256 !== next.revision_sha256
          || previous.assembly_position?.occurrence_id !== next.assembly_position?.occurrence_id) {
          return state;
        }
        return {
          modelStlId: meta.stl_id,
          modelStlBase64: base64,
          modelMeta: meta,
          suggestedRoute: meta.suggested_route ?? null,
          stepHoleReview: previous.mesh_sha256 === next.mesh_sha256 ? state.stepHoleReview : null,
          stepResidualApproval: null,
          stepReviewSelection: null,
          ...clearedRouteHighlight,
        };
      }),
      clearModelStl: () =>
        set((state) => ({
          modelStlId: null,
          modelStlBase64: null,
          modelMeta: null,
          plateDimensionsMm: null,
          stepHoleReview: null,
          stepResidualApproval: null,
          setupReference: null,
          stepToolAccess: null,
          stepReviewSelection: null,
          modelRouteDeclarations: null,
          features: state.features.filter(isScadCalculationFeature),
          blankStrategy: state.blankStrategy === "REWORK_ONLY" ? "BAR_OR_PLATE" : state.blankStrategy,
          ...(state.mode === "MODEL" ? {
            suggestedRoute: null,
            selectedFeatureId: null,
            hoveredFeatureId: null,
            ...clearedRouteHighlight,
          } : {}),
        })),
      pinBaseline: (snapshot) => set({ baseline: snapshot }),
      unpinBaseline: () => set({ baseline: null }),
      setSelectedFeatureId: (id) => set({ selectedFeatureId: id }),
      drawing: null,
      setDrawing: (drawing) => set({ drawing }),
      drawingUploadPending: false,
      setDrawingUploadPending: (drawingUploadPending) => set({ drawingUploadPending }),
      hydrateFromRequest: (request, materialId, baseline = null, routeDeclarations = null, drawing = null) => {
        const templateType = request.base_template?.type ?? "T4_PLATE";
        const dimensions = request.base_template?.dimensions;
        const isModel = request.base_template == null;
        set((state) => {
          const nextT1 = templateType === "T1_STEPPED_SHAFT"
            ? ((dimensions ?? state.t1) as T1Dimensions)
            : state.t1;
          const nextT2 = templateType === "T2_BUSHING"
            ? ((dimensions ?? state.t2) as T2Dimensions)
            : state.t2;
          const nextT3 = templateType === "T3_FLANGE"
            ? ((dimensions ?? state.t3) as T3Dimensions)
            : state.t3;
          const nextT4 = templateType === "T4_PLATE"
            ? ((dimensions ?? state.t4) as T4Dimensions)
            : state.t4;
          const nextT5 = templateType === "T5_HOUSING"
            ? ((dimensions ?? state.t5) as T5Dimensions)
            : state.t5;
          const hydratedFeatures = request.features.map(
            (feature) =>
              ({
                ...feature,
                id: crypto.randomUUID(),
                enabled: true,
              }) as ConstructorFeature,
          );
          // Старое TEMPLATE-КП (без scad_code): код генерируется из
          // гидрированных размеров — конструктор сразу живёт в SCAD
          // («правки.md», Блок 1); SCAD-КП открывается в режиме кода,
          // MODEL-КП (base_template=null) — в режиме 3D-модели
          const generatedCode =
            !isModel && !request.scad_code
              ? generateScadFromStore({
                  templateType,
                  t1: nextT1,
                  t2: nextT2,
                  t3: nextT3,
                  t4: nextT4,
                  t5: nextT5,
                  features: hydratedFeatures,
                })
              : "";
          return {
            templateType,
            t1: nextT1,
            t2: nextT2,
            t3: nextT3,
            t4: nextT4,
            t5: nextT5,
            features: hydratedFeatures,
            materialId,
            batchSize: request.batch_size,
            marginPercent: request.margin_percent,
            specialToolCost: request.special_tool_cost ?? "0.00",
            surfaceRoughnessRa: String(request.surface_roughness_ra ?? ""),
            calculationMode: request.calculation_mode ?? "integral",
            costPolicyVersion: request.cost_policy_version ?? null,
            capacityHorizonDays: request.capacity_horizon_days ?? DEFAULT_CAPACITY_HORIZON_DAYS,
            shaftRouteEdit: request.shaft_route_edit ?? null,
            stockAssortmentId: request.stock_assortment_id ?? null,
            stockPurchase: request.stock_purchase ?? null,
            cooperationSelections: Object.fromEntries(
              (request.cooperation ?? []).map((line) => [
                line.service_id,
                line.qty_override ?? "",
              ]),
            ),
            mode: isModel
              ? "MODEL"
              : request.scad_code
                ? "SCAD_RAW_CODE"
                : "SCAD_CUSTOMIZER",
            leftTab: isModel ? "model" : "scad",
            scadCode: request.scad_code ?? generatedCode,
            scadStl: null,
            scadPreviewCode: null,
            scadMeta: null,
            scadError: null,
            blankStrategy: request.blank_strategy ?? "BAR_OR_PLATE",
            blankShape: request.blank_shape ?? (request.shaft_route_edit || request.stock_assortment_id ? "ROUND" : "AUTO"),
            allowanceMm: request.allowance_mm ?? 3,
            plateDimensionsMm: request.plate_dimensions_mm ?? null,
            stepHoleReview: request.step_hole_review ?? null,
            stepResidualApproval: request.step_residual_approval ?? null,
            stepToolAccess: request.step_tool_access ?? null,
            setupReference: request.setup_reference ?? null,
            modelStlId: request.model_stl_id ?? null,
            modelStlBase64: null,
            modelMeta: null,
            stepReviewSelection: null,
            scadRouteDeclarations: isModel ? null : (request.route_declarations ?? routeDeclarations),
            modelRouteDeclarations: isModel ? (request.route_declarations ?? routeDeclarations) : null,
            drawing,
            // Базовый вариант: у сохранённого КП — свой снапшот (если был),
            // у нового черновика фиксация сбрасывается
            baseline,
            // Выделение фичи (P3) к другому расчёту не переносится
            selectedFeatureId: null,
            // Авто-этапы придут заново с первым превью/загрузкой STL
            suggestedRoute: null,
            ...clearedRouteHighlight,
          };
        });
      },
    }),
    {
      name: "qcs-constructor",
      version: 12,
      skipHydration: true,
      partialize: (state): ConstructorPersisted => ({
        templateType: state.templateType,
        t1: state.t1,
        t2: state.t2,
        t3: state.t3,
        t4: state.t4,
        t5: state.t5,
        features: state.features,
        dismissedAuto: state.dismissedAuto,
        materialId: state.materialId,
        batchSize: state.batchSize,
        marginPercent: state.marginPercent,
        specialToolCost: state.specialToolCost,
        surfaceRoughnessRa: state.surfaceRoughnessRa,
        calculationMode: state.calculationMode,
        costPolicyVersion: state.costPolicyVersion,
        capacityHorizonDays: state.capacityHorizonDays,
        shaftRouteEdit: state.shaftRouteEdit,
        stockAssortmentId: state.stockAssortmentId,
        stockPurchase: state.stockPurchase,
        cooperationSelections: state.cooperationSelections,
        mode: state.mode,
        scadCode: state.scadCode,
        scadRouteDeclarations: state.scadRouteDeclarations,
        modelRouteDeclarations: state.modelRouteDeclarations,
        blankStrategy: state.blankStrategy,
        allowanceMm: state.allowanceMm,
        plateDimensionsMm: state.plateDimensionsMm,
        stepHoleReview: state.stepHoleReview,
        stepResidualApproval: state.stepResidualApproval,
        stepToolAccess: state.stepToolAccess,
        setupReference: state.setupReference,
        modelStlId: state.modelStlId,
        baseline: state.baseline,
        partName: state.partName,
        leftTab: state.leftTab,
        blankShape: state.blankShape,
      }),
      migrate: (persisted) => {
        // Черновики v1–v5 поднимаются с дефолтами; v6 («правки.md», Блок 1):
        // TEMPLATE-режим исключён — старые черновики переводятся в SCAD
        // (вкладка «Шаблон» → «SCAD»), base64 STL не персистился —
        // MODEL-КП перезагрузит модель по id
        const draft = (persisted ?? {}) as Omit<
          Partial<ConstructorPersisted>,
          "mode" | "leftTab"
        > & {
          mode?: string;
          leftTab?: string;
        };
        const mode: ConstructorMode =
          draft.mode === "SCAD_RAW_CODE" || draft.mode === "MODEL"
            ? draft.mode
            : draft.mode === "TEMPLATE" || draft.mode === "SCAD_CUSTOMIZER" || draft.scadCode?.trim()
              ? "SCAD_CUSTOMIZER"
              : "MODEL";
        const leftTab: LeftTab =
          draft.leftTab === "tree" ? "tree" : mode === "MODEL" ? "model" : "scad";
        return {
          ...draft,
          mode,
          leftTab,
          dismissedAuto: draft.dismissedAuto ?? [],
          blankShape: draft.blankShape ?? "AUTO",
          scadCode: draft.scadCode ?? "",
          scadRouteDeclarations: draft.scadRouteDeclarations ?? null,
          modelRouteDeclarations: draft.modelRouteDeclarations ?? null,
          blankStrategy: draft.blankStrategy ?? "BAR_OR_PLATE",
          allowanceMm: draft.allowanceMm ?? 3,
          plateDimensionsMm: draft.plateDimensionsMm ?? null,
          stepHoleReview: draft.stepHoleReview ?? null,
          stepResidualApproval: draft.stepResidualApproval ?? null,
          stepToolAccess: draft.stepToolAccess ?? null,
          setupReference: draft.setupReference ?? null,
          baseline: draft.baseline ?? null,
          partName: draft.partName ?? "",
        } as ConstructorPersisted;
      },
    },
  ),
);
