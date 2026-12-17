import * as THREE from "three";

import type {
  PartRecognitionResult,
  RecognizedRouteFeature,
  RouteCutFrame,
  RouteProfileCut,
  RouteRadialCut,
  RouteSlotCut,
  SetupReferenceReport,
  StepReviewSelection,
} from "@/lib/constructor-types";
import type { AnnotationFormat } from "@/lib/pilot-annotation";

export interface RouteHighlight {
  faceRanges: readonly [number, number][];
  approximateZones: { radius: number; zMin: number; zMax: number }[];
  cutZones: (RouteRadialCut | RouteSlotCut | RouteProfileCut)[];
}

export interface ResidualRegion {
  volume_mm3: number;
  bounds_mm: [[number, number, number], [number, number, number]];
  triangle_range: [number, number];
  step_face_ids?: number[] | null;
}

export interface RouteCutMesh {
  vertices: string;
  triangles: string;
  volume_mm3: number;
  regions?: ResidualRegion[];
  small_component_count?: number;
  small_component_volume_mm3?: number;
}

type SetupGeometryCheck = NonNullable<SetupReferenceReport["comparison"]>["geometry_checks"][number];

export interface ResidualSetupMatch {
  operationId: string;
  camName: string;
  links: { check: SetupGeometryCheck; sharedFaceIds: number[] }[];
}

export function matchResidualSetupLinks(
  faceIds: readonly number[] | null | undefined,
  report: SetupReferenceReport | null | undefined,
): ResidualSetupMatch[] | null {
  if (!faceIds || report?.status !== "compared" || !report.comparison) return null;

  const adjacentFaces = new Set(faceIds);
  const matches = new Map<string, ResidualSetupMatch>();
  for (const check of report.comparison.geometry_checks) {
    const sharedFaceIds = check.step_face_ids.filter((id) => adjacentFaces.has(id));
    if (!sharedFaceIds.length) continue;

    const match = matches.get(check.operation_id) ?? {
      operationId: check.operation_id,
      camName: check.cam_name,
      links: [],
    };
    match.links.push({ check, sharedFaceIds });
    matches.set(check.operation_id, match);
  }
  return [...matches.values()];
}

export function findSetupResidualRegions(
  regions: readonly ResidualRegion[] | undefined,
  report: SetupReferenceReport | null | undefined,
  operationId: string,
): number[] | null {
  if (!regions?.some((region) => region.step_face_ids != null)
    || report?.status !== "compared" || !report.comparison) return null;

  const faces = new Set(report.comparison.geometry_checks.flatMap((check) =>
    check.operation_id === operationId ? check.step_face_ids : [],
  ));
  if (!faces.size) return null;
  return regions.flatMap((region, index) =>
    region.step_face_ids?.some((id) => faces.has(id)) ? [index] : [],
  );
}

function decodeBuffer(base64: string) {
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0)).buffer;
}

export function cutMeshGeometry(mesh: RouteCutMesh, region?: ResidualRegion | null) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(decodeBuffer(mesh.vertices)), 3));
  const indices = new Uint32Array(decodeBuffer(mesh.triangles));
  const range = region?.triangle_range;
  const selected = range
    ? isFaceRangeValid(range, indices.length / 3)
      ? indices.subarray(range[0] * 3, range[1] * 3)
      : indices.subarray(0, 0)
    : indices;
  geometry.setIndex(new THREE.BufferAttribute(selected, 1));
  return geometry;
}

export function cutFrameToAnalysis(frame: RouteCutFrame) {
  return new THREE.Matrix4().makeBasis(
    new THREE.Vector3(...frame.u),
    new THREE.Vector3(...frame.v),
    new THREE.Vector3(...frame.normal),
  ).setPosition(...frame.origin);
}

/** Разворот зон маршрута в исходные оси STL. Лежачую деталь бэкенд
 * анализирует повёрнутой осью на Z (axis_rotation = "x" | "y" — ось
 * вала в исходной сетке); зоны съёма, центр заготовки и Z-интервалы
 * приходят в повёрнутой системе. Матрица обратного поворота:
 * ось X — вперёд (x,y,z)→(z,y,−x), обратно (x,y,z)→(−z,y,x);
 * ось Y — вперёд (x,y,z)→(x,−z,y), обратно (x,y,z)→(x,z,−y). */
export function analysisToStlMatrix(
  axisRotation: "x" | "y" | null | undefined,
): THREE.Matrix4 | null {
  if (axisRotation === "x") {
    return new THREE.Matrix4().set(
      0, 0, -1, 0,
      0, 1, 0, 0,
      1, 0, 0, 0,
      0, 0, 0, 1,
    );
  }
  if (axisRotation === "y") {
    return new THREE.Matrix4().set(
      1, 0, 0, 0,
      0, 0, 1, 0,
      0, -1, 0, 0,
      0, 0, 0, 1,
    );
  }
  return null;
}

/** Центр сечений в системе анализа: образ центра bbox при канонизации
 * (R_fwd·c = R⁻¹ᵀ·c). Зоны заданы относительно ЭТОЙ оси, а их z —
 * абсолютные координаты анализа. */
export function analysisFrameCenter(
  bboxCenter: THREE.Vector3,
  zoneRotation: THREE.Matrix4 | null,
): THREE.Vector3 {
  return zoneRotation
    ? bboxCenter.clone().applyMatrix4(zoneRotation.clone().invert())
    : bboxCenter.clone();
}

/** Точка пунктирной границы зоны в исходных осях STL. Строится ЦЕЛИКОМ
 * в системе анализа — центр сечений + r·(cosA, sinA) + АБСОЛЬЮТНЫЙ z —
 * и разворачивается R⁻¹: смешение абсолютного z со смещением от центра
 * смещало зоны вдоль оси лежачей детали на компонент центра bbox
 * (установка 2 — «за торцом» детали). */
export function analysisZonePoint(
  analysisCenter: THREE.Vector3,
  radius: number,
  angle: number,
  z: number,
  zoneRotation: THREE.Matrix4 | null,
): THREE.Vector3 {
  const point = new THREE.Vector3(
    analysisCenter.x + radius * Math.cos(angle),
    analysisCenter.y + radius * Math.sin(angle),
    z,
  );
  if (zoneRotation) point.applyMatrix4(zoneRotation);
  return point;
}

function isFaceRangeValid([start, end]: [number, number], faceCount: number) {
  return Number.isInteger(start) && Number.isInteger(end)
    && start >= 0 && start < end && end <= faceCount;
}

function matchingStepFaceRanges(
  recognition: PartRecognitionResult | null | undefined,
  modelFaceCount: number,
  modelHash: string | null | undefined,
) {
  if (!modelHash || recognition?.source.format !== "step"
    || recognition.source.mesh_sha256 !== modelHash
    || recognition.step_inspection?.triangle_count !== modelFaceCount) return null;
  return recognition.source.face_triangle_ranges ?? [];
}

export function resolveAnnotationAnchor(
  recognition: PartRecognitionResult | null | undefined,
  triangleIndex: number,
  modelFaceCount: number,
  modelHash: string,
): { stepFaceId: number | null; faceRange: [number, number] } | null {
  if (!modelHash || !Number.isInteger(triangleIndex) || !Number.isInteger(modelFaceCount)
    || triangleIndex < 0 || triangleIndex >= modelFaceCount) return null;

  const source = recognition?.source;
  if (source?.mesh_sha256 && source.mesh_sha256 !== modelHash) return null;
  if (source?.format !== "step") {
    return { stepFaceId: null, faceRange: [triangleIndex, triangleIndex + 1] };
  }

  const ranges = matchingStepFaceRanges(recognition, modelFaceCount, modelHash);
  const match = ranges?.filter(([id, start, end]) =>
    Number.isInteger(id) && id > 0 && isFaceRangeValid([start, end], modelFaceCount)
    && triangleIndex >= start && triangleIndex < end,
  );
  if (match?.length !== 1) return null;
  const [id, start, end] = match[0];
  return { stepFaceId: id, faceRange: [start, end] };
}

export function resolveStoredAnnotationTriangle(
  recognition: PartRecognitionResult | null | undefined,
  format: AnnotationFormat,
  savedAnchor: number,
  modelFaceCount: number,
  modelHash: string,
): number | null {
  if (format === "stl") {
    return resolveAnnotationAnchor(recognition, savedAnchor, modelFaceCount, modelHash) ? savedAnchor : null;
  }

  const ranges = matchingStepFaceRanges(recognition, modelFaceCount, modelHash);
  const range = ranges?.find(([id, start, end]) =>
    id === savedAnchor && isFaceRangeValid([start, end], modelFaceCount),
  );
  if (!range) return null;
  const triangleIndex = range[1];
  return resolveAnnotationAnchor(recognition, triangleIndex, modelFaceCount, modelHash)?.stepFaceId === savedAnchor
    ? triangleIndex : null;
}

export function resolveStepReviewHighlight(
  recognition: PartRecognitionResult | null | undefined,
  selection: StepReviewSelection,
  modelFaceCount: number | null,
  modelHash: string | null | undefined,
): RouteHighlight | null {
  const inspection = recognition?.step_inspection;
  if (!inspection || selection == null || !modelFaceCount) return null;
  const ranges = matchingStepFaceRanges(recognition, modelFaceCount, modelHash);
  if (!ranges) return null;

  const explicit = Array.isArray(selection);
  const wanted = new Set(explicit ? selection : inspection.unresolved_face_ids.filter(
    (id) => selection === "all" || selection === id,
  ));
  const faceRanges: [number, number][] = [];
  const resolved = new Set<number>();
  for (const [id, start, end] of ranges) {
    if (wanted.has(id) && isFaceRangeValid([start, end], modelFaceCount)) {
      faceRanges.push([start, end]);
      resolved.add(id);
    }
  }
  if (explicit && resolved.size !== wanted.size) return null;
  return faceRanges.length ? { faceRanges, approximateZones: [], cutZones: [] } : null;
}

function isRenderableCut(zone: RouteRadialCut | RouteSlotCut | RouteProfileCut) {
  if (![zone.x_mm, zone.y_mm, zone.z_min_mm, zone.z_max_mm].every(Number.isFinite)
    || zone.z_min_mm >= zone.z_max_mm) return false;
  if ("profile_xy" in zone) {
    return zone.profile_xy.length >= 3 && zone.profile_xy.every(([x, y]) => Number.isFinite(x) && Number.isFinite(y));
  }
  return "r_outer_mm" in zone
    ? Number.isFinite(zone.r_outer_mm) && zone.r_inner_mm >= 0 && zone.r_inner_mm < zone.r_outer_mm
    : [zone.width_mm, zone.radius_mm, zone.angle_rad].every(Number.isFinite) && zone.width_mm > 0 && zone.radius_mm > 0;
}

/** Источник для сцены и подписи. Привязка граней и съёма требует сетку маршрута. */
export function resolveRouteHighlight(
  feature: RecognizedRouteFeature | null,
  modelFaceCount: number | null,
  routeFaceCount: number | null | undefined,
  modelHash?: string | null,
  routeHash?: string | null,
): RouteHighlight | null {
  if (!feature || !modelFaceCount || (routeFaceCount != null && routeFaceCount !== modelFaceCount)
    || (routeHash != null && routeHash !== modelHash)) {
    return null;
  }

  const faceRanges = routeFaceCount == null
    ? []
    : (feature.face_ranges ?? []).filter((range) => isFaceRangeValid(range, modelFaceCount));
  const cutZones = routeFaceCount != null && feature.show_cut_zone
    ? (feature.cut_zones ?? []).filter(isRenderableCut)
    : [];

  const { diameter_mm, z_start_mm, z_end_mm } = feature;
  // Старые маршруты описывают переходы диаметром и интервалом Z (у
  // фрезерных diameter_mm — Ø инструмента: пунктир лишь маркирует зону).
  // zone_segments — прогоны смежного покрытия: конверт z-диапазона может
  // включать НЕпокрытые участки (коннекторы «резали» деталь — КП «Червяк»)
  const approximateZones: { radius: number; zMin: number; zMax: number }[] = [];
  if (
    !feature.feature_id
    && !faceRanges.length && !cutZones.length && diameter_mm > 0
    && [diameter_mm, z_start_mm, z_end_mm].every(Number.isFinite)
  ) {
    const segments = (feature.zone_segments ?? []).filter(
      ([segMin, segMax]) => Number.isFinite(segMin) && Number.isFinite(segMax) && segMax >= segMin,
    );
    for (const [segMin, segMax] of segments.length > 0
      ? segments
      : [[Math.min(z_start_mm, z_end_mm), Math.max(z_start_mm, z_end_mm)] as const]) {
      approximateZones.push({
        radius: diameter_mm / 2,
        zMin: segMin,
        zMax: segMax,
      });
    }
  }

  return { faceRanges, approximateZones, cutZones };
}

const mm = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
const profileMm = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

export function formatRouteDimensions(feature: RecognizedRouteFeature): string {
  const { z_start_mm, z_end_mm, d_from_mm, d_to_mm, diameter_mm } = feature;
  const zMin = Math.min(z_start_mm, z_end_mm);
  const zMax = Math.max(z_start_mm, z_end_mm);
  const zRange = Number.isFinite(zMin) && Number.isFinite(zMax)
    ? `Z ${mm.format(zMin)}${zMax === zMin ? "" : "…" + mm.format(zMax)} мм`
    : null;
  const diameter = d_from_mm != null && d_to_mm != null
    && Number.isFinite(d_from_mm) && Number.isFinite(d_to_mm)
    ? `Ø${mm.format(d_from_mm)} → Ø${mm.format(d_to_mm)} мм`
    : diameter_mm > 0 && Number.isFinite(diameter_mm)
      ? `Ø${mm.format(diameter_mm)} мм`
      : null;
  const slot = feature.cut_zones?.find((zone): zone is RouteSlotCut | RouteProfileCut => "angle_rad" in zone);
  const profile = slot && "profile_xy" in slot ? slot : null;
  const shape = profile
    ? feature.diameter_mm > 0
      ? `Диаметр Ø${profileMm.format(feature.diameter_mm)} мм`
      : `Длина ${profileMm.format(profile.length_mm)} мм · ширина ${profileMm.format(profile.width_mm)} мм`
    : slot ? `Ширина ${mm.format(slot.width_mm)} мм` : diameter;
  const depth = feature.opens_into_passage
    ? "Выход в соседний канал"
    : feature.through
      ? "Сквозной проход"
      : profile ? `Глубина ${profileMm.format(profile.z_max_mm - profile.z_min_mm)} мм` : null;
  const azimuth = feature.azimuth_deg == null
    ? null
    : `Угол по окружности ${profileMm.format((Math.round(feature.azimuth_deg * 100) % 36000) / 100)}°`;
  return [zRange, shape, depth, azimuth].filter(Boolean).join(" · ");
}

/** У выбранных треугольников внутренние рёбра встречаются дважды. */
export function routeBoundaryPositions(
  positions: THREE.BufferAttribute | THREE.InterleavedBufferAttribute,
  ranges: readonly [number, number][],
): Float32Array {
  const edges = new Map<string, { first: number; second: number; count: number }>();
  const keyOf = (index: number) => [positions.getX(index), positions.getY(index), positions.getZ(index)]
    .map((coordinate) => Math.round(coordinate * 100_000)).join(",");
  for (const [start, end] of ranges) {
    for (let face = start; face < end; face += 1) {
      const base = face * 3;
      const keys = [keyOf(base), keyOf(base + 1), keyOf(base + 2)];
      for (let i = 0; i < 3; i += 1) {
        const next = (i + 1) % 3;
        const key = keys[i] < keys[next] ? keys[i] + ";" + keys[next] : keys[next] + ";" + keys[i];
        const edge = edges.get(key);
        if (edge) edge.count += 1;
        else edges.set(key, { first: base + i, second: base + next, count: 1 });
      }
    }
  }
  return new Float32Array([...edges.values()].flatMap(({ count, first, second }) => count === 1
    ? [positions.getX(first), positions.getY(first), positions.getZ(first),
      positions.getX(second), positions.getY(second), positions.getZ(second)]
    : []));
}

/** STLLoader сохраняет по три вершины на грань в порядке исходного файла. */
export function paintRouteFaces(
  colors: Float32Array,
  ranges: readonly [number, number][],
  originalFaceCount: number | null | undefined,
  color: readonly [number, number, number],
): void {
  if (originalFaceCount == null || colors.length !== originalFaceCount * 9) return;
  for (const range of ranges) {
    if (!isFaceRangeValid(range, originalFaceCount)) continue;
    const [start, end] = range;
    for (let offset = start * 9; offset < end * 9; offset += 3) {
      colors[offset] = color[0];
      colors[offset + 1] = color[1];
      colors[offset + 2] = color[2];
    }
  }
}
