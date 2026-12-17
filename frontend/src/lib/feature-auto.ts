import type { ConstructorFeature, HoleArrayFeature, RectPocketFeature } from "@/lib/constructor-types";
import type { ScadExtraction } from "@/lib/scadFeatureExtractor";

function holeKey(
  count: number,
  diameter: number,
  depth: number,
): string {
  return `h:${Math.round(count)}x${diameter.toFixed(2)}x${depth.toFixed(2)}`;
}

function pocketKey(
  count: number,
  length: number,
  width: number,
  depth: number,
): string {
  return `p:${Math.round(count)}x${length.toFixed(1)}x${width.toFixed(1)}x${depth.toFixed(1)}`;
}

type ScadFeature = HoleArrayFeature | RectPocketFeature;
type ScadCandidate = Omit<HoleArrayFeature, "id"> | Omit<RectPocketFeature, "id">;

export function isScadCalculationFeature(feature: ConstructorFeature): feature is ScadFeature {
  return feature.type === "HOLE_ARRAY" || feature.type === "RECT_POCKET";
}

function featureKey(feature: ScadCandidate): string {
  return feature.type === "HOLE_ARRAY"
    ? holeKey(feature.count, feature.diameter, feature.depth)
    : pocketKey(feature.count, feature.length, feature.width, feature.depth);
}

export function synchronizeScadFeatures(
  previous: ConstructorFeature[],
  extraction: ScadExtraction,
  dismissed: string[],
): ConstructorFeature[] {
  const holes: ScadCandidate[] = [...extraction.tagged, ...extraction.heuristic].map((hole) => ({
    type: "HOLE_ARRAY",
    enabled: !hole.disabled,
    origin: "scad",
    source_line: hole.line ?? null,
    source_var: hole.sourceVar ?? null,
    count: hole.count,
    diameter: hole.diameter,
    depth: hole.depth,
    is_through: hole.isThrough,
    tolerance: hole.tolerance ?? "IT11",
    thread: null,
    counterbore_diameter: null,
    counterbore_depth: null,
    drill_type: hole.drillType,
  }));
  const pockets: ScadCandidate[] = extraction.pockets.map((pocket) => ({
    type: "RECT_POCKET",
    enabled: !pocket.disabled,
    origin: "scad",
    source_line: pocket.line ?? null,
    source_var: pocket.sourceVar ?? null,
    count: pocket.count,
    length: pocket.length,
    width: pocket.width,
    depth: pocket.depth,
    tool_diameter: Math.max(2, Math.round(Math.min(pocket.length, pocket.width) / 2)),
    tolerance: "IT11",
  }));

  const saved = previous.filter((feature) => feature.origin !== "scad");
  const detected = previous.filter(isScadCalculationFeature).filter((feature) => feature.origin === "scad");
  const handled = new Set(dismissed);
  const reused = new Set<string>();
  const recognized: ScadFeature[] = [];

  for (const candidate of [...holes, ...pockets]) {
    const key = featureKey(candidate);
    if (handled.has(key)) continue;
    handled.add(key);

    // В старых КП источник признака не сохранялся. Привязываем его к коду,
    // сохраняя расчётные параметры при совпадении геометрии.
    const savedMatch = saved.find((feature): feature is ScadFeature =>
      isScadCalculationFeature(feature) && featureKey(feature) === key,
    );
    if (savedMatch) saved.splice(saved.indexOf(savedMatch), 1);
    const exact = savedMatch ?? detected.find((feature) => !reused.has(feature.id) && featureKey(feature) === key);
    if (exact) {
      reused.add(exact.id);
      recognized.push({
        ...exact,
        origin: "scad",
        enabled: candidate.enabled,
        source_line: candidate.source_line,
        source_var: candidate.source_var,
      });
      continue;
    }

    const linked = candidate.source_var
      ? detected.find((feature) => !reused.has(feature.id) && feature.type === candidate.type
        && feature.source_var === candidate.source_var)
      : undefined;
    const id = linked?.id ?? crypto.randomUUID();
    reused.add(id);
    recognized.push({ ...candidate, id });
  }

  return [...saved, ...recognized];
}

/** Аналитический объём фичи, см³ (приближение для плашки сверки:
 * заготовка − деталь = базовый съём + Σ фич; точные объёмы считает
 * движок/сетка — здесь только оценка покрытия). */
function featureVolumeCm3(feature: ConstructorFeature): number {
  if (!feature.enabled) return 0;
  if (feature.type === "HOLE_ARRAY") {
    const hole = (Math.PI / 4) * feature.diameter ** 2 * feature.depth;
    const cb =
      feature.counterbore_diameter && feature.counterbore_depth
        ? (Math.PI / 4) *
          (feature.counterbore_diameter ** 2 - feature.diameter ** 2) *
          feature.counterbore_depth
        : 0;
    return ((hole + cb) * feature.count) / 1000;
  }
  if (feature.type === "RECT_POCKET") {
    return (
      (feature.length * feature.width * feature.depth * feature.count) / 1000
    );
  }
  if (feature.type === "CSG_FEATURE") {
    if (feature.declare === "EXISTING") return 0;
    const cyl = feature.primitive.match(
      /^cylinder\s*\(\s*h=([\d.]+)\s*,\s*(?:d|r)(?:1|2)?=([\d.]+)\s*\)?/,
    );
    if (cyl) {
      const h = Number(cyl[1]);
      const d = Number(cyl[2]);
      return (Math.PI / 4) * d ** 2 * h * feature.pattern_count;
    }
    const cube = feature.primitive.match(
      /cube\s*\(\s*\[([\d.]+),\s*([\d.]+),\s*([\d.]+)\]/,
    );
    if (cube) {
      return (
        Number(cube[1]) * Number(cube[2]) * Number(cube[3]) * feature.pattern_count
      );
    }
    return 0;
  }
  if (feature.type === "PROFILE_ZONE") {
    return feature.volume_cm3 ?? 0;
  }
  return 0;
}

/** Σ аналитических объёмов включённых фич, см³. */
export function featuresVolumeCm3(features: ConstructorFeature[]): number {
  return features.reduce((sum, feature) => sum + featureVolumeCm3(feature), 0);
}
