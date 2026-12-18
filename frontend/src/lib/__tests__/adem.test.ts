import { describe, expect, it } from "vitest";

import {
  bindingRows,
  measuredLabel,
  notableDifferences,
  passportLimit,
  publishedLabel,
  seriesLabel,
} from "@/lib/adem";
import type { AdemBinding, AdemSource } from "@/lib/types";

const passport: AdemBinding = {
  id: 1,
  entity: "work_center",
  entity_id: 7,
  package_version: "adem90-9.0.0.756-20261217-r1",
  source_path: "GMD/BASE/ademgmd_rerez.mdb",
  table_name: "OBORPTOK",
  row_key: 211,
  title: "16К20",
  fields: {
    model: "16К20",
    group: "токарные любые",
    power_kw: { value: "10", unit: "кВт", column: "ND_MOSHNOS" },
    rpm: { min: "12.5", max: "1600", unit: "об/мин", stepped: true, steps: ["12.5", "1600"] },
    max_part_diameter_mm: { value: "400", unit: "мм", column: "D_MAX_STAN" },
    max_part_diameter_support_mm: { value: "220", unit: "мм", column: "D_MAX_SUP" },
    workspace_mm: { x: null, y: null, z: { value: "2000", unit: "мм", column: "L_MAX_IZD" } },
  },
  confirmed_by_id: 1,
  confirmed_at: null,
};

function source(overrides: Partial<AdemSource> = {}): AdemSource {
  return { package_version: "v1", published_at: null, bindings: [passport], differences: [], suggestions: [], ...overrides };
}

describe("adem source helpers", () => {
  it("formats measured values and series with units", () => {
    expect(measuredLabel({ value: "400", unit: "мм" })).toBe("400 мм");
    expect(measuredLabel(null)).toBeNull();
    expect(seriesLabel(passport.fields.rpm)).toBe("12.5…1600 (2 ст.) об/мин");
  });

  it("lists technical fields of a bound passport", () => {
    const rows = Object.fromEntries(bindingRows(passport));
    expect(rows["Марка / модель"]).toBe("16К20");
    expect(rows["Ø над станиной, мм"]).toBe("400 мм");
    expect(rows["Ø над суппортом, мм"]).toBe("220 мм");
    expect(rows["Ход Z, мм"]).toBe("2000 мм");
    expect(rows["Ход X, мм"]).toBeUndefined();
  });

  it("keeps only conflicts and ADEM-only differences", () => {
    const difference = (field: string, status: AdemSource["differences"][number]["status"]) => ({
      code: `machine:7:${field}`, field, status, kind: "value" as const,
      project_value: null, project_unit: null, adem_value: "10", adem_unit: "кВт",
      note: null, resolution: null,
    });
    const withDifferences = source({
      published_at: "2026-12-17T10:00:00Z",
      differences: [difference("max_rpm", "match"), difference("spindle_power_kw", "adem_only")],
    });
    expect(notableDifferences(withDifferences).map((item) => item.field)).toEqual(["spindle_power_kw"]);
    expect(notableDifferences(null)).toEqual([]);
    expect(publishedLabel(withDifferences)).toBe("17.12.2026");
    expect(publishedLabel(null)).toBe("не опубликована");
  });

  it("reads card limits from the bound passport", () => {
    expect(passportLimit(source(), "max_turning_diameter_mm")).toBe("400 мм");
    expect(passportLimit(source(), "max_rpm")).toBe("12.5…1600 (2 ст.) об/мин");
    expect(passportLimit(source(), "spindle_power_kw")).toBe("10 кВт");
    expect(passportLimit(source(), "workspace_z_mm")).toBe("2000 мм");
    expect(passportLimit(source(), "workspace_x_mm")).toBeNull();
    expect(passportLimit(null, "max_rpm")).toBeNull();
  });
});
