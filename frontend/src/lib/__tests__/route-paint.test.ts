import { afterAll, beforeEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Float32BufferAttribute, Vector3 } from "three";

import { RouteHighlightInfo } from "@/components/constructor/RouteHighlightInfo";
import type {
  PartRecognitionResult,
  RecognizedRouteFeature,
  SetupReference,
  SetupReferenceReport,
  SuggestedRoute,
} from "@/lib/constructor-types";
import {
  analysisFrameCenter,
  analysisToStlMatrix,
  analysisZonePoint,
  cutFrameToAnalysis,
  cutMeshGeometry,
  findSetupResidualRegions,
  formatRouteDimensions,
  matchResidualSetupLinks,
  paintRouteFaces,
  resolveAnnotationAnchor,
  resolveRouteHighlight,
  resolveStepReviewHighlight,
  resolveStoredAnnotationTriangle,
  routeBoundaryPositions,
  type RouteCutMesh,
} from "@/lib/route-paint";
import { selectActiveRouteFeature, useConstructorStore } from "@/stores/constructor";

vi.hoisted(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
  });
});

afterAll(() => vi.unstubAllGlobals());

describe("paintRouteFaces", () => {
  it("paints only indexed walls and preserves triangles between holes", () => {
    const buffer = new Float32Array(6 * 9);
    paintRouteFaces(buffer, [[1, 2], [4, 5]], 6, [1, 0, 0]);
    for (let face = 0; face < 6; face += 1) {
      const channel = face === 1 || face === 4 ? 1 : 0;
      expect(Array.from(buffer.subarray(face * 9, (face + 1) * 9)))
        .toEqual([channel, 0, 0, channel, 0, 0, channel, 0, 0]);
    }
  });

  it("ignores a different surface mesh and out of bounds face ranges", () => {
    const buffer = new Float32Array(2 * 9);
    paintRouteFaces(buffer, [[0, 1]], 4, [1, 0, 0]);
    paintRouteFaces(buffer, [[0, 3], [-1, 1]], 2, [1, 0, 0]);
    expect(buffer.every((component) => component === 0)).toBe(true);
  });
});

const inspectedStep: PartRecognitionResult = {
  schema_version: "2.0.0",
  part_id: "part",
  source: {
    format: "step",
    units_original: "MILLIMETRE",
    revision_sha256: "source",
    mesh_sha256: "mesh",
    healing_applied: [],
    face_triangle_ranges: [[1, 0, 2], [4, 2, 4], [8, 4, 6]],
  },
  geometry_summary: null,
  review_required: true,
  review_reasons: [],
  step_inspection: {
    triangle_count: 6,
    route_triangle_limit: 5,
    unresolved_face_ids: [1, 8],
  },
};

it("maps a picked triangle to the STEP face of the same mesh", () => {
  expect(resolveAnnotationAnchor(inspectedStep, 2, 6, "mesh"))
    .toEqual({ stepFaceId: 4, faceRange: [2, 4] });
  expect(resolveAnnotationAnchor(inspectedStep, 4, 6, "mesh"))
    .toEqual({ stepFaceId: 8, faceRange: [4, 6] });
  expect(resolveAnnotationAnchor(inspectedStep, 2, 6, "other")).toBeNull();
  expect(resolveAnnotationAnchor(inspectedStep, 2, 5, "mesh")).toBeNull();
  expect(resolveAnnotationAnchor(inspectedStep, 6, 6, "mesh")).toBeNull();
  expect(resolveAnnotationAnchor(inspectedStep, 0.5, 6, "mesh")).toBeNull();

  const overlapping: PartRecognitionResult = {
    ...inspectedStep,
    source: { ...inspectedStep.source, face_triangle_ranges: [[1, 0, 3], [4, 2, 4]] },
  };
  expect(resolveAnnotationAnchor(overlapping, 2, 6, "mesh")).toBeNull();
});

it("uses a zero-based triangle index for a plain STL", () => {
  expect(resolveAnnotationAnchor(null, 0, 6, "mesh"))
    .toEqual({ stepFaceId: null, faceRange: [0, 1] });
  expect(resolveAnnotationAnchor(null, -1, 6, "mesh")).toBeNull();
  expect(resolveAnnotationAnchor(null, 0, 6, "")).toBeNull();
});

it("reopens a stored STEP face or STL triangle on the matching mesh", () => {
  expect(resolveStoredAnnotationTriangle(inspectedStep, "step", 4, 6, "mesh")).toBe(2);
  expect(resolveStoredAnnotationTriangle(inspectedStep, "stl", 3, 6, "mesh")).toBe(3);
  expect(resolveStoredAnnotationTriangle(inspectedStep, "step", 99, 6, "mesh")).toBeNull();
  expect(resolveStoredAnnotationTriangle(inspectedStep, "stl", 3, 6, "other")).toBeNull();
  expect(resolveStoredAnnotationTriangle(null, "stl", 0, 6, "mesh")).toBe(0);
});

it("paints only the unresolved B-Rep faces in the same STL revision", () => {
  expect(resolveStepReviewHighlight(inspectedStep, "all", 6, "mesh")?.faceRanges)
    .toEqual([[0, 2], [4, 6]]);
  expect(resolveStepReviewHighlight(inspectedStep, 8, 6, "mesh")?.faceRanges)
    .toEqual([[4, 6]]);
  expect(resolveStepReviewHighlight(inspectedStep, 4, 6, "mesh")).toBeNull();
  expect(resolveStepReviewHighlight(inspectedStep, [4, 8], 6, "mesh")?.faceRanges)
    .toEqual([[2, 4], [4, 6]]);
  expect(resolveStepReviewHighlight(inspectedStep, [4, 99], 6, "mesh")).toBeNull();
  expect(resolveStepReviewHighlight(inspectedStep, [4, 8], 6, "other")).toBeNull();
  expect(resolveStepReviewHighlight(inspectedStep, 8, 5, "mesh")).toBeNull();
  expect(resolveStepReviewHighlight(inspectedStep, "all", 6, "other")).toBeNull();
});

it("offers the STEP face overlay only for a residual region with contacts", () => {
  const cut: RouteCutMesh = {
    vertices: "",
    triangles: "",
    volume_mm3: 32,
    regions: [
      { volume_mm3: 20, bounds_mm: [[0, 0, 0], [1, 2, 10]], triangle_range: [0, 12], step_face_ids: [4, 8] },
      { volume_mm3: 12, bounds_mm: [[2, 0, 0], [3, 2, 6]], triangle_range: [12, 24], step_face_ids: [] },
    ],
  };
  const render = (regionIndex: number | null, showStepFaces = false) => renderToStaticMarkup(
    createElement(RouteHighlightInfo, {
      feature: feature({ operation_code: "review", title: "Остаток" }),
      highlight: showStepFaces ? resolveStepReviewHighlight(inspectedStep, [4, 8], 6, "mesh") : null,
      pinned: true,
      cut,
      regionIndex,
      showStepFaces,
      onClear: () => {},
      onCutRegion: () => {},
      onToggleStepFaces: regionIndex === 0 ? () => {} : undefined,
    }),
  );
  expect(render(null)).not.toContain("Смежные грани STEP");
  expect(render(0)).toContain("4, 8");
  expect(render(0)).toContain("Подсветить грани STEP");
  expect(render(0, true)).toContain("Скрыть подсветку граней STEP");
  expect(render(1)).toContain("Смежные грани STEP · 0");
  expect(render(1)).not.toContain("Подсветить грани STEP");
});

const sourceLink = {
  operation_id: "U2/03",
  cam_name: "DRILLING",
  expected_process: "drilling",
  step_face_ids: [3, 5, 7, 9],
  diameter_mm: 12.2,
  geometry_link_status: "candidate",
  evidence: "Scheme in the setup sheet",
  status: "same_process",
  route_candidates: [],
} satisfies NonNullable<SetupReferenceReport["comparison"]>["geometry_checks"][number];

const setupReport: SetupReferenceReport = {
  status: "compared",
  designation: "Plate",
  source: null,
  expected_stock_mm: [110, 155, 80],
  actual_stock_mm: [110, 155, 80],
  comparison: {
    setup_counts: { sheet: 2, calculation: 2 },
    operation_counts: { sheet: 3, calculation: 2 },
    unlinked_sheet_operations: ["U4/02"],
    geometry_checks: [
      sourceLink,
      { ...sourceLink, step_face_ids: [7, 10],
        geometry_link_status: "confirmed", manual_status: "confirmed" },
      { ...sourceLink, operation_id: "U4/01", step_face_ids: [20] },
    ],
  },
};

it("shows only shared faces and preserves both source and manual setup links", () => {
  const match = matchResidualSetupLinks([6, 7, 10], setupReport);
  expect(match?.map(({ operationId }) => operationId)).toEqual(["U2/03"]);
  expect(match?.[0].links.map(({ sharedFaceIds }) => sharedFaceIds)).toEqual([[7], [7, 10]]);
  expect(match?.[0].links[1].check.manual_status).toBe("confirmed");
  expect(matchResidualSetupLinks([83], setupReport)).toEqual([]);
  expect(matchResidualSetupLinks([7], { ...setupReport, status: "stock_mismatch" })).toBeNull();
  expect(matchResidualSetupLinks([7], { ...setupReport, status: "occurrence_mismatch" })).toBeNull();
  expect(matchResidualSetupLinks(null, setupReport)).toBeNull();

  const html = renderToStaticMarkup(createElement(RouteHighlightInfo, {
    feature: feature({ operation_code: "review", title: "Остаток" }),
    highlight: null,
    pinned: true,
    regionIndex: 0,
    setupMatches: match,
    selectedSetupOperation: "U2/03",
    onToggleSetupOperation: () => {},
    onClear: () => {},
    onCutRegion: () => {},
  }));
  expect(html).toContain("Общие грани 7 · 1 из 4");
  expect(html).toContain("ручная привязка проверена");
  expect(html).toContain("Скрыть общие грани");
  expect(html).not.toContain("U4/01");
});

it("lists all linked regions under their original numbers for a setup operation", () => {
  const cut: RouteCutMesh = {
    vertices: "",
    triangles: "",
    volume_mm3: 40,
    regions: [
      { volume_mm3: 12, bounds_mm: [[0, 0, 0], [1, 2, 6]], triangle_range: [0, 12], step_face_ids: [3] },
      { volume_mm3: 12, bounds_mm: [[2, 0, 0], [3, 2, 6]], triangle_range: [12, 24], step_face_ids: [20] },
      { volume_mm3: 8, bounds_mm: [[4, 0, 0], [5, 2, 4]], triangle_range: [24, 36], step_face_ids: [10] },
      { volume_mm3: 8, bounds_mm: [[6, 0, 0], [7, 2, 4]], triangle_range: [36, 48], step_face_ids: [] },
    ],
  };
  const indices = findSetupResidualRegions(cut.regions, setupReport, "U2/03");
  expect(indices).toEqual([0, 2]);
  expect(findSetupResidualRegions(cut.regions, setupReport, "U4/01")).toEqual([1]);
  expect(findSetupResidualRegions(cut.regions?.slice(0, 1), setupReport, "U4/01")).toEqual([]);
  expect(findSetupResidualRegions(cut.regions?.map((region) => ({ ...region, step_face_ids: null })),
    setupReport, "U4/01")).toBeNull();
  expect(findSetupResidualRegions(cut.regions, { ...setupReport, status: "revision_mismatch" }, "U2/03")).toBeNull();

  const html = renderToStaticMarkup(createElement(RouteHighlightInfo, {
    feature: feature({ operation_code: "review", title: "Остаток" }),
    highlight: null,
    pinned: true,
    cut,
    regionIndex: 0,
    residualFilter: { operationId: "U2/03", regionIndices: indices, onClear: () => {} },
    onClear: () => {},
    onCutRegion: () => {},
  }));
  expect(html).toContain("Области с общими гранями · U2/03 · 2");
  expect(html).toContain("Область 1");
  expect(html).toContain("Область 3");
  expect(html).toContain("Показать все области");
  expect(html).not.toContain("Область 2");
  expect(html).not.toContain("Весь остаток");
});

function feature(partial: Partial<RecognizedRouteFeature>): RecognizedRouteFeature {
  return {
    step_order: 10,
    setup_number: 1,
    operation_code: "turning_rough",
    title: "",
    z_start_mm: 0,
    z_end_mm: 10,
    diameter_mm: 88,
    length_mm: 10,
    volume_mm3: 0,
    hole_count: 1,
    source_type: "stl_auto",
    ...partial,
  };
}

it("isolates one residual region from the same cut mesh", () => {
  const encode = (data: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(data)));
  const cut = {
    vertices: encode(new Float32Array([
      0, 0, 0, 1, 0, 0, 0, 1, 0, 5, 0, 0, 6, 0, 0, 5, 1, 0,
    ]).buffer),
    triangles: encode(new Uint32Array([0, 1, 2, 3, 4, 5]).buffer),
    volume_mm3: 12,
  };
  const region = {
    volume_mm3: 5,
    bounds_mm: [[5, 0, 0], [6, 1, 0]] as [[number, number, number], [number, number, number]],
    triangle_range: [1, 2] as [number, number],
  };
  const all = cutMeshGeometry(cut);
  const subset = cutMeshGeometry(cut, region);
  expect(Array.from(all.index?.array ?? [])).toEqual([0, 1, 2, 3, 4, 5]);
  expect(Array.from(subset.index?.array ?? [])).toEqual([3, 4, 5]);
  all.dispose();
  subset.dispose();
});

describe("resolveRouteHighlight", () => {
  it("uses legacy cylinder bounds as an approximate zone", () => {
    expect(resolveRouteHighlight(feature({ z_start_mm: 10, z_end_mm: -5 }), 40, null))
      .toEqual({
        faceRanges: [],
        cutZones: [],
        approximateZones: [{ radius: 44, zMin: -5, zMax: 10 }],
      });
  });

  it("рисует zone_segments отдельными зонами (конверт не «режет» деталь)", () => {
    const hl = resolveRouteHighlight(
      feature({
        diameter_mm: 32,
        z_start_mm: -189,
        z_end_mm: -102,
        zone_segments: [[-104, -102], [-189, -179]],
      }),
      100,
      null,
    )!;
    expect(hl.approximateZones).toEqual([
      { radius: 16, zMin: -104, zMax: -102 },
      { radius: 16, zMin: -189, zMax: -179 },
    ]);
  });

  it("uses only drawable faces and cut zones for the current mesh", () => {
    const cut = {
      x_mm: 2, y_mm: 0, z_min_mm: 0, z_max_mm: 10, r_inner_mm: 3, r_outer_mm: 5,
    };
    const slot = { x_mm: 0, y_mm: 0, z_min_mm: 0, z_max_mm: 10, width_mm: 2, radius_mm: 4, angle_rad: 0 };
    const step = feature({
      feature_id: "bore",
      face_ranges: [[1, 3], [9, 11]],
      show_cut_zone: true,
      cut_zones: [
        cut,
        { ...cut, z_max_mm: 0 },
        slot,
      ],
    });
    expect(resolveRouteHighlight(step, 10, 10)).toEqual({
      faceRanges: [[1, 3]],
      cutZones: [cut, slot],
      approximateZones: [],
    });
    expect(resolveRouteHighlight(step, 8, 10)).toBeNull();
    expect(resolveRouteHighlight(step, null, 10)).toBeNull();
    expect(resolveRouteHighlight(step, 10, 10, "new-mesh", "old-mesh")).toBeNull();
    expect(resolveRouteHighlight({ ...step, show_cut_zone: false }, 10, 10)?.cutZones)
      .toEqual([]);
  });

  it.each<Partial<RecognizedRouteFeature>>([
    { diameter_mm: 0 },
    { feature_id: "bore", face_ranges: [[-1, 11]] },
  ])("reports no shape when the step cannot be located (%j)", (partial) => {
    expect(resolveRouteHighlight(feature(partial), 10, 10)).toEqual({
      faceRanges: [],
      cutZones: [],
      approximateZones: [],
    });
  });
});

it("preserves separate boundary loops and removes triangulation diagonals", () => {
  const positions = new Float32BufferAttribute([
    0, 0, 0, 1, 0, 0, 0, 1, 0,
    0, 1, 0, 1, 0, 0, 1, 1, 0,
    4, 0, 0, 5, 0, 0, 4, 1, 0,
  ], 3);
  const boundary = routeBoundaryPositions(positions, [[0, 2], [2, 3]]);
  expect(boundary).toHaveLength((4 + 3) * 2 * 3);
  for (let i = 0; i < boundary.length; i += 6) {
    expect(Math.abs(boundary[i] - boundary[i + 3])).toBeLessThanOrEqual(1);
  }
});

it("keeps local slot coordinates in the correct place in model space", () => {
  const matrix = cutFrameToAnalysis({
    origin: [14, 3, 25], u: [0, 0, 1], v: [0, -1, 0], normal: [1, 0, 0],
  });
  const projected = new Vector3(7, 2, 4).applyMatrix4(matrix);
  expect(projected.toArray()).toEqual([18, 1, 32]);
  expect(projected.applyMatrix4(matrix.invert()).toArray()).toEqual([7, 2, 4]);
});

it("formats the Z interval and diameter change for the viewport", () => {
  expect(formatRouteDimensions(feature({ z_start_mm: -5, z_end_mm: 12.5, d_from_mm: 54, d_to_mm: 52 })))
    .toBe("Z -5…12,5 мм · Ø54 → Ø52 мм");
});

function suggestedRoute(): SuggestedRoute {
  return {
    part_family: "rod",
    needs_reposition: false,
    recommended_aux_codes: [],
    features: [feature({ step_order: 10 }), feature({ step_order: 15 })],
    stock_diameter_mm: 90,
    stock_length_mm: 10,
    stock_box_mm: null,
    blank_volume_mm3: 60_000,
    net_volume_mm3: 58_000,
    removed_volume_mm3: 2_000,
    chamfer_count: 0,
    groove_count: 0,
  };
}

function uploadModel(route: SuggestedRoute, recognition?: PartRecognitionResult) {
  useConstructorStore.getState().setModelStl("part", "stl", {
    stl_id: "part",
    bbox_mm: [88, 88, 10],
    v_net_cm3: route.net_volume_mm3 / 1000,
    is_watertight: true,
    valid_for_calculation: true,
    detected_morphology: "rod",
    suggested_route: route,
    recognition,
  });
}

describe("route highlight selection", () => {
  const store = useConstructorStore;
  const active = () => selectActiveRouteFeature(store.getState());

  beforeEach(() => store.setState(store.getInitialState(), true));

  it("keeps STEP inspection on recalculation and resets it with the source model", () => {
    const actions = store.getState();
    actions.setMode("MODEL");
    const route = suggestedRoute();
    uploadModel(route, inspectedStep);
    actions.toggleRouteFeatureSelection(route.features[0]);
    actions.setStepReviewSelection(4);
    expect(store.getState().stepReviewSelection).toBeNull();
    actions.setStepReviewSelection(8);
    expect(active()).toBeNull();
    actions.setCalculatedRoute(route);
    expect(store.getState().stepReviewSelection).toBe(8);
    actions.setStepReviewSelection([4, 99]);
    expect(store.getState().stepReviewSelection).toBe(8);
    actions.setStepReviewSelection([4, 8]);
    expect(store.getState().stepReviewSelection).toEqual([4, 8]);
    uploadModel(route);
    expect(store.getState().stepReviewSelection).toBeNull();
  });

  it("opens a measurable route cut directly and clears it when the route changes", () => {
    const actions = store.getState();
    actions.setMode("MODEL");
    const route = suggestedRoute();
    route.cut_ref = "cut";
    const step = route.features[0];
    step.operation_code = "review";
    step.exact_volume_mm3 = 2500;
    uploadModel(route);

    actions.showRouteCut(step);
    expect(store.getState().selectedRouteFeature).toBe(step);
    expect(store.getState().routeCutRequest).toEqual({ feature: step, ref: "cut" });
    actions.hideRouteCut();
    expect(store.getState().selectedRouteFeature).toBe(step);
    expect(store.getState().routeCutRequest).toBeNull();
    actions.showRouteCut(step);
    actions.setCalculatedRoute(suggestedRoute());
    expect(store.getState().routeCutRequest).toBeNull();
  });

  it("reuses the current cut when switching setup operations or clearing the filter", () => {
    const actions = store.getState();
    actions.setMode("MODEL");
    const route = suggestedRoute();
    route.cut_ref = "cut";
    const step = route.features[0];
    step.operation_code = "review";
    step.exact_volume_mm3 = 2500;
    uploadModel(route, inspectedStep);
    actions.showRouteCut(step, "U2/03");
    expect(store.getState().routeCutRequest).toBeNull();

    actions.setCalculatedRoute(route);
    actions.showRouteCut(step, "U2/03");
    const request = store.getState().routeCutRequest;
    expect(request).toEqual({ feature: step, ref: "cut" });
    expect(store.getState().residualSetupOperationId).toBe("U2/03");
    actions.showRouteCut(step, "U4/01");
    expect(store.getState().routeCutRequest).toBe(request);
    expect(store.getState().residualSetupOperationId).toBe("U4/01");
    actions.showRouteCut(step);
    expect(store.getState().routeCutRequest).toBe(request);
    expect(store.getState().residualSetupOperationId).toBeNull();

    actions.showRouteCut(step, "U2/03");
    actions.setCalculatedRoute({ ...route, cut_ref: "new-cut" });
    expect(store.getState().routeCutRequest).toBeNull();
    expect(store.getState().residualSetupOperationId).toBeNull();
  });

  it("сохраняет заготовку и карту при восстановлении той же модели", () => {
    const actions = store.getState();
    actions.setMode("MODEL");
    uploadModel(suggestedRoute(), inspectedStep);
    const meta = store.getState().modelMeta!;
    actions.setBlankShape("PLATE");
    actions.setPlateDimensionsMm([110, 155, 80]);
    const review = {
      mesh_sha256: inspectedStep.source.mesh_sha256!,
      choices: [{ face_ids: [8], operation: "hole_milling" as const, basis: "Карта U4/01" }],
    };
    actions.setStepHoleReview(review);
    const reference: SetupReference = {
      schema_version: 1,
      purpose: "route_reference",
      part: { designation: "Plate", step_sha256: inspectedStep.source.revision_sha256, occurrence_id: null },
      source: null,
      stock: { length_width_height_mm: [110, 155, 80] },
      setups: [],
      geometry_links: [],
    };
    actions.setSetupReference(reference);
    const approval = {
      fingerprint: "a".repeat(64),
      signature: "b".repeat(64),
      evidence: "По карте наладки",
      approved_by_id: 3,
      approved_by_name: "Технолог",
      approved_at: "2026-12-12T10:00:00Z",
    };
    actions.setStepResidualApproval(approval);
    actions.restoreModelStl("part", "stl", meta);
    expect(store.getState().plateDimensionsMm).toEqual([110, 155, 80]);
    expect(store.getState().stepHoleReview).toEqual(review);
    expect(store.getState().setupReference).toEqual(reference);
    expect(store.getState().stepResidualApproval).toEqual(approval);

    actions.setModelStl("second", "stl", { ...meta, stl_id: "second" }, {
      preserveStock: true, keepScad: false, fromScad: false,
    });
    expect(store.getState().plateDimensionsMm).toBeNull();
    expect(store.getState().stepHoleReview).toBeNull();
    expect(store.getState().setupReference).toBeNull();
    expect(store.getState().stepResidualApproval).toBeNull();

    actions.hydrateFromRequest({
      project_id: "quote-project",
      base_template: null,
      batch_size: 1,
      features: [],
      material: {
        iso_group: "P",
        density_g_cm3: "7.85",
        cost_per_kg: "100",
        scrap_price_per_kg: "0",
        k_mach_rough: "1",
        k_mach_finish: "1",
        tool_wear: "1",
      },
      margin_percent: "0",
      special_tool_cost: "0",
      model_stl_id: "part",
      step_residual_approval: approval,
    }, null);
    expect(store.getState().stepResidualApproval).toEqual(approval);
  });

  it("сохраняет заготовку и параметры венца при передаче CAD", () => {
    const actions = store.getState();
    actions.setBlankShape("ROUND");
    actions.setAllowanceMm(5);
    actions.setStockAssortmentId(42);
    const declarations = {
      gear: { teeth: 110, module_mm: 2, helix_deg: 11.8831, pressure_angle_deg: 20 },
      bore_tolerance: "H7",
      keyway_tolerance: "Js9",
    };
    actions.setModelStl("revision", "stl", {
      stl_id: "revision",
      cad_revision_id: "revision",
      bbox_mm: [228.82, 228.68, 66],
      v_net_cm3: 844.365,
      is_watertight: true,
      valid_for_calculation: true,
      detected_morphology: "ROTATIONAL_TURNING",
      route_declarations: declarations,
    }, { preserveStock: true, keepScad: false, fromScad: true });
    expect(store.getState()).toMatchObject({
      mode: "MODEL",
      blankShape: "ROUND",
      allowanceMm: 5,
      stockAssortmentId: 42,
      modelRouteDeclarations: declarations,
    });
  });

  it("keeps the pinned step during hover and view changes and clears both kinds of selection", () => {
    const actions = store.getState();
    actions.setMode("MODEL");
    const route = suggestedRoute();
    uploadModel(route);
    const [first, second] = route.features;

    actions.setHoveredRouteFeature(first);
    expect(active()).toBe(first);
    actions.toggleRouteFeatureSelection(first);
    actions.setHoveredRouteFeature(second);
    actions.setHoveredRouteFeature(null);
    actions.setViewportMode("25d");
    actions.setViewportMode("split");
    actions.setLeftTab("model");
    expect(active()).toBe(first);

    actions.toggleRouteFeatureSelection(second);
    expect(active()).toBe(second);
    actions.toggleRouteFeatureSelection(second);
    expect(active()).toBeNull();
    actions.setHoveredRouteFeature(first);
    actions.clearRouteHighlight();
    expect(active()).toBeNull();
  });

  it("does not reuse a selection or late preview from a replaced route", () => {
    const actions = store.getState();
    const route = suggestedRoute();
    actions.setMode("MODEL");
    uploadModel(route);
    actions.toggleRouteFeatureSelection(route.features[0]);
    const updated = suggestedRoute();
    actions.setModelRoute("part", updated, {});
    actions.setHoveredRouteFeature(route.features[0]);
    actions.toggleRouteFeatureSelection(route.features[0]);
    expect(active()).toBeNull();
    actions.toggleRouteFeatureSelection(updated.features[0]);
    expect(active()).toBe(updated.features[0]);
  });

  it("keeps a SCAD selection while an STL upload completes in the background", () => {
    const actions = store.getState();
    const code = "cylinder(h=10, d=88);";
    const meta = {
      bbox_mm: [88, 88, 10],
      v_net_cm3: 58,
      valid_for_calculation: true,
      compile_ms: 100,
      suggested_route: suggestedRoute(),
    };
    actions.setMode("SCAD_CUSTOMIZER");
    actions.setScadCode(code);
    actions.setScadPreview(code, "compiled", meta);
    const scadRoute = store.getState().suggestedRoute!;
    actions.toggleRouteFeatureSelection(scadRoute.features[0]);

    const modelRoute = suggestedRoute();
    uploadModel(modelRoute);
    expect(active()).toBe(scadRoute.features[0]);
    actions.setLeftTab("model");
    expect(store.getState().suggestedRoute).toBe(modelRoute);
    expect(active()).toBeNull();
    actions.setLeftTab("scad");
    expect(store.getState().suggestedRoute).toBe(scadRoute);
    actions.toggleRouteFeatureSelection(scadRoute.features[1]);
    actions.setScadPreview(code, "recompiled", { ...meta, suggested_route: suggestedRoute() });
    expect(active()).toBeNull();
  });

  it("устраняет сохранённую доработку при замене модели", () => {
    const actions = store.getState();
    store.setState({ modelStlId: "saved-stl", blankStrategy: "REWORK_ONLY", features: [{
      type: "SURFACE_TAG", id: "tag", enabled: true, feature_id: "tag",
      name: "Торец", surface_kind: "FACE", manual_area_dm2: 1, tolerance: "IT7",
    }] });
    const route = suggestedRoute();
    const meta = {
      stl_id: "saved-stl", bbox_mm: [88, 88, 10], v_net_cm3: 58,
      is_watertight: true, valid_for_calculation: true, detected_morphology: "rod",
      suggested_route: route,
    };
    actions.restoreModelStl("saved-stl", "stl", meta);
    expect(store.getState().blankStrategy).toBe("REWORK_ONLY");
    expect(store.getState().features).toHaveLength(1);

    uploadModel(route);
    expect(store.getState()).toMatchObject({ modelStlId: "part", blankStrategy: "BAR_OR_PLATE", features: [] });
  });

  it("открывает расчёт новой детали без данных архивного КП", () => {
    store.setState({
      mode: "SCAD_RAW_CODE",
      leftTab: "scad",
      scadCode: "cylinder(h=10, d=88);",
      partName: "Старая деталь",
      materialId: 7,
      batchSize: 400,
    });
    store.getState().setModelStl("new-cad", "stl", {
      stl_id: "new-cad",
      cad_revision_id: "new-cad",
      bbox_mm: [30, 30, 12],
      v_net_cm3: 8.5,
      is_watertight: true,
      valid_for_calculation: true,
      detected_morphology: "ROTATIONAL_TURNING",
    }, { preserveStock: false, keepScad: false, fromScad: false, newPart: true });

    expect(store.getState()).toMatchObject({
      mode: "MODEL",
      leftTab: "model",
      modelStlId: "new-cad",
      scadCode: "",
      partName: "",
      materialId: null,
      batchSize: store.getInitialState().batchSize,
    });
  });

  it("обновляет признаки при изменении параметра SCAD и убирает удалённый вырез", () => {
    const actions = store.getState();
    const meta = {
      bbox_mm: [60, 60, 20], v_net_cm3: 68, valid_for_calculation: true, compile_ms: 5,
    };
    const code = (diameter: number) => `
diameter = ${diameter};
difference() {
  cube([60, 60, 20]);
  translate([30, 30, -1]) cylinder(h=22, d=diameter);
}`;
    actions.setMode("SCAD_RAW_CODE");
    actions.setScadCode(code(12));
    actions.setScadPreview(code(12), "stl", meta);
    const id = store.getState().features[0].id;
    expect(store.getState().features).toMatchObject([{ type: "HOLE_ARRAY", diameter: 12 }]);
    store.setState({ features: store.getState().features.map((feature) => ({ ...feature, origin: undefined })) });
    actions.setScadPreview(code(12), "stl", meta);
    expect(store.getState().features).toMatchObject([{ id, origin: "scad" }]);

    actions.setScadCode(code(15));
    actions.setScadPreview(code(15), "stl", meta);
    expect(store.getState().features).toMatchObject([{ id, diameter: 15 }]);

    const plate = "cube([60, 60, 20]);";
    actions.setScadCode(plate);
    actions.setScadPreview(plate, "stl", meta);
    expect(store.getState().features).toEqual([]);
  });
});

describe("analysisToStlMatrix — разворот зон канонизированного маршрута", () => {
  it("null без канонизации (стоячая деталь / нет маршрута)", () => {
    expect(analysisToStlMatrix(null)).toBeNull();
    expect(analysisToStlMatrix(undefined)).toBeNull();
  });

  it("ось X: ось анализа Z ложится на ось детали X", () => {
    const m = analysisToStlMatrix("x")!;
    const v = new Vector3(0, 0, 1).applyMatrix4(m);
    expect(v.x).toBeCloseTo(-1);
    expect(v.y).toBeCloseTo(0);
    expect(v.z).toBeCloseTo(0);
  });

  it("ось Y: ось анализа Z ложится на ось детали Y", () => {
    const m = analysisToStlMatrix("y")!;
    const v = new Vector3(0, 0, 1).applyMatrix4(m);
    expect(v.x).toBeCloseTo(0);
    expect(v.y).toBeCloseTo(1);
    expect(v.z).toBeCloseTo(0);
  });

  it("круглый трип: бэкенд-поворот вперёд + разворот фронта = исходная точка", () => {
    const fwdX = (p: [number, number, number]) =>
      [p[2], p[1], -p[0]] as [number, number, number];
    const fwdY = (p: [number, number, number]) =>
      [p[0], -p[2], p[1]] as [number, number, number];
    const points: [number, number, number][] = [
      [3, -2, 5],
      [10, 0, 300],
      [-7, 4, 12],
    ];
    for (const [fwd, axis] of [
      [fwdX, "x"],
      [fwdY, "y"],
    ] as const) {
      const m = analysisToStlMatrix(axis)!;
      for (const p of points) {
        const f = fwd(p);
        const back = new Vector3(...f).applyMatrix4(m);
        expect(back.x).toBeCloseTo(p[0]);
        expect(back.y).toBeCloseTo(p[1]);
        expect(back.z).toBeCloseTo(p[2]);
      }
    }
  });

  it("зона анализа ложится НА лежачий вал (регресс «установка 2 вне модели»)", () => {
    // Вал Ø40×304 лежит вдоль X: bbox-центр (152, 0, 20). Система анализа:
    // ось — Z, деталь z=−304..0, зоны подрезки z=−307..−304 и 0..3.
    const m = analysisToStlMatrix("x")!;
    const center = new Vector3(152, 0, 20);
    const ac = analysisFrameCenter(center, m);
    // R_fwd·c = (c.z, c.y, −c.x) = (20, 0, −152)
    expect(ac.x).toBeCloseTo(20);
    expect(ac.y).toBeCloseTo(0);
    expect(ac.z).toBeCloseTo(-152);
    const surface = (z: number, angle: number) =>
      analysisZonePoint(ac, 20, angle, z, m);
    // Торец z=0 → оригинал x=0; угол 0 → +Z от центра сечения (z=40)
    let p = surface(0, 0);
    expect(p.x).toBeCloseTo(0);
    expect(p.y).toBeCloseTo(0);
    expect(p.z).toBeCloseTo(40);
    // Дальняя зона подрезки z=−304 → торец x=304 (НЕ x≈456 за деталью)
    p = surface(-304, Math.PI / 2);
    expect(p.x).toBeCloseTo(304);
    expect(p.y).toBeCloseTo(20);
    expect(p.z).toBeCloseTo(20);
    // Припуск заготовки z=−307 → 3 мм ЗА торцом детали (на заготовке)
    p = surface(-307, 0);
    expect(p.x).toBeCloseTo(307);
    expect(p.z).toBeCloseTo(40);
  });

  it("фрезерный переход получает approximateZone-маркер (раньше — невидим)", () => {
    const mill: RecognizedRouteFeature = {
      ...feature({}),
      operation_code: "milling",
      diameter_mm: 20,
      z_start_mm: 10,
      z_end_mm: 40,
    };
    const hl = resolveRouteHighlight(mill, 100, null)!;
    expect(hl.approximateZones).not.toBeNull();
    expect(hl.approximateZones.length).toBe(1);
    expect(hl.approximateZones[0]!.radius).toBe(10);
  });
});
