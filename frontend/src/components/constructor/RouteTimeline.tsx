"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { AdemTransitionComparison } from "@/components/adem/AdemTransitionComparison";
import { apiFetch } from "@/lib/api";
import { formatRouteDimensions } from "@/lib/route-paint";
import type {
  CalculationResult,
  RecognizedRouteFeature,
  RouteDeclarations,
  StepHoleChoice,
  SuggestedRoute,
} from "@/lib/constructor-types";
import { useAuthStore } from "@/stores/auth";
import { useConstructorStore } from "@/stores/constructor";

/** Короткая подпись кода операции КТЭ (Система определения этапов). */
const ROUTE_OP_TITLES: Record<string, string> = {
  sawing: "Отрезка заготовки",
  facing: "Подрезка торца",
  turning_rough: "Черновое точение",
  turning_finish: "Чистовое точение / канавки",
  drilling: "Сверление",
  hole_milling: "Фрезерование отверстий",
  boring: "Растачивание",
  face_grooving: "Торцевая канавочная выборка",
  milling: "Фрезерование",
  face_milling: "Фрезерование плоскости",
  profile_milling: "Фрезерование контура",
  open_milling: "Фрезерование открытой выборки",
  surface_milling: "Фрезерование поверхности",
  wall_milling: "Фрезерование стенок",
  review: "Требуется проверка",
};

function fmtVolume(mm3: number): string {
  if (mm3 <= 0) return "—";
  if (mm3 < 1000) return `${Math.round(mm3)} мм³`;
  return `${(mm3 / 1000).toFixed(1)} см³`;
}

/** Сводка семейства и предложенной заготовки (§6.3 ТЗ). */
export function routeFamilySummary(route: SuggestedRoute): string {
  if (route.part_family === "rod") {
    return [
      route.gear ? "Зубчатое колесо" : "Тело вращения",
      route.stock_diameter_mm != null && route.stock_length_mm != null
        ? `круг Ø${Math.round(route.stock_diameter_mm)}×${Math.round(
            route.stock_length_mm,
          )}`
        : null,
      route.groove_count > 0 ? `канавок: ${route.groove_count}` : null,
    ]
      .filter(Boolean)
      .join(" · ");
  }
  return [
    "Корпусная (плита)",
    route.stock_box_mm
      ? `${route.stock_box_mm.map((v) => Math.round(v)).join("×")}`
      : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

const RESOURCE_STATUS = {
  compatible: "Подходит по паспорту",
  needs_data: "Уточнить оснащение",
  incompatible: "Несовместимо",
  setup_review: "Проверить закрепление",
} as const;

function RouteDetailsForm({ route }: { route: SuggestedRoute }) {
  const token = useAuthStore((s) => s.token);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { gear } = route;
  const hasBore = route.features.some((step) => step.feature_id === "bore-finish");
  const hasKeyway = route.features.some((step) => step.feature_id === "keyway");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token || busy) return;
    const fields = new FormData(event.currentTarget);
    const normalModule = Number(fields.get("module"));
    const pressure = Number(fields.get("pressure"));
    const declaration: RouteDeclarations = {
      bore_tolerance: String(fields.get("bore") ?? "").trim() || undefined,
      keyway_tolerance: String(fields.get("keyway") ?? "").trim() || undefined,
    };
    if (gear && (normalModule || pressure)) {
      if (!normalModule || !pressure) {
        setError("Заполните модуль и угол профиля для проверки инструмента.");
        return;
      }
      declaration.gear = {
        teeth: Number(fields.get("teeth")), module_mm: normalModule,
        helix_deg: Number(fields.get("helix")), pressure_angle_deg: pressure,
      };
    }
    const store = useConstructorStore.getState();
    setError(null);
    if (store.mode !== "MODEL") {
      store.setScadRouteDeclarations(declaration);
      return;
    }
    const id = store.modelStlId;
    if (!id) return;
    setBusy(true);
    try {
      const next = await apiFetch<SuggestedRoute | null>("/scad/upload/" + id + "/route", token, {
        method: "POST",
        body: declaration,
      });
      if (!next) throw new Error("Не удалось распознать маршрут.");
      store.setModelRoute(id, next, declaration);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка проверки маршрута.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="my-1 rounded border border-amber-200 bg-white/70 px-2 py-1 text-xs">
      <summary className="cursor-pointer leading-5">
        {gear
          ? "Венец · " + gear.teeth + " зубьев · β " + gear.helix_deg.toFixed(2)
            + "° · " + gear.width_mm + " мм"
            + (gear.module_mm != null ? " · mₙ " + gear.module_mm : " · требуется модуль")
            + (gear.source === "mesh" && gear.module_mm != null && gear.pressure_angle_deg != null
              ? " · α " + gear.pressure_angle_deg + "° · оценка по сетке"
              : "")
          : "Параметры чертежа"}
      </summary>
      <form onSubmit={(event) => void submit(event)} className="mt-2 space-y-2">
        {gear?.source === "mesh" && gear.module_mm != null && (
          <p className="text-amber-900">
            Модуль оценён по диаметру вершин сетки, угол профиля принят по умолчанию.
            Сверьте с чертежом и при расхождении укажите данные чертежа.
          </p>
        )}
        <div className="grid grid-cols-2 gap-2">
          {gear && <>
          <label>Число зубьев
            <input name="teeth" type="number" min="12" max="256" step="1" required
              defaultValue={gear.teeth} className="block w-full rounded border px-2 py-1" />
          </label>
          <label>Модуль mₙ, мм
            <input name="module" type="number" min="0.001" max="100" step="any"
              defaultValue={gear.module_mm ?? ""} className="block w-full rounded border px-2 py-1" />
          </label>
          <label>Наклон β со знаком, °
            <input name="helix" type="number" min="-74.9" max="74.9" step="any" required
              defaultValue={gear.helix_deg} className="block w-full rounded border px-2 py-1" />
          </label>
          <label>Угол профиля, °
            <input name="pressure" type="number" min="0.001" max="59.9" step="any"
              defaultValue={gear.pressure_angle_deg ?? ""} className="block w-full rounded border px-2 py-1" />
          </label>
          </>}
          {hasBore && (
            <label>Допуск посадки
              <input name="bore" pattern="[A-Za-z]{1,2}[1-9][0-9]?" maxLength={4}
                defaultValue={route.bore_tolerance ?? ""} placeholder="H7"
                className="block w-full rounded border px-2 py-1" />
            </label>
          )}
          {hasKeyway && (
            <label>Допуск паза
              <input name="keyway" pattern="[A-Za-z]{1,2}[1-9][0-9]?" maxLength={4}
                defaultValue={route.keyway_tolerance ?? ""} placeholder="Js9"
                className="block w-full rounded border px-2 py-1" />
            </label>
          )}
        </div>
        <button type="submit" disabled={busy || !token} className="rounded border border-amber-300 px-2 py-1">
          {busy ? "Проверка…" : "Проверить по данным чертежа"}
        </button>
        {error && <p role="alert" className="text-red-700">{error}</p>}
      </form>
    </details>
  );
}

export interface RouteChargeLink {
  key: string;
  title: string;
  pending: boolean;
}

function StepHoleMethodForm({ faces, meshHash }: { faces: number[]; meshHash: string }) {
  const review = useConstructorStore((s) => s.stepHoleReview);
  const faceKey = faces.join(",");
  const choice = review?.mesh_sha256 === meshHash
    ? review.choices.find((item) => item.face_ids.join(",") === faceKey)
    : undefined;

  function apply(next: StepHoleChoice | null) {
    const state = useConstructorStore.getState();
    const current = state.stepHoleReview;
    if (state.modelMeta?.recognition?.source.mesh_sha256 !== meshHash) return;
    const choices = current?.mesh_sha256 === meshHash
      ? current.choices.filter((item) => item.face_ids.join(",") !== faceKey)
      : [];
    if (next) choices.push(next);
    state.setStepHoleReview(choices.length ? { mesh_sha256: meshHash, choices } : null);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const operation = form.get("operation");
    const basis = String(form.get("basis") ?? "").trim();
    if (basis && (operation === "drilling" || operation === "hole_milling")) {
      apply({ face_ids: faces, operation, basis });
    }
  }

  return (
    <form className="space-y-2 border-l border-amber-300 px-2 py-2 text-xs" onSubmit={submit}
      key={JSON.stringify([faceKey, choice])}>
      <p className="text-zinc-600">
        Грани STEP · {faces.slice(0, 10).join(", ")}{faces.length > 10 && `… (${faces.length})`}
      </p>
      <label className="block space-y-1">
        <span>Способ обработки отверстий</span>
        <select name="operation" defaultValue={choice?.operation ?? "drilling"}
          className="block w-full rounded border bg-background px-2 py-1">
          <option value="drilling">Сверление</option>
          <option value="hole_milling">Фрезерование отверстий</option>
        </select>
      </label>
      <label className="block space-y-1">
        <span>Основание выбора</span>
        <input required name="basis" maxLength={500} pattern={String.raw`.*\S.*`} defaultValue={choice?.basis ?? ""}
          placeholder="Карта наладки и номер перехода"
          className="block w-full rounded border bg-background px-2 py-1" />
      </label>
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="rounded border border-amber-300 px-2 py-1">
          Применить способ
        </button>
        {choice && (
          <button type="button" className="rounded border px-2 py-1" onClick={() => apply(null)}>
            Вернуть распознанный способ
          </button>
        )}
      </div>
    </form>
  );
}

function SuggestedRouteTimeline({ route, result, linkedSteps, chargesForStep, onOpenCharge }: {
  route: SuggestedRoute;
  result: CalculationResult | null;
  linkedSteps: readonly string[];
  chargesForStep: (id: string) => RouteChargeLink[];
  onOpenCharge: (key: string) => void;
}) {
  const selected = useConstructorStore((s) => s.selectedRouteFeature);
  const stepMeshHash = useConstructorStore((s) => s.modelMeta?.recognition?.source.mesh_sha256);
  const setHoveredRouteFeature = useConstructorStore(
    (s) => s.setHoveredRouteFeature,
  );
  const selectedRef = useRef<HTMLButtonElement>(null);
  const toggleRouteFeatureSelection = useConstructorStore(
    (s) => s.toggleRouteFeatureSelection,
  );

  useEffect(() => () => {
    const state = useConstructorStore.getState();
    if (state.suggestedRoute === route && state.hoveredRouteFeature) {
      state.setHoveredRouteFeature(null);
    }
  }, [route]);
  useEffect(() => {
    if (useConstructorStore.getState().residualSetupOperationId === null) {
      selectedRef.current?.scrollIntoView({ block: "nearest" });
    }
  }, [selected]);

  const clearPreview = (feature: RecognizedRouteFeature) => {
    if (useConstructorStore.getState().hoveredRouteFeature === feature) {
      setHoveredRouteFeature(null);
    }
  };

  const calculated = route.route_source === "calculation";
  const shaftPlan = route.features.some((step) => step.plan_step_id);
  const afterSawing = calculated ? result?.round_stock?.after_sawing : null;
  const labels = new Map(route.features.map((step) => [step.feature_id ?? step.plan_step_id, step.title]));
  const groups = useMemo(() => {
    const map = new Map<number, RecognizedRouteFeature[]>();
    for (const feature of route.features) {
      const list = map.get(feature.setup_number) ?? [];
      list.push(feature);
      map.set(feature.setup_number, list);
    }
    const order = ([setup, steps]: [number, RecognizedRouteFeature[]]) =>
      steps.every((step) => step.operation_code === "review") ? Infinity : setup;
    return [...map.entries()].sort((a, b) => order(a) - order(b));
  }, [route]);

  return (
    <div
      className="mt-2 rounded-md border border-amber-200 bg-amber-50/50 px-2 py-2"
      aria-label="Технологическая последовательность"
    >
      <p className="mb-1 flex items-center justify-between gap-2 text-[10px] font-medium uppercase tracking-wide text-amber-700">
        <span>{calculated ? "По заготовке сметы" : "По модели · предварительно"}</span>
        <span className="normal-case tracking-normal">
          {afterSawing
            ? `Круг Ø${afterSawing.diameter_mm} × ${afterSawing.length_mm} мм после распила`
            : calculated && result?.stock_box_mm
              ? `Плита ${result.stock_box_mm.join(" × ")} мм`
              : routeFamilySummary(route)}
        </span>
      </p>
      {!shaftPlan && route.part_family === "rod" && !!route.mesh_face_count && (
        <RouteDetailsForm
          key={JSON.stringify([route.gear, route.bore_tolerance, route.keyway_tolerance])}
          route={route}
        />
      )}
      {route.diagnostics?.map((note) => (
        <p key={note} className="my-1 text-xs text-amber-800">{note}</p>
      ))}
      {groups.map(([setup, features]) => (
        <div key={setup} className="mb-1 last:mb-0">
          <p className="text-[10px] font-medium text-zinc-500">
            {features.every((step) => step.operation_code === "review")
              ? "Требуется проверка"
              : setup === 0 ? "Подготовка заготовки" : [
              `Установ ${setup}`,
              features[0]?.setup_title,
            ].filter(Boolean).join(" · ")}
          </p>
          <ol className="space-y-px">
            {features.map((feature) => {
              const operation = feature.operation_code;
              const ademKind = operation === "drilling" ? "drilling"
                : operation.includes("milling") ? "milling"
                : operation === "grinding" ? "grinding" : null;
              const id = feature.plan_step_id ?? feature.feature_id;
              const charges = calculated && id ? chargesForStep(id) : [];
              const isLinked = id != null && linkedSteps.includes(id);
              return (
                <li key={`${feature.setup_number}-${feature.step_order}`}>
                  <button
                    ref={selected === feature ? selectedRef : undefined}
                    type="button"
                    onMouseEnter={() => {
                      if (!selected) setHoveredRouteFeature(feature);
                    }}
                    onMouseLeave={(event) => {
                      if (!event.currentTarget.matches(":focus-visible")) clearPreview(feature);
                    }}
                    onFocus={(event) => {
                      if (!selected && event.currentTarget.matches(":focus-visible")) {
                        setHoveredRouteFeature(feature);
                      }
                    }}
                    onBlur={() => clearPreview(feature)}
                    aria-pressed={selected === feature}
                    onClick={() => toggleRouteFeatureSelection(feature)}
                    className={`flex w-full items-baseline justify-between gap-2 rounded border-l-2 border-transparent px-1 py-1 text-left text-xs hover:bg-amber-100/70 aria-pressed:border-amber-600 aria-pressed:bg-amber-100 ${isLinked ? "bg-blue-100/70" : ""}`}
                    title={[
                      feature.title,
                      formatRouteDimensions(feature),
                      feature.volume_mm3 > 0
                        ? `${feature.exact_volume_mm3 == null ? "Оценка съёма" : "Булев съём"} ${fmtVolume(feature.volume_mm3)}`
                        : null,
                      feature.scad_param_names?.length
                        ? `переменные: ${feature.scad_param_names.join(", ")}`
                        : null,
                      selected === feature
                        ? "Клик — снять выделение"
                        : "Клик — закрепить выделение во вьюпорте",
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  >
                    <span className="min-w-0 text-zinc-800">
                      {feature.title.replace(/^Установ \d+:\s*/, "")
                        || ROUTE_OP_TITLES[feature.operation_code] || feature.operation_code}
                      {feature.azimuth_deg != null && (
                        <span className="block text-[10px] text-muted-foreground">
                          Угол по окружности {Math.round(feature.azimuth_deg) % 360}°
                        </span>
                      )}
                      {feature.resources && (
                        <span className={"block text-[10px] " +
                          (feature.resources.status === "compatible" ? "text-emerald-700" : "text-amber-800")}>
                          {feature.assigned_resource?.center_name ?? RESOURCE_STATUS[feature.resources.status]}
                        </span>
                      )}
                      {feature.assigned_resource?.selected_tool && (
                        <span className="block text-[10px] text-muted-foreground">
                          {feature.assigned_resource.selected_tool}
                        </span>
                      )}
                      {feature.method_review && (
                        <span className="block text-[10px] text-amber-800">Способ обработки требует подтверждения</span>
                      )}
                      {feature.method_basis && (
                        <span className="block text-[10px] text-zinc-600">{feature.method_basis}</span>
                      )}
                    </span>
                    <span className="shrink-0 tabular-nums text-[10px] text-zinc-500">
                      {feature.exact_volume_mm3 == null && feature.volume_mm3 > 0 && "≈ "}
                      {feature.operation_code === "wall_milling"
                        ? "По площади"
                        : fmtVolume(feature.volume_mm3)}
                    </span>
                  </button>
                  {calculated && selected === feature && stepMeshHash && !!feature.hole_review_face_ids?.length && (
                    <StepHoleMethodForm faces={feature.hole_review_face_ids} meshHash={stepMeshHash} />
                  )}
                  {calculated && selected === feature && ademKind && (
                    <AdemTransitionComparison feature={feature} kind={ademKind} />
                  )}
                  {(selected === feature || isLinked) && (
                    <div className="flex flex-wrap gap-x-2 px-2 py-1 text-[11px]">
                      {charges.length ? charges.map((charge) => (
                        <button key={charge.key} type="button" className="text-left text-blue-800 underline"
                          onClick={() => onOpenCharge(charge.key)}>
                          {charge.pending ? "Уточнить в смете" : "Открыть в смете"} · {charge.title}
                        </button>
                      )) : <span className="text-zinc-600">Справочно</span>}
                    </div>
                  )}
                  {selected === feature && (feature.feature_id || feature.plan_step_id)
                    && (Boolean(feature.depends_on?.length) || feature.resources) && (
                    <div className="space-y-1 border-l border-amber-300 px-2 py-1 text-[11px] text-zinc-600">
                      {!!feature.depends_on?.length && (
                        <p>После {feature.depends_on.map((id) => labels.get(id) ?? id).join(" · ")}</p>
                      )}
                      {feature.resources?.reason && <p>{feature.resources.reason}</p>}
                      {feature.resources?.candidates.map((candidate) => (
                        <p key={candidate.center_code + candidate.workholding}>
                          {candidate.center_name} · {candidate.workholding} · {candidate.tools.join(", ")}
                        </p>
                      ))}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        </div>
      ))}
      {route.recommended_aux_codes.length > 0 && (
        <p className="mt-1 border-t border-amber-200 pt-1 text-[10px] text-zinc-500">
          Вспомогательные: {route.recommended_aux_codes.join(" · ")}
        </p>
      )}
      {route.chip_volume_balance && (
        <p
          className={`mt-1 border-t border-amber-200 pt-1 text-[10px] ${
            Math.abs(route.chip_volume_balance.deviation_percent) > 15
              ? "text-amber-700"
              : "text-zinc-500"
          }`}
          title="Булев съём рассчитан как разность заготовки и детали. Остаток находится за пределами распознанных зон."
        >
          Съём {fmtVolume(route.chip_volume_balance.exact_removed_mm3)}
          {" · не распределено "}{fmtVolume(route.chip_volume_balance.residual_mm3)}
          {route.chip_volume_balance.residual_z_range_mm &&
            " · Z " + route.chip_volume_balance.residual_z_range_mm.join("…") + " мм"}
        </p>
      )}
      {!route.chip_volume_balance && route.remaining_removed_mm3 != null && (
        <p className="mt-1 border-t border-amber-200 pt-1 text-[10px] text-zinc-600">
          Съём {fmtVolume(route.removed_volume_mm3)}
          {" · не распределено "}{fmtVolume(route.remaining_removed_mm3)}
        </p>
      )}
      {route.equipment_warnings?.map((warning) => (
        <p
          key={warning}
          className="mt-1 text-[10px] text-amber-700"
          title="Габаритные лимиты оборудования: назначение станка требует проверки (справочник /rates → Рабочие центры)"
        >
          {`⚠ ${warning}`}
        </p>
      ))}
    </div>
  );
}

export function RouteTimeline({
  result,
  linkedSteps,
  chargesForStep,
  onOpenCharge,
}: {
  result: CalculationResult | null;
  linkedSteps: readonly string[];
  chargesForStep: (id: string) => RouteChargeLink[];
  onOpenCharge: (key: string) => void;
}) {
  const suggestedRoute = useConstructorStore((s) => s.suggestedRoute);
  return suggestedRoute?.features.length ? (
    <SuggestedRouteTimeline
      route={suggestedRoute}
      result={result}
      linkedSteps={linkedSteps}
      chargesForStep={chargesForStep}
      onOpenCharge={onOpenCharge}
    />
  ) : (
    <p className="text-sm text-muted-foreground">План обработки появится после анализа модели.</p>
  );
}
