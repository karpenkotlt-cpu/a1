export const PILOT_FEATURES = {
  hole: "Отверстие",
  pocket: "Карман",
  slot: "Паз",
  external_cylindrical_step: "Наружная цилиндрическая ступень",
};

export const PILOT_DIMENSIONS = {
  diameter_mm: "Диаметр",
  depth_mm: "Глубина",
  length_mm: "Длина",
  width_mm: "Ширина",
};

type JsonRecord = Record<string, unknown>;
export type AnnotationFormat = "step" | "stl";
type FeatureKind = keyof typeof PILOT_FEATURES;
type Dimensions = Partial<Record<keyof typeof PILOT_DIMENSIONS, number>>;

interface PilotFeature {
  label_id: string;
  kind: FeatureKind;
  anchor: number;
  dimensions_mm?: Dimensions;
}

interface ModelLabels extends JsonRecord {
  revision_sha256: string;
  features: PilotFeature[];
}

interface DraftReference extends JsonRecord {
  step: ModelLabels;
  stl: ModelLabels;
}

interface AnnotationBinding {
  index: number;
  reference: DraftReference;
  formats: AnnotationFormat[];
}

export interface PilotAnnotationFile {
  filename: string;
  parts: JsonRecord[];
}

export interface AnnotationModel {
  meshHash: string;
  step?: { revision: string; occurrenceId: string | null };
}

export interface PickedAnnotation {
  stepFaceId: number | null;
  triangleIndex: number;
}

export type AnnotationAnchorCheck = (format: AnnotationFormat, anchor: number) => boolean;

function isRecord(value: unknown): value is JsonRecord {
  return value != null && typeof value === "object" && !Array.isArray(value);
}

export function isPilotFeatureKind(kind: string): kind is FeatureKind {
  return Object.hasOwn(PILOT_FEATURES, kind);
}

function isPilotFeature(value: unknown): value is PilotFeature {
  return isRecord(value) && typeof value.label_id === "string" && value.label_id.length > 0
    && typeof value.kind === "string" && isPilotFeatureKind(value.kind)
    && typeof value.anchor === "number" && Number.isInteger(value.anchor) && value.anchor >= 0
    && (value.dimensions_mm === undefined || (isRecord(value.dimensions_mm)
      && Object.entries(value.dimensions_mm).every(([key, dimension]) =>
        Object.hasOwn(PILOT_DIMENSIONS, key) && typeof dimension === "number" && Number.isFinite(dimension),
      )));
}

function isModelLabels(value: unknown): value is ModelLabels {
  return isRecord(value) && typeof value.revision_sha256 === "string"
    && /^[a-f0-9]{64}$/.test(value.revision_sha256)
    && Array.isArray(value.features) && value.features.every(isPilotFeature);
}

export function readAnnotationFile(filename: string, text: string): PilotAnnotationFile {
  const parsed: unknown = JSON.parse(text.replace(/^\uFEFF/, ""));
  if (!Array.isArray(parsed) || !parsed.every(isRecord)) {
    throw new Error("Выберите JSON-манифест пар STEP и STL.");
  }
  return { filename, parts: parsed };
}

export function findAnnotationDraft(
  file: PilotAnnotationFile,
  model: AnnotationModel,
): AnnotationBinding | null {
  const matches = file.parts.flatMap((part, index) => {
    const ref = part.reference;
    if (!isRecord(ref) || ref.kind !== "draft" || typeof ref.annotation_source !== "string"
      || !isModelLabels(ref.step) || !isModelLabels(ref.stl)
      || ref.step.features.some(({ anchor }) => anchor < 1)) return [];
    const stlMatches = ref.stl.revision_sha256 === model.meshHash;
    if (model.step ? ref.step.revision_sha256 !== model.step.revision
      || (part.occurrence_id ?? null) !== model.step.occurrenceId : !stlMatches) return [];

    const formats: AnnotationFormat[] = model.step ? (stlMatches ? ["step", "stl"] : ["step"]) : ["stl"];
    const reference: DraftReference = { ...ref, step: ref.step, stl: ref.stl };
    return [{ index, reference, formats }];
  });
  const exactPair = matches.filter(({ formats }) => formats.length === 2);
  if (exactPair.length === 1) return exactPair[0];
  if (matches.length > 1) throw new Error("Для этой модели найдено несколько подходящих черновиков.");
  return matches[0] ?? null;
}

export function listDraftFeatures(binding: AnnotationBinding) {
  const rows = new Map<string, { id: string; step?: PilotFeature; stl?: PilotFeature }>();
  for (const format of ["step", "stl"] as const) {
    for (const feature of binding.reference[format].features) {
      const row = rows.get(feature.label_id) ?? { id: feature.label_id };
      row[format] = feature;
      rows.set(feature.label_id, row);
    }
  }
  return [...rows.values()];
}

export function reviewAnnotationDraft(
  binding: AnnotationBinding, anchorExists?: AnnotationAnchorCheck,
): string[] {
  const issues: string[] = [];
  for (const format of ["step", "stl"] as const) {
    const ids = new Set<string>();
    const anchors = new Set<string>();
    const title = format.toUpperCase();
    for (const feature of binding.reference[format].features) {
      const { label_id: id, anchor, kind } = feature;
      const anchorKey = `${kind}:${anchor}`;
      if (ids.has(id)) issues.push(`${title} · повтор идентификатора «${id}».`);
      if (anchors.has(anchorKey)) issues.push(`${title} · опора ${anchor} повторяется у признаков одного типа.`);
      if (anchorExists && binding.formats.includes(format) && !anchorExists(format, anchor)) {
        issues.push(`${title} · опора ${anchor} признака «${id}» отсутствует в текущей сетке.`);
      }
      ids.add(id);
      anchors.add(anchorKey);
    }
  }
  for (const { id, step, stl } of listDraftFeatures(binding)) {
    if (!step || !stl) {
      issues.push(`Для признака «${id}» требуется опора ${step ? "STL" : "STEP"}.`);
    } else if (step.kind !== stl.kind) {
      issues.push(`Для признака «${id}» указаны разные типы в STEP и STL.`);
    }
  }
  return issues;
}

function pickedAnchor(pick: PickedAnnotation, format: AnnotationFormat) {
  const anchor = format === "step" ? pick.stepFaceId : pick.triangleIndex;
  if (anchor == null || !Number.isInteger(anchor) || anchor < (format === "step" ? 1 : 0)) {
    throw new Error("Выберите опору на модели.");
  }
  return anchor;
}

function requireFreeAnchor(
  labels: ModelLabels, format: AnnotationFormat, kind: FeatureKind, anchor: number,
) {
  if (labels.features.some((feature) => feature.anchor === anchor && feature.kind === kind)) {
    throw new Error(`Эта опора ${format.toUpperCase()} уже записана для признака того же типа.`);
  }
}

function updateDraftReference(
  file: PilotAnnotationFile, index: number, reference: DraftReference,
): PilotAnnotationFile {
  const parts = file.parts.slice();
  parts[index] = { ...parts[index], reference };
  return { ...file, parts };
}

export function confirmAnnotationDraft(
  file: PilotAnnotationFile,
  model: AnnotationModel,
  annotationSource: string,
  reviewConfirmed: boolean,
  anchorExists?: AnnotationAnchorCheck,
): PilotAnnotationFile {
  const source = annotationSource.trim();
  if (!source) throw new Error("Укажите источник независимой разметки.");
  if (!reviewConfirmed) throw new Error("Подтвердите независимую сверку STEP и STL.");
  const binding = findAnnotationDraft(file, model);
  if (!binding) throw new Error("В файле нет черновика для этой ревизии и позиции модели.");
  const issues = reviewAnnotationDraft(binding, anchorExists);
  if (issues.length) throw new Error(issues[0]);
  return updateDraftReference(file, binding.index, {
    ...binding.reference,
    kind: "independent",
    annotation_source: source,
  });
}

export function addDraftAnchor(
  file: PilotAnnotationFile,
  model: AnnotationModel,
  pick: PickedAnnotation,
  id: string,
  kind: FeatureKind,
  dimensions: Dimensions,
): PilotAnnotationFile {
  const binding = findAnnotationDraft(file, model);
  if (!binding) throw new Error("В файле нет черновика для этой ревизии и позиции модели.");
  const labelId = id.trim();
  if (!labelId) throw new Error("Введите идентификатор признака.");
  if (!isPilotFeatureKind(kind)) throw new Error("Выберите тип признака.");
  if (!Object.values(dimensions).every((value) => Number.isFinite(value) && value > 0)) {
    throw new Error("Укажите положительные размеры в миллиметрах.");
  }

  const reference = { ...binding.reference };
  const existing = [...reference.step.features, ...reference.stl.features].filter(
    (feature) => feature.label_id === labelId,
  );
  if (existing.some((feature) => feature.kind !== kind)) {
    throw new Error("У этого идентификатора уже указан другой тип признака.");
  }
  const expectedDimensions: Dimensions = {};
  for (const feature of existing) {
    Object.assign(expectedDimensions, feature.dimensions_mm);
  }
  for (const key of Object.keys(dimensions) as (keyof Dimensions)[]) {
    const before = expectedDimensions[key];
    if (before != null && before !== dimensions[key]) {
      throw new Error("Размер отличается от записанного для этого признака.");
    }
  }

  let added = 0;
  for (const format of binding.formats) {
    const anchor = pickedAnchor(pick, format);
    const labels = reference[format];
    const previous = labels.features.find((feature) => feature.label_id === labelId);
    if (previous) {
      if (previous.anchor !== anchor) {
        throw new Error(`У признака «${labelId}» уже есть другая опора ${format.toUpperCase()}.`);
      }
      continue;
    }
    requireFreeAnchor(labels, format, kind, anchor);
    const label: PilotFeature = {
      label_id: labelId,
      kind,
      anchor,
      dimensions_mm: { ...expectedDimensions, ...dimensions },
    };
    reference[format] = { ...labels, features: [...labels.features, label] };
    added += 1;
  }
  if (!added) throw new Error("Опоры этого признака уже есть в черновике.");
  return updateDraftReference(file, binding.index, reference);
}

export function replaceDraftAnchors(
  file: PilotAnnotationFile,
  model: AnnotationModel,
  pick: PickedAnnotation,
  labelId: string,
): PilotAnnotationFile {
  const binding = findAnnotationDraft(file, model);
  if (!binding) throw new Error("В файле нет черновика для этой ревизии и позиции модели.");
  const reference = { ...binding.reference };
  let replaced = false;
  for (const format of binding.formats) {
    const labels = reference[format];
    const previous = labels.features.find((feature) => feature.label_id === labelId);
    if (!previous) continue;

    const anchor = pickedAnchor(pick, format);
    if (previous.anchor === anchor) continue;
    requireFreeAnchor(labels, format, previous.kind, anchor);
    reference[format] = {
      ...labels,
      features: labels.features.map((feature) => feature === previous ? { ...feature, anchor } : feature),
    };
    replaced = true;
  }
  if (!replaced) throw new Error("Выберите другую опору для этого признака.");
  return updateDraftReference(file, binding.index, reference);
}
