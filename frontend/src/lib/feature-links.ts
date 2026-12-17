import type {
  ConstructorFeature,
  OperationBreakdown,
} from "@/lib/constructor-types";

/** P3 «Связка вьюпорт ↔ дерево ↔ цена»: соответствие конструктивного
 * элемента операциям маршрута. Коды операций задаёт справочник /rates,
 * поэтому матчинг — по подстрокам кода/имени (без изменения контракта
 * расчёта); PROFILE_ZONE связывается точно по operation_code. */

function matchesAny(operation: OperationBreakdown, stems: string[]): boolean {
  const haystack = `${operation.code} ${operation.name}`.toUpperCase();
  return stems.some((stem) => haystack.includes(stem));
}

/** Операции, в которые вносит вклад фича (эвристика по типу перехода). */
export function operationsForFeature(
  feature: ConstructorFeature,
  operations: OperationBreakdown[],
): OperationBreakdown[] {
  let stems: string[] = [];
  switch (feature.type) {
    case "HOLE_ARRAY":
      // С резьбой — сверление + нарезание; иначе только сверление
      stems = feature.thread
        ? ["DRILL", "СВЕРЛ", "TAP", "РЕЗЬБ"]
        : ["DRILL", "СВЕРЛ"];
      break;
    case "RECT_POCKET":
    case "CSG_FEATURE":
      if (feature.type === "CSG_FEATURE") {
        if (feature.process_type === "DRILL_HOLE") {
          stems = ["DRILL", "СВЕРЛ"];
          break;
        }
        if (feature.process_type === "BORE_H7") {
          stems = ["TURN_CNC_INT", "INT", "РАСТОЧ", "BORE"];
          break;
        }
        stems = ["MILL", "ФРЕЗЕР"];
        break;
      }
      stems = ["MILL", "ФРЕЗЕР"];
      break;
    case "SURFACE_TAG":
      stems =
        feature.surface_kind === "BORE"
          ? ["TURN_CNC_INT", "INT", "РАСТОЧ", "BORE"]
          : ["TURN", "ТОКАР", "MILL", "ФРЕЗЕР"];
      break;
    case "PROFILE_ZONE":
      // Точная связь: операция выбрана в фиче из справочника
      return operations.filter((op) => op.code === feature.operation_code);
  }
  return operations.filter((op) => matchesAny(op, stems));
}

/** Самая дорогая операция маршрута (по стоимости) — «топ по стоимости». */
export function topOperation(
  operations: OperationBreakdown[],
): OperationBreakdown | null {
  if (operations.length === 0) return null;
  return operations.reduce((top, op) =>
    parseFloat(op.cost) > parseFloat(top.cost) ? op : top,
  );
}

/** Фичи, связанные с операцией (обратная связь к дереву/вьюпорту). */
export function featureIdsForOperation(
  operation: OperationBreakdown,
  features: ConstructorFeature[],
): string[] {
  return features
    .filter(
      (feature) =>
        feature.enabled &&
        operationsForFeature(feature, [operation]).length > 0,
    )
    .map((feature) => feature.id);
}
