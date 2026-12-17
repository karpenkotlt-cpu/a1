import { describe, expect, it } from "vitest";

import type { RecognizedRouteFeature, SuggestedRoute } from "@/lib/constructor-types";
import { linkScadParamsToRoute } from "@/lib/scadFeatureExtractor";

function feature(partial: Partial<RecognizedRouteFeature>): RecognizedRouteFeature {
  return {
    step_order: 10,
    setup_number: 1,
    operation_code: "turning_rough",
    title: "",
    z_start_mm: 0,
    z_end_mm: 10,
    diameter_mm: 0,
    length_mm: 10,
    volume_mm3: 0,
    hole_count: 1,
    source_type: "stl_auto",
    ...partial,
  };
}

function route(features: RecognizedRouteFeature[]): SuggestedRoute {
  return {
    part_family: "rod",
    needs_reposition: true,
    recommended_aux_codes: [],
    features,
    stock_diameter_mm: 250,
    stock_length_mm: 74,
    stock_box_mm: null,
    blank_volume_mm3: 0,
    net_volume_mm3: 0,
    removed_volume_mm3: 0,
    chamfer_count: 0,
    groove_count: 0,
  };
}

const CODE = [
  "// Колесо",
  "bore_d = 55;      // [30:1:80] Отверстие",
  "hub_d = 88;",
  "rim_d = 221;",
  "groove_d = 202;",
  "width = 40;",
].join("\n");

describe("linkScadParamsToRoute", () => {
  it("матчит Ø перехода с переменной-диаметром и радиусом", () => {
    const linked = linkScadParamsToRoute(
      route([
        feature({ operation_code: "turning_rough", diameter_mm: 221 }),
        feature({ operation_code: "boring", diameter_mm: 55 }),
      ]),
      CODE,
    );
    const [rim, bore] = linked.features;
    expect(rim.scad_param_names).toContain("rim_d");
    expect(bore.scad_param_names).toContain("bore_d");
    expect(bore.scad_line_range).toEqual([2, 2]);
  });

  it("кольцевая выточка получает и Ø, и Ø границы", () => {
    const linked = linkScadParamsToRoute(
      route([
        feature({
          operation_code: "boring",
          diameter_mm: 202,
          inner_diameter_mm: 88,
        }),
      ]),
      CODE,
    );
    expect(linked.features[0].scad_param_names).toEqual(
      expect.arrayContaining(["groove_d", "hub_d"]),
    );
  });

  it("переход без Ø (чистовая) и пустой код — без привязки", () => {
    const finish = feature({
      operation_code: "turning_finish",
      diameter_mm: 0,
    });
    const linked = linkScadParamsToRoute(route([finish]), CODE);
    expect(linked.features[0].scad_param_names).toBeUndefined();

    const empty = linkScadParamsToRoute(
      route([feature({ diameter_mm: 88 })]),
      "",
    );
    expect(empty.features[0].scad_param_names).toBeUndefined();
  });

  it("мелкие переменные (меньше 2) не матчатся", () => {
    const linked = linkScadParamsToRoute(
      route([feature({ diameter_mm: 88 })]),
      ["one = 1;", "hub_d = 88;"].join("\n"),
    );
    expect(linked.features[0].scad_param_names).toEqual(["hub_d"]);
  });

  it("полу-Ø матчит только радиусные имена (анти-фантом kw2_width)", () => {
    // Ширина паза 5 мм НЕ является источником фрезерной Ø10 (КП «Червяк»),
    // а переменная-радиус r_hub = 44 матчит переход Ø88
    const code = ["kw2_width = 5;", "r_hub = 44;", "hub_d = 88;"].join("\n");
    const mill = linkScadParamsToRoute(
      route([feature({ operation_code: "milling", diameter_mm: 10 })]),
      code,
    );
    expect(mill.features[0].scad_param_names).toBeUndefined();

    const turn = linkScadParamsToRoute(
      route([feature({ operation_code: "turning_rough", diameter_mm: 88 })]),
      code,
    );
    expect(turn.features[0].scad_param_names).toEqual(["r_hub", "hub_d"]);
  });

  it("не мутирует исходный маршрут", () => {
    const src = route([feature({ diameter_mm: 55 })]);
    const snapshot = JSON.stringify(src);
    linkScadParamsToRoute(src, CODE);
    expect(JSON.stringify(src)).toBe(snapshot);
  });
});
