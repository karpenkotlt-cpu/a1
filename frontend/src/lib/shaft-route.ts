import type { SteppedShaftReport, SuggestedRoute } from "@/lib/constructor-types";

export function shaftSuggestedRoute(report: SteppedShaftReport): SuggestedRoute {
  const { stock, steps } = report;
  return {
    part_family: "rod",
    needs_reposition: new Set(steps.map((step) => step.setup_number)).size > 2,
    recommended_aux_codes: [],
    features: steps.map((step) => ({
      ...step.geometry,
      step_order: step.step_order,
      setup_number: step.setup_number,
      setup_title: step.setup_number === 0 ? "Подготовка заготовки" : "Токарный",
      operation_code: step.operation_code,
      title: step.title,
      plan_step_id: step.step_id,
      depends_on: step.depends_on,
      length_mm: step.geometry.z_end_mm - step.geometry.z_start_mm,
      volume_mm3: step.removed_mm3 ?? 0,
      exact_volume_mm3: step.removed_mm3,
      hole_count: 1,
      source_type: "scad_auto",
      show_cut_zone: step.geometry.cut_zones.length > 0,
      resources: step.resources,
      assigned_resource: step.assigned_resource,
    })),
    stock_diameter_mm: stock.purchase.diameter_mm,
    stock_length_mm: stock.purchase.length_mm,
    stock_box_mm: null,
    blank_volume_mm3: stock.purchase.volume_mm3,
    net_volume_mm3: stock.purchase.volume_mm3 - report.total_removed_mm3,
    removed_volume_mm3: report.total_removed_mm3,
    remaining_removed_mm3: report.remaining_removed_mm3,
    chamfer_count: 0,
    groove_count: 0,
    stock_center_xy: report.stock_center_xy,
    stock_z_start_mm: report.stock_z_start_mm,
    mesh_face_count: report.mesh_face_count,
    mesh_sha256: report.mesh_sha256,
    cut_ref: report.cut_ref,
    axis_rotation: report.axis_rotation,
    diagnostics: report.diagnostics,
  };
}
