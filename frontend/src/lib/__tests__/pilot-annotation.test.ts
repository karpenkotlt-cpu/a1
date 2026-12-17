import { describe, expect, it } from "vitest";

import {
  addDraftAnchor,
  confirmAnnotationDraft,
  findAnnotationDraft,
  listDraftFeatures,
  readAnnotationFile,
  replaceDraftAnchors,
  reviewAnnotationDraft,
} from "@/lib/pilot-annotation";

const stepSha = "a".repeat(64);
const stlSha = "b".repeat(64);
const otherSha = "c".repeat(64);
const model = { meshHash: stlSha, step: { revision: stepSha, occurrenceId: "1.1" } };
const pick = { stepFaceId: 7, triangleIndex: 2522 };

function part(referenceKind = "draft", meshHash = stlSha) {
  return {
    name: "Plate",
    step: "plate.step",
    stl: "plate.stl",
    occurrence_id: "1.1",
    bbox_mm: [10, 20, 30],
    reference: {
      kind: referenceKind,
      annotation_source: "Setup sheet",
      step: { revision_sha256: stepSha, features: [] },
      stl: { revision_sha256: meshHash, features: [] },
    },
  };
}

describe("pilot annotation draft", () => {
  it("appends both anchors only for the exact STEP tessellation", () => {
    const original = part();
    const otherPart = part("independent", otherSha);
    const file = readAnnotationFile("pilot.json", "\uFEFF" + JSON.stringify([original, otherPart]));
    const updated = addDraftAnchor(file, model, pick, "U2/03-7", "hole", { diameter_mm: 12.2 });

    expect(file.parts).toEqual([original, otherPart]);
    expect(updated.parts[1]).toEqual(otherPart);
    expect(updated.parts[0]).toMatchObject({
      step: "plate.step",
      stl: "plate.stl",
      reference: {
        kind: "draft",
        annotation_source: "Setup sheet",
        step: { revision_sha256: stepSha, features: [{ label_id: "U2/03-7", kind: "hole", anchor: 7, dimensions_mm: { diameter_mm: 12.2 } }] },
        stl: { revision_sha256: stlSha, features: [{ label_id: "U2/03-7", kind: "hole", anchor: 2522, dimensions_mm: { diameter_mm: 12.2 } }] },
      },
    });
  });

  it("records separate STEP and STL anchors under the same label", () => {
    const file = readAnnotationFile("pilot.json", JSON.stringify([part("draft", otherSha)]));
    const stepOnly = addDraftAnchor(file, model, pick, "hole", "hole", { diameter_mm: 12.2 });
    expect(findAnnotationDraft(stepOnly, model)?.formats).toEqual(["step"]);
    expect(stepOnly.parts[0]).toMatchObject({ reference: { stl: { features: [] } } });

    const stlModel = { meshHash: otherSha };
    const separatePick = { triangleIndex: 0, stepFaceId: null };
    const complete = addDraftAnchor(stepOnly, stlModel, separatePick, "hole", "hole", {});
    expect(complete.parts[0]).toMatchObject({ reference: {
      step: { features: [{ label_id: "hole", anchor: 7 }] },
      stl: { features: [{ label_id: "hole", anchor: 0, dimensions_mm: { diameter_mm: 12.2 } }] },
    } });
    expect(() => addDraftAnchor(stepOnly, stlModel, separatePick, "hole", "hole", { diameter_mm: 14 }))
      .toThrow("Размер отличается");
    expect(() => addDraftAnchor(stepOnly, stlModel, separatePick, "hole", "slot", {}))
      .toThrow("другой тип признака");
  });

  it("rejects stale positions and edits to completed references", () => {
    const file = readAnnotationFile("pilot.json", JSON.stringify([part()]));
    expect(findAnnotationDraft(file, { ...model, step: { ...model.step, occurrenceId: "1.2" } })).toBeNull();
    expect(findAnnotationDraft(file, { ...model, step: { ...model.step, revision: otherSha } })).toBeNull();
    expect(findAnnotationDraft(file, { meshHash: otherSha })).toBeNull();
    const confirmed = readAnnotationFile("pilot.json", JSON.stringify([part("independent")]));
    expect(() => addDraftAnchor(confirmed, model, pick, "hole", "hole", {})).toThrow("нет черновика");
  });

  it("keeps the original when the second format already uses the anchor", () => {
    const file = readAnnotationFile("pilot.json", JSON.stringify([part()]));
    const stlOnly = addDraftAnchor(file, { meshHash: stlSha }, { ...pick, stepFaceId: null }, "old", "hole", {});
    expect(() => addDraftAnchor(stlOnly, model, pick, "new", "hole", {})).toThrow("опора STL уже записана");
    expect(stlOnly.parts[0]).toMatchObject({
      reference: { step: { features: [] }, stl: { features: [{ label_id: "old", anchor: 2522 }] } },
    });
  });

  it("lists paired features and allows replacing their anchors without changing dimensions", () => {
    const file = readAnnotationFile("pilot.json", JSON.stringify([part()]));
    const marked = addDraftAnchor(file, model, pick, "hole", "hole", { diameter_mm: 12.2 });
    const binding = findAnnotationDraft(marked, model);
    expect(binding).not.toBeNull();
    expect(listDraftFeatures(binding!)).toEqual([{
      id: "hole",
      step: { label_id: "hole", kind: "hole", anchor: 7, dimensions_mm: { diameter_mm: 12.2 } },
      stl: { label_id: "hole", kind: "hole", anchor: 2522, dimensions_mm: { diameter_mm: 12.2 } },
    }]);

    const replaced = replaceDraftAnchors(marked, model, { stepFaceId: 5, triangleIndex: 1803 }, "hole");
    expect(replaced.parts[0]).toMatchObject({ reference: {
      kind: "draft",
      annotation_source: "Setup sheet",
      step: { features: [{ label_id: "hole", anchor: 5, dimensions_mm: { diameter_mm: 12.2 } }] },
      stl: { features: [{ label_id: "hole", anchor: 1803, dimensions_mm: { diameter_mm: 12.2 } }] },
    } });
    expect(findAnnotationDraft(marked, model)?.reference.stl.features[0].anchor).toBe(2522);
  });

  it("keeps unpaired records and rejects collisions when replacing anchors", () => {
    const file = readAnnotationFile("pilot.json", JSON.stringify([part()]));
    const raw = { meshHash: stlSha };
    const partial = addDraftAnchor(file, raw, pick, "stl-only", "hole", {});
    expect(listDraftFeatures(findAnnotationDraft(partial, model)!)).toMatchObject([
      { id: "stl-only", stl: { anchor: 2522 } },
    ]);

    const replaced = replaceDraftAnchors(partial, model, { stepFaceId: 5, triangleIndex: 1803 }, "stl-only");
    expect(replaced.parts[0]).toMatchObject({ reference: {
      step: { features: [] },
      stl: { features: [{ label_id: "stl-only", anchor: 1803 }] },
    } });
    const marked = addDraftAnchor(partial, model, { stepFaceId: 5, triangleIndex: 1803 }, "hole", "hole", {});
    expect(() => replaceDraftAnchors(marked, model, pick, "hole")).toThrow("опора STL уже записана");
    expect(findAnnotationDraft(marked, model)?.reference.step.features[0].anchor).toBe(5);
  });

  it("reports missing, conflicting, duplicate and stale anchors in a draft", () => {
    const source = part();
    const raw = {
      ...source,
      reference: {
        ...source.reference,
        step: { ...source.reference.step, features: [
          { label_id: "missing", kind: "hole", anchor: 7 },
          { label_id: "different", kind: "hole", anchor: 7 },
          { label_id: "different", kind: "hole", anchor: 8 },
        ] },
        stl: { ...source.reference.stl, features: [
          { label_id: "different", kind: "slot", anchor: 2522 },
        ] },
      },
    };
    const file = readAnnotationFile("pilot.json", JSON.stringify([raw]));
    const binding = findAnnotationDraft(file, model)!;
    const issues = reviewAnnotationDraft(binding, (format, anchor) => format !== "stl" || anchor !== 2522);
    expect(issues).toEqual([
      "STEP · опора 7 повторяется у признаков одного типа.",
      "STEP · повтор идентификатора «different».",
      "STL · опора 2522 признака «different» отсутствует в текущей сетке.",
      "Для признака «missing» требуется опора STL.",
      "Для признака «different» указаны разные типы в STEP и STL.",
    ]);
    expect(() => confirmAnnotationDraft(file, model, "Чертёж", true)).toThrow("опора 7 повторяется");
  });

  it("exports an independent copy only after review and a source are supplied", () => {
    const unrelated = part("draft", otherSha);
    const file = readAnnotationFile("pilot.json", JSON.stringify([part(), unrelated]));
    const marked = addDraftAnchor(file, model, pick, "hole", "hole", { diameter_mm: 12.2 });
    expect(() => confirmAnnotationDraft(marked, model, "", true)).toThrow("источник");
    expect(() => confirmAnnotationDraft(marked, model, "Чертёж", false)).toThrow("Подтвердите");
    expect(() => confirmAnnotationDraft(marked, model, "Чертёж", true, () => false)).toThrow("отсутствует");

    const verified = confirmAnnotationDraft(marked, model, " Чертёж №1 ", true, () => true);
    expect(marked.parts[0]).toMatchObject({ reference: { kind: "draft", annotation_source: "Setup sheet" } });
    expect(verified.parts[0]).toMatchObject({ reference: {
      kind: "independent",
      annotation_source: "Чертёж №1",
      step: { revision_sha256: stepSha, features: [{ label_id: "hole", anchor: 7 }] },
      stl: { revision_sha256: stlSha, features: [{ label_id: "hole", anchor: 2522 }] },
    } });
    expect(verified.parts[1]).toEqual(unrelated);
  });
});
