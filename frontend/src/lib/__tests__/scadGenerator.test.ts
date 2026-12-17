import { describe, expect, it } from "vitest";
import { autoTemplateFromScad } from "@/lib/scadGenerator";
import type {
  T1Dimensions,
  T2Dimensions,
  T3Dimensions,
  T4Dimensions,
  T5Dimensions,
} from "@/lib/constructor-types";

const current = {
  t1: { steps: [{ diameter: 20, length: 50 }] } satisfies T1Dimensions,
  t2: {
    outer_steps: [{ diameter: 40, length: 60 }],
    inner_steps: [{ diameter: 20, length: 30 }],
  } satisfies T2Dimensions,
  t3: {
    outer_diameter: 100,
    thickness: 20,
    center_hole_diameter: 10,
  } satisfies T3Dimensions,
  t4: { length: 100, width: 80, height: 20 } satisfies T4Dimensions,
  t5: { length: 100, width: 80, height: 40, removal_ratio: 0.5 } satisfies T5Dimensions,
};

/** Код только с cylinder(...) → токарная семья (detectOperationFamily). */
const rodCode = "rotate([0, 90, 0]) cylinder(h = 304, d = 40, $fn = 64);";

describe("autoTemplateFromScad — ось вращения по поперечной паре", () => {
  it("лежачий вал (ось X, Y≈Z) даёт пруток, а не диск Ø=длине", () => {
    const template = autoTemplateFromScad(
      "T1_STEPPED_SHAFT",
      rodCode,
      [304, 40, 40],
      current,
    );
    expect(template).toEqual({
      type: "T1_STEPPED_SHAFT",
      dimensions: { steps: [{ diameter: 40, length: 304 }] },
    });
  });

  it("вал вдоль Y (X≈Z) — тоже пруток", () => {
    const template = autoTemplateFromScad(
      "T1_STEPPED_SHAFT",
      rodCode,
      [40, 304, 40],
      current,
    );
    expect(template).toEqual({
      type: "T1_STEPPED_SHAFT",
      dimensions: { steps: [{ diameter: 40, length: 304 }] },
    });
  });

  it("стоячий вал (X≈Y≪Z) не меняется", () => {
    const template = autoTemplateFromScad(
      "T1_STEPPED_SHAFT",
      "cylinder(h = 304, d = 40, $fn = 64);",
      [40, 40, 304],
      current,
    );
    expect(template).toEqual({
      type: "T1_STEPPED_SHAFT",
      dimensions: { steps: [{ diameter: 40, length: 304 }] },
    });
  });

  it("диск/колесо (X≈Y>Z) остаётся T3", () => {
    const template = autoTemplateFromScad(
      "T3_FLANGE",
      "cylinder(h = 10, d = 88);",
      [88, 88, 10],
      current,
    );
    expect(template).toEqual({
      type: "T3_FLANGE",
      dimensions: {
        outer_diameter: 88,
        thickness: 10,
        center_hole_diameter: 0,
      },
    });
  });

  it("заменяет подсказку шаблона, когда геометрия соответствует валу", () => {
    const template = autoTemplateFromScad(
      "T4_PLATE",
      rodCode,
      [304, 40, 40],
      current,
    );
    expect(template).toEqual({
      type: "T1_STEPPED_SHAFT",
      dimensions: { steps: [{ diameter: 40, length: 304 }] },
    });
  });

  it("выбирает форму по серверной морфологии при смешанных примитивах SCAD", () => {
    const mixedCode = "difference() { cylinder(d=228.82,h=66); cube([2,2,2]); }";
    const bounds = [228.82, 228.82, 66];
    expect(autoTemplateFromScad("T4_PLATE", mixedCode, bounds, current, "ROTATIONAL_TURNING")?.type)
      .toBe("T3_FLANGE");
    expect(autoTemplateFromScad("T3_FLANGE", mixedCode, bounds, current, "PRISMATIC_MILLING")?.type)
      .toBe("T4_PLATE");
  });
});
