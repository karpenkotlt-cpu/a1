import type { ReactNode } from "react";
import type { RecognizedRouteFeature } from "@/lib/constructor-types";
import {
  formatRouteDimensions,
  type ResidualSetupMatch,
  type RouteCutMesh,
  type RouteHighlight,
} from "@/lib/route-paint";

const number = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 3 });
const smallVolume = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 6 });

function formatVolume(volume: number) {
  return volume >= 1000 ? `${number.format(volume / 1000)} см³` : `${number.format(volume)} мм³`;
}

export function RouteHighlightInfo({
  feature,
  highlight,
  pinned,
  onClear,
  onSection,
  onCut,
  cut,
  regionIndex,
  onCutRegion,
  residualFilter,
  showStepFaces,
  onToggleStepFaces,
  setupMatches,
  selectedSetupOperation,
  onToggleSetupOperation,
  cutMessage,
  children,
}: {
  feature: RecognizedRouteFeature;
  highlight: RouteHighlight | null;
  pinned: boolean;
  onClear: () => void;
  onSection?: () => void;
  onCut?: () => void;
  cut?: RouteCutMesh | null;
  regionIndex: number | null;
  onCutRegion: (index: number | null) => void;
  residualFilter?: {
    operationId: string;
    regionIndices: number[] | null;
    onClear: () => void;
  };
  showStepFaces?: boolean;
  onToggleStepFaces?: () => void;
  setupMatches?: ResidualSetupMatch[] | null;
  selectedSetupOperation?: string | null;
  onToggleSetupOperation?: (id: string) => void;
  cutMessage?: string;
  children?: ReactNode;
}) {
  const title = feature.title.replace(/^Установ \d+:\s*/, "") || feature.operation_code;
  const dimensions = formatRouteDimensions(feature);
  const showFaces = Boolean(highlight?.faceRanges.length);
  const showOutline = Boolean(highlight?.approximateZones.length);
  const isResidual = feature.operation_code === "review";
  const cutLabel = isResidual ? "остаток" : "съём";
  const regions = cut?.regions;
  const region = regionIndex == null ? null : regions?.[regionIndex];
  const regionIndices = residualFilter ? residualFilter.regionIndices ?? [] : regions?.map((_, index) => index) ?? [];
  const exactCut = region?.volume_mm3 ?? cut?.volume_mm3;
  const cutOpen = exactCut != null || Boolean(residualFilter);
  const showCut = exactCut != null || Boolean(highlight?.cutZones.length);

  return (
    <section
      aria-label="Выделение перехода во вьюпорте"
      className="w-fit max-w-sm rounded-md border bg-background/95 px-3 py-2 text-xs shadow-sm backdrop-blur"
    >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <p className="text-[11px] text-muted-foreground">
          {pinned ? "Закреплено" : "Предпросмотр"}
          {!isResidual && ` · установ ${feature.setup_number}`}
        </p>
        {pinned && (
          <button
            type="button"
            aria-label="Снять выделение перехода"
            title="Снять выделение (Esc)"
            className="pointer-events-auto rounded px-1.5 py-0.5 text-[11px] hover:bg-muted"
            onClick={onClear}
          >
            Снять
          </button>
        )}
      </div>
      <p className="break-words font-medium">{title}</p>
      {showFaces || showOutline || showCut ? (
        <ul className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
          {showFaces && (
            <li className="flex items-center gap-1.5">
              <span aria-hidden className="size-2.5 rounded-sm bg-orange-500" />
              Грани модели
            </li>
          )}
          {showFaces && !showStepFaces && !selectedSetupOperation && (
            <li className="flex items-center gap-1.5">
              <span aria-hidden className="w-4 border-t-2 border-dashed border-blue-600" />
              Скрытые границы
            </li>
          )}
          {showOutline && (
            <li className="flex items-center gap-1.5">
              <span aria-hidden className="w-4 border-t-2 border-dashed border-amber-700" />
              Ориентировочная зона
            </li>
          )}
          {showCut && (
            <li className="flex items-center gap-1.5">
              <span
                aria-hidden
                className="h-2.5 w-4 rounded-sm border border-cyan-700 bg-[repeating-linear-gradient(135deg,#0e7490_0_1px,transparent_1px_4px)]"
              />
              {exactCut != null
                ? `${isResidual ? "Остаток" : "Булев съём"} · ${formatVolume(exactCut)}`
                : "Оценка зоны съёма"}
            </li>
          )}
        </ul>
      ) : !residualFilter && (
        <p className="mt-1 text-[11px] text-muted-foreground">Область на модели недоступна</p>
      )}
      {dimensions && <p className="mt-1 text-[11px] text-muted-foreground">{dimensions}</p>}
      {pinned && (
        <div className="mt-1 flex flex-wrap gap-2">
          {onSection && <button type="button" className="pointer-events-auto text-blue-800 underline"
            aria-expanded={Boolean(children)} onClick={onSection}>
            {children ? "Скрыть разрез" : "Показать разрез"}
          </button>}
          {onCut && <button type="button" className="pointer-events-auto text-blue-800 underline"
            aria-pressed={cutOpen} onClick={onCut}>
            {cutOpen ? `Скрыть ${cutLabel}` : `Показать ${cutLabel}`}
          </button>}
        </div>
      )}
      {cutMessage && <p role="status" className="mt-1 text-muted-foreground">{cutMessage}</p>}
      {residualFilter && (
        <div className="mt-2 text-[11px]">
          <p role="status">
            Области с общими гранями · {residualFilter.operationId}
            {residualFilter.regionIndices != null && ` · ${residualFilter.regionIndices.length}`}
          </p>
          <button type="button" className="pointer-events-auto text-blue-800 underline" onClick={residualFilter.onClear}>
            Показать все области
          </button>
        </div>
      )}
      {cut && regions && regionIndices.length > 0 && (
        <label className="mt-2 block space-y-1">
          <span>Область остатка</span>
          <select className="pointer-events-auto block w-full rounded border bg-background px-2 py-1"
            value={regionIndex ?? ""}
            onChange={(event) => onCutRegion(event.target.value === "" ? null : Number(event.target.value))}>
            {!residualFilter && <option value="">Весь остаток · {formatVolume(cut.volume_mm3)}</option>}
            {regionIndices.map((index) => (
              <option key={regions[index].triangle_range[0]} value={index}>
                Область {index + 1} · {formatVolume(regions[index].volume_mm3)}
              </option>
            ))}
          </select>
        </label>
      )}
      {region && (
        <p className="mt-1 text-[11px] text-muted-foreground">
          Границы в осях модели, мм
          {["X", "Y", "Z"].map((axis, index) => (
            <span key={axis} className="block">
              {axis} {number.format(region.bounds_mm[0][index])}…{number.format(region.bounds_mm[1][index])}
            </span>
          ))}
        </p>
      )}
      {region?.step_face_ids != null && (
        <div className="mt-2 text-[11px]">
          {region.step_face_ids.length > 0 ? (
            <details className="pointer-events-auto">
              <summary className="cursor-pointer">Смежные грани STEP · {region.step_face_ids.length}</summary>
              <p className="mt-1 break-words text-muted-foreground">{region.step_face_ids.join(", ")}</p>
            </details>
          ) : (
            <p className="text-muted-foreground">Смежные грани STEP · 0</p>
          )}
          {onToggleStepFaces && (
            <button type="button" className="pointer-events-auto mt-1 text-blue-800 underline"
              aria-pressed={Boolean(showStepFaces)} onClick={onToggleStepFaces}>
              {showStepFaces ? "Скрыть подсветку граней STEP" : "Подсветить грани STEP"}
            </button>
          )}
        </div>
      )}
      {setupMatches && (setupMatches.length > 0 ? (
        <details className="pointer-events-auto mt-2 text-[11px]">
          <summary className="cursor-pointer">Переходы карты по общим граням · {setupMatches.length}</summary>
          <ul className="mt-1 max-h-40 divide-y overflow-y-auto">
            {setupMatches.map(({ operationId, camName, links }) => (
              <li key={operationId} className="space-y-1 py-1">
                <p className="break-words font-medium">{operationId} · {camName}</p>
                {links.map(({ check, sharedFaceIds }, index) => (
                  <p key={index} className="break-words text-muted-foreground">
                    Общие грани {sharedFaceIds.join(", ")} · {sharedFaceIds.length} из {check.step_face_ids.length}
                    {check.manual_status === "confirmed" && " · ручная привязка проверена"}
                    {check.manual_status === "candidate" && " · ручной кандидат"}
                    {!check.manual_status && check.geometry_link_status === "candidate" && " · кандидат из карты"}
                    {check.status === "process_differs" && " · способ обработки отличается"}
                  </p>
                ))}
                {onToggleSetupOperation && (
                  <button type="button" className="text-blue-800 underline"
                    aria-label={`Общие грани перехода ${operationId}`}
                    aria-pressed={selectedSetupOperation === operationId}
                    onClick={() => onToggleSetupOperation(operationId)}>
                    {selectedSetupOperation === operationId ? "Скрыть общие грани" : "Подсветить общие грани"}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      ) : (
        <p className="mt-2 text-[11px] text-muted-foreground">Общие грани с привязками карты · 0</p>
      ))}
      {!residualFilter && !!cut?.small_component_count && (
        <p className="mt-1 text-[11px] text-muted-foreground">
          Весь остаток включает {cut.small_component_count} фрагм. меньше 1 мм³
          {" · "}{smallVolume.format(cut.small_component_volume_mm3 ?? 0)} мм³ суммарно
        </p>
      )}
      {children}
    </section>
  );
}
