"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { Canvas, useThree } from "@react-three/fiber";
import {
  Bounds,
  GizmoHelper,
  GizmoViewport,
  Grid,
  Line,
  OrbitControls,
} from "@react-three/drei";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

import {
  ApiError,
  apiFetch,
  isServerUnreachable,
  SERVER_UNREACHABLE_MESSAGE,
} from "@/lib/api";
import {
  analysisFrameCenter,
  analysisToStlMatrix,
  analysisZonePoint,
  cutFrameToAnalysis,
  cutMeshGeometry,
  findSetupResidualRegions,
  matchResidualSetupLinks,
  paintRouteFaces,
  resolveAnnotationAnchor,
  resolveRouteHighlight,
  resolveStoredAnnotationTriangle,
  resolveStepReviewHighlight,
  routeBoundaryPositions,
  type ResidualRegion,
  type RouteCutMesh,
  type RouteHighlight,
} from "@/lib/route-paint";
import {
  generateScadFromStore,
  normalizePickedCode,
  repairTruncatedHelpers,
} from "@/lib/scadGenerator";
import {
  type CalculationResult,
  type CsgFeature,
  type RecognizedRouteFeature,
  type ScadPreviewMeta,
  type SuggestedRoute,
} from "@/lib/constructor-types";
import type { AnnotationFormat, PilotAnnotationFile } from "@/lib/pilot-annotation";
import { useAuthStore } from "@/stores/auth";
import { selectActiveRouteFeature, useConstructorStore } from "@/stores/constructor";
import { AnnotationDraftEditor } from "@/components/constructor/AnnotationDraftEditor";
import { RouteHighlightInfo } from "@/components/constructor/RouteHighlightInfo";
import { RouteSectionView } from "@/components/constructor/RouteSectionView";

type CutFaceSelection = { kind: "region" } | { kind: "operation"; id: string };

/** Прецизионные фичи подсвечиваются красным (см. план M4): IT7/IT6/резьбы. */
function isPrecisionFeature(
  feature: Pick<CsgFeature, "tolerance" | "thread">,
): boolean {
  return Boolean(feature.thread) || feature.tolerance === "IT7" || feature.tolerance === "IT6";
}

/** Геометрия оверлея CSG-фичи в КООРДИНАТАХ МОДЕЛИ (SCAD, Z-вверх).

 * cylinder(h,d): SCAD — от z=0 вверх; cube([L,W,H]) — от угла 0.
 */
export function buildCsgOverlayGeometry(primitive: string): THREE.BufferGeometry | null {
  const cyl = primitive.match(
    /^cylinder\s*\(\s*h=([\d.]+)\s*,\s*(?:(?:d1|d)=([\d.]+)\s*,\s*(?:d2|d)=([\d.]+)|(?:d|d1|d2|r)=([\d.]+))\s*\)$/,
  );
  if (cyl) {
    const h = Number(cyl[1]);
    const d1 = cyl[2] !== undefined ? Number(cyl[2]) : null;
    const d2 = cyl[3] !== undefined ? Number(cyl[3]) : null;
    const single = cyl[4] !== undefined ? Number(cyl[4]) : null;
    let radiusBottom: number;
    let radiusTop: number;
    if (d1 !== null && d2 !== null) {
      radiusBottom = d1 / 2;
      radiusTop = d2 / 2;
    } else if (single !== null) {
      const d = primitive.includes("r=") ? single * 2 : single;
      radiusBottom = d / 2;
      radiusTop = d / 2;
    } else {
      return null;
    }
    const geometry = new THREE.CylinderGeometry(
      radiusTop,
      radiusBottom,
      h,
      24,
      1,
      false,
    );
    geometry.rotateX(Math.PI / 2); // ось Y -> Z (SCAD)
    geometry.translate(0, 0, h / 2); // от z=0 до z=h
    return geometry;
  }
  const cube = primitive.match(/^cube\s*\(\s*\[([\d.]+),\s*([\d.]+),\s*([\d.]+)\]\s*\)$/);
  if (cube) {
    const [l, w, h] = [Number(cube[1]), Number(cube[2]), Number(cube[3])];
    const geometry = new THREE.BoxGeometry(l, w, h);
    geometry.translate(l / 2, w / 2, h / 2); // SCAD: от угла [0,0,0]
    return geometry;
  }
  return null;
}

interface OverlayProps {
  feature: CsgFeature;
  /** Матрица SCAD-координат → мировые (rotX(-90) → spin → центрирование). */
  toWorld: THREE.Matrix4;
  /** P3: фича выделена (вьюпорт ↔ дерево ↔ цена). */
  selected?: boolean;
  /** Элемент под курсором (подсветка «чертёж ↔ дерево ↔ смета»). */
  hovered?: boolean;
  /** P3: клик по оверлею выбирает сохранённый элемент. */
  onSelect?: () => void;
}

function CsgOverlay({ feature, toWorld, selected, hovered, onSelect }: OverlayProps) {
  const geometry = useMemo(() => {
    const primitive = buildCsgOverlayGeometry(feature.primitive);
    if (!primitive) return null;
    // Полная цепочка как у базы: primitive (SCAD) → rotate/translate
    // (SCAD; rotate = Rz·Ry·Rx, как в OpenSCAD → three.js Euler 'ZYX')
    // → rotX(-90) → spin → постановка на сетку
    const [rx, ry, rz] = feature.rotate_xyz;
    primitive.applyMatrix4(
      new THREE.Matrix4().makeRotationFromEuler(
        new THREE.Euler(
          THREE.MathUtils.degToRad(rx),
          THREE.MathUtils.degToRad(ry),
          THREE.MathUtils.degToRad(rz),
          "ZYX",
        ),
      ),
    );
    primitive.translate(
      feature.translate_xyz[0],
      feature.translate_xyz[1],
      feature.translate_xyz[2],
    );
    primitive.applyMatrix4(toWorld);
    return primitive;
  }, [feature.primitive, feature.rotate_xyz, feature.translate_xyz, toWorld]);
  useEffect(
    () => () => {
      geometry?.dispose();
    },
    [geometry],
  );
  if (!geometry) return null;
  const color = selected
    ? "#f59e0b"
    : isPrecisionFeature(feature)
      ? "#dc2626"
      : "#2563eb";
  return (
    <mesh
      geometry={geometry}
      onPointerDown={
        onSelect
          ? (event) => {
              event.stopPropagation();
              onSelect();
            }
          : undefined
      }
      onPointerOver={(event) => {
        event.stopPropagation();
        useConstructorStore.getState().setHoveredFeature(feature.id);
      }}
      onPointerOut={() =>
        useConstructorStore.getState().setHoveredFeature(null)
      }
    >
      <meshStandardMaterial
        color={color}
        transparent
        opacity={selected ? 0.7 : hovered ? 0.55 : 0.45}
        emissive={color}
        emissiveIntensity={selected ? 0.7 : hovered ? 0.45 : 0.25}
        depthWrite={false}
      />
    </mesh>
  );
}

/** Габаритный контейнер заготовки («правки.md», Блок 1.2 + Ф3): круг ГОСТ
 * (Ø×L вдоль фактической оси детали) или плита-бокс вокруг bbox детали.
 * Позицию вычисляет ScadModel по сырой сетке (min/max в SCAD-осях) —
 * центрируется на детали, без смещения при ненулевых координатах кода. */
export type BlankContainerSpec =
  | { kind: "cylinder"; d: number; l: number; center?: [number, number, number] }
  | { kind: "box"; dimensions: [number, number, number] }
  | { kind: "box"; allowance: number };

/** Ось тела вращения по поперечной паре габаритов (зеркало бэкенд-хелпера
 * rotation_axis_by_extents): X≈Y — ось Z (стоячий вал/колесо), Y≈Z — ось X,
 * X≈Z — ось Y (лежачий вал). Неопределимый случай — Z (контракт планов). */
function rodAxisBySize(size: THREE.Vector3): "x" | "y" | "z" {
  const spread = Math.max(size.x, size.y, size.z);
  if (spread <= 0) return "z";
  const eps = spread * 0.05;
  if (Math.abs(size.x - size.y) <= eps) return "z";
  if (Math.abs(size.y - size.z) <= eps) return "x";
  if (Math.abs(size.x - size.z) <= eps) return "y";
  return "z";
}

/** Меш из STL серверной компиляции OpenSCAD или загруженного STL (MODEL).
 *
 * Система координат: OpenSCAD — Z вверх, three.js — Y вверх, поэтому
 * базовый разворот rotateX(-90°). Меш всегда ставится НА сетку
 * (min Y = 0) и центрируется по X/Z — при любом повороте.
 *
 * Модель + оверлеи живут в одной <group> с матрицей T·S·R:
 * raycast возвращает точку/нормаль сразу в координатах модели (SCAD).
 */
/** Оранжевый #f97316 (RGB 249/115/22) в линейных долях. */
const ROUTE_FACE_COLOR = [249 / 255, 115 / 255, 22 / 255] as const;
/** Базовый серый модели (#a1a1aa) — цвет «не подсвечено». */
const BASE_COLOR = [161 / 255, 161 / 255, 170 / 255] as const;

function parseStlModel(stlBase64: string) {
  const binary = atob(stlBase64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  const mesh = new STLLoader().parse(bytes.buffer);
  // Заготовка и зоны маршрута заданы в исходных осях STL.
  mesh.computeBoundingBox();
  const scadBox = mesh.boundingBox?.clone() ?? null;
  mesh.rotateX(-Math.PI / 2); // SCAD Z-up -> three.js Y-up
  mesh.computeVertexNormals();
  return { mesh, scadBox };
}

const hatchCutZone: THREE.Material["onBeforeCompile"] = (shader) => {
  // Шаг диагональной штриховки в экранных координатах сохраняется при зуме.
  shader.fragmentShader = shader.fragmentShader.replace(
    "#include <color_fragment>",
    `#include <color_fragment>
     float hatch = mod(gl_FragCoord.x + gl_FragCoord.y, 10.0);
     diffuseColor.a *= mix(1.0, 0.22, smoothstep(1.5, 2.5, hatch));`,
  );
};

function ScadModel({
  base,
  spin,
  overlays,
  blank,
  routeHighlight,
  routeFaceCount,
  drawFaceBoundary,
  zoneRotation,
  cut,
  cutRegion,
  onPickFace,
}: {
  base: ReturnType<typeof parseStlModel>;
  spin: [number, number, number];
  overlays: CsgFeature[];
  /** Полупрозрачная заготовка-контейнер вокруг детали (null — скрыт). */
  blank?: BlankContainerSpec | null;
  routeHighlight: RouteHighlight | null;
  routeFaceCount?: number | null;
  drawFaceBoundary: boolean;
  /** Обратный поворот зон маршрута: лежачая деталь анализировалась
   * повёрнутой осью на Z — зоны/центр приходят в повёрнутой системе. */
  zoneRotation: THREE.Matrix4 | null;
  cut: RouteCutMesh | null;
  cutRegion: ResidualRegion | null;
  onPickFace: (index: number) => boolean;
}) {
  // P3: клик по оверлею выбирает сохранённый элемент
  const selectedFeatureId = useConstructorStore((s) => s.selectedFeatureId);
  const setSelectedFeatureId = useConstructorStore(
    (s) => s.setSelectedFeatureId,
  );
  const hoveredFeatureId = useConstructorStore((s) => s.hoveredFeatureId);

  // Запечённая основа: клон + разворот + опора на сетку + матрицы SCAD↔мир.
  // Отделена от рёбер и окраски: зона hover НЕ пересобирает рёбра.
  const baked = useMemo(() => {
    const display = base.mesh.clone();
    const spinQuat = new THREE.Quaternion().setFromEuler(
      new THREE.Euler(spin[0], spin[1], spin[2], "XYZ"),
    );
    if (spin[0] || spin[1] || spin[2]) {
      display.applyQuaternion(spinQuat);
    }
    // Опора на сетку: min.y = 0, центр по X/Z
    display.computeBoundingBox();
    const box = display.boundingBox ?? new THREE.Box3();
    const center = box.getCenter(new THREE.Vector3());
    const offset = new THREE.Vector3(-center.x, -box.min.y, -center.z);
    display.translate(offset.x, offset.y, offset.z);
    // SCAD → мир: T·S·R (R = rotX(-90°) уже в base)
    const toWorld = new THREE.Matrix4()
      .copy(new THREE.Matrix4().makeTranslation(offset.x, offset.y, offset.z))
      .multiply(new THREE.Matrix4().makeRotationFromQuaternion(spinQuat))
      .multiply(new THREE.Matrix4().makeRotationX(-Math.PI / 2));
    return { display, toWorld };
  }, [base.mesh, spin]);

  // Рёбра не зависят от подсветки — стабильны при смене зоны hover
  const edges = useMemo(() => new THREE.EdgesGeometry(baked.display, 25), [
    baked,
  ]);

  // Сплошной цвет получают треугольники, явно связанные с переходом.
  const faceRanges = routeHighlight?.faceRanges.length ? routeHighlight.faceRanges : null;
  const boundary = useMemo(() => {
    if (!faceRanges || !drawFaceBoundary) return null;
    const points = routeBoundaryPositions(baked.display.getAttribute("position"), faceRanges);
    return new THREE.BufferGeometry().setAttribute("position", new THREE.BufferAttribute(points, 3));
  }, [baked.display, drawFaceBoundary, faceRanges]);
  useEffect(() => () => boundary?.dispose(), [boundary]);
  const geometry = useMemo(() => {
    const display = baked.display.clone();
    const colors = new Float32Array(display.attributes.position.count * 3);
    for (let c = 0; c < colors.length; c += 3) {
      colors[c] = BASE_COLOR[0];
      colors[c + 1] = BASE_COLOR[1];
      colors[c + 2] = BASE_COLOR[2];
    }
    if (faceRanges) paintRouteFaces(colors, faceRanges, routeFaceCount, ROUTE_FACE_COLOR);
    display.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    return display;
  }, [baked.display, faceRanges, routeFaceCount]);

  const toWorld = baked.toWorld;

  useEffect(
    () => () => {
      baked.display.dispose();
    },
    [baked],
  );

  useEffect(
    () => () => geometry.dispose(),
    [geometry],
  );

  useEffect(
    () => () => edges.dispose(),
    [edges],
  );

  // Заготовка-контейнер (Ф3): строится в осях SCAD и переводится в мир
  // той же матрицей toWorld, что и модель; центрируется по ФАКТИЧЕСКОМУ
  // bbox сетки в SCAD-осях — без смещения при ненулевом начале кода
  const { blankMesh, blankEdges } = useMemo(() => {
    if (!blank || !base.scadBox) return { blankMesh: null, blankEdges: null };
    const box = base.scadBox;
      const center = box.getCenter(new THREE.Vector3());
    let geometry: THREE.BufferGeometry;
    if (blank.kind === "cylinder") {
      // Круг ГОСТ: CylinderGeometry строит вдоль Y — доворачиваем до
      // фактической оси детали по bbox сырой сетки (лежачий вал: ось X/Y;
      // стоячий вал/колесо — Z). Z-контрактный центр маршрута применим
      // только при оси Z, иначе деталь окажется «в круге»-диске.
      geometry = new THREE.CylinderGeometry(
        blank.d / 2,
        blank.d / 2,
        blank.l,
        48,
        1,
        false,
      );
      const size = box.getSize(new THREE.Vector3());
      const axis = rodAxisBySize(size);
      if (axis === "z") {
        geometry.rotateX(Math.PI / 2); // ось Y -> Z (SCAD)
      } else if (axis === "x") {
        geometry.rotateZ(Math.PI / 2); // ось Y -> X (лежачий вал)
      } // axis "y": цилиндр уже вдоль Y
      // center — в исходных осях STL: Z-контракт маршрута (стоячая
      // деталь) либо развёрнутый фронтом центр канонизации (лежачая).
      const position: [number, number, number] = blank.center ?? [
        center.x,
        center.y,
        center.z,
      ];
      geometry.translate(...position);
    } else {
      // Плита: bbox детали + припуск по всем сторонам
      const dims = "dimensions" in blank
        ? blank.dimensions
        : box.getSize(new THREE.Vector3()).addScalar(2 * blank.allowance).toArray();
      geometry = new THREE.BoxGeometry(...dims);
      geometry.translate(center.x, center.y, center.z);
    }
    geometry.applyMatrix4(toWorld);
    return {
      blankMesh: geometry,
      blankEdges: new THREE.EdgesGeometry(geometry, 15),
    };
  }, [blank, toWorld, base.scadBox]);

  useEffect(
    () => () => {
      blankMesh?.dispose();
      blankEdges?.dispose();
    },
    [blankMesh, blankEdges],
  );

  // Пунктир отмечает рассчитанные границы в исходных координатах STL.
  // Для канонизированного маршрута (лежачая деталь) зона живёт в системе
  // анализа (ось Z, АБСОЛЮТНЫЙ z, центр сечений = R_fwd·центр_bbox):
  // точка строится целиком там и разворачивается R⁻¹ (analysisZonePoint).
  // zone_segments рисуются по сегментам — коннекторы не пересекают
  // непокрытые участки (инцидент КП «Червяк»: проход «резал» червяк).
  const approximateZones = useMemo(
    () => routeHighlight?.approximateZones ?? [],
    [routeHighlight],
  );
  const zoneOutline = useMemo(() => {
    if (approximateZones.length === 0 || !base.scadBox) return null;
    const center = base.scadBox.getCenter(new THREE.Vector3());
    const analysisCenter = analysisFrameCenter(center, zoneRotation);
    const segments = 48;
    const points: THREE.Vector3[] = [];
    const pointOnCircle = (radius: number, index: number, z: number) =>
      analysisZonePoint(
        analysisCenter,
        radius,
        (index / segments) * Math.PI * 2,
        z,
        zoneRotation,
      ).applyMatrix4(toWorld);
    for (const { radius, zMin, zMax } of approximateZones) {
      for (const z of zMin === zMax ? [zMin] : [zMin, zMax]) {
        for (let i = 0; i < segments; i += 1) {
          points.push(pointOnCircle(radius, i, z), pointOnCircle(radius, i + 1, z));
        }
      }
      if (zMin !== zMax) {
        for (let i = 0; i < segments; i += segments / 4) {
          points.push(pointOnCircle(radius, i, zMin), pointOnCircle(radius, i, zMax));
        }
      }
    }
    const span = Math.max(
      ...approximateZones.map((zone) => zone.zMax - zone.zMin),
      0,
    );
    const radius = Math.max(...approximateZones.map((zone) => zone.radius), 0);
    const dashSize = Math.max(radius * 0.16, span * 0.04, 0.1);
    return { points, dashSize, gapSize: dashSize * 0.65 };
  }, [approximateZones, base.scadBox, toWorld, zoneRotation]);

  const cutZones = routeHighlight?.cutZones;
  const cutMeshes = useMemo(() => {
    const meshes = cut ? [cutMeshGeometry(cut, cutRegion)] : (cutZones ?? []).map((zone) => {
      if ("profile_xy" in zone) {
        const shape = new THREE.Shape(zone.profile_xy.map(([x, y]) => new THREE.Vector2(x, y)));
        const geometry = new THREE.ExtrudeGeometry(shape, {
          depth: zone.z_max_mm - zone.z_min_mm, bevelEnabled: false,
        });
        geometry.translate(0, 0, zone.z_min_mm);
        return zone.frame ? geometry.applyMatrix4(cutFrameToAnalysis(zone.frame)) : geometry;
      }
      if ("angle_rad" in zone) {
        const height = zone.z_max_mm - zone.z_min_mm;
        const mesh = new THREE.BoxGeometry(zone.radius_mm, zone.width_mm, height);
        mesh.translate(zone.radius_mm / 2, 0, height / 2);
        mesh.rotateZ(zone.angle_rad);
        mesh.translate(zone.x_mm, zone.y_mm, zone.z_min_mm);
        return mesh;
      }
      const section = new THREE.Shape();
      section.absarc(0, 0, zone.r_outer_mm, 0, Math.PI * 2, false);
      if (zone.r_inner_mm > 0) {
        const inner = new THREE.Path();
        inner.absarc(0, 0, zone.r_inner_mm, 0, Math.PI * 2, true);
        section.holes.push(inner);
      }
      const mesh = new THREE.ExtrudeGeometry(section, {
        depth: zone.z_max_mm - zone.z_min_mm,
        bevelEnabled: false,
        curveSegments: 48,
      });
      mesh.translate(zone.x_mm, zone.y_mm, zone.z_min_mm);
      return mesh;
    });
    for (const mesh of meshes) {
      // Канонизация: зоны приходят в повёрнутой системе — разворот в
      // исходные оси STL перед общей матрицей сцены.
      if (zoneRotation) mesh.applyMatrix4(zoneRotation);
      mesh.applyMatrix4(toWorld);
    }
    return meshes;
  }, [cut, cutRegion, cutZones, toWorld, zoneRotation]);

  useEffect(() => () => cutMeshes.forEach((mesh) => mesh.dispose()), [cutMeshes]);

  return (
    <>
      {blankMesh && (
        <mesh geometry={blankMesh} renderOrder={-1}>
          <meshStandardMaterial
            color="#a1a1aa"
            transparent
            opacity={0.07}
            depthWrite={false}
            side={THREE.DoubleSide}
          />
        </mesh>
      )}
      {blankEdges && (
        <lineSegments geometry={blankEdges} renderOrder={-1}>
          <lineBasicMaterial color="#71717a" transparent opacity={0.4} />
        </lineSegments>
      )}
      {zoneOutline && (
        <Line
          points={zoneOutline.points}
          lineWidth={2}
          color="#b45309"
          segments
          dashed
          dashSize={zoneOutline.dashSize}
          gapSize={zoneOutline.gapSize}
          depthTest={false}
          depthWrite={false}
          renderOrder={3}
          transparent
          opacity={0.9}
        />
      )}
      {cutMeshes.map((mesh) => (
        <mesh key={mesh.uuid} geometry={mesh} renderOrder={2}>
          <meshBasicMaterial
            color="#0e7490"
            transparent
            opacity={0.82}
            depthWrite={false}
            onBeforeCompile={hatchCutZone}
          />
        </mesh>
      ))}
      <mesh geometry={geometry} onClick={(event) => {
        if (event.delta <= 3 && event.faceIndex != null && onPickFace(event.faceIndex)) {
          event.stopPropagation();
        }
      }}>
        <meshStandardMaterial
          color="#ffffff"
          vertexColors
          metalness={0.3}
          roughness={0.45}
        />
      </mesh>
      {boundary && (
        <>
          <lineSegments geometry={boundary} renderOrder={3}>
            <lineBasicMaterial color="#9a3412" depthWrite={false} />
          </lineSegments>
          <lineSegments geometry={boundary} renderOrder={4}
            onUpdate={(line) => line.computeLineDistances()}>
            <lineDashedMaterial color="#2563eb" dashSize={2} gapSize={1.4}
              depthFunc={THREE.GreaterDepth} depthWrite={false} />
          </lineSegments>
        </>
      )}
      <lineSegments geometry={edges}>
        <lineBasicMaterial color="#18181b" transparent opacity={0.55} />
      </lineSegments>
      {overlays.map((feature) => (
        <CsgOverlay
          key={feature.id}
          feature={feature}
          toWorld={toWorld}
          selected={feature.id === selectedFeatureId}
          hovered={feature.id === hoveredFeatureId}
          onSelect={() => setSelectedFeatureId(
            feature.id === selectedFeatureId ? null : feature.id,
          )}
        />
      ))}
    </>
  );
}

interface ScadPreviewResponse {
  stl_base64: string;
  mesh_sha256?: string;
  bbox_mm: number[];
  v_net_cm3: number;
  valid_for_calculation: boolean;
  compile_ms: number;
  suggested_route?: SuggestedRoute | null;
}

type ZoomSignal = { dir: 1 | -1; n: number };

interface OrbitControlsLike {
  target: THREE.Vector3;
  update: () => void;
}

/** Приёмник zoom/fit-сигналов тулбара: двигает камеру к цели. */
function CameraRig({
  zoomSignal,
  fitSignal,
}: {
  zoomSignal: ZoomSignal;
  fitSignal: number;
}) {
  // Мутация камеры — императивный three.js: берём её через get(),
  // а не из хука напрямую (react-hooks/immutability)
  const get = useThree((s) => s.get);

  useEffect(() => {
    if (!zoomSignal.n) return;
    const { camera, controls, invalidate } = get();
    const ctl = controls as unknown as OrbitControlsLike | null;
    if (!ctl) return;
    if ((camera as THREE.OrthographicCamera).isOrthographicCamera) {
      // Ортокамера: масштаб картинки = zoom, позиция не влияет
      const ortho = camera as THREE.OrthographicCamera;
      ortho.zoom = Math.max(
        0.05,
        ortho.zoom * (zoomSignal.dir > 0 ? 1.25 : 0.8),
      );
      ortho.updateProjectionMatrix();
    } else {
      const shift = new THREE.Vector3()
        .subVectors(camera.position, ctl.target)
        .multiplyScalar(zoomSignal.dir > 0 ? -0.2 : 0.25);
      camera.position.add(shift);
    }
    ctl.update();
    invalidate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [zoomSignal]);

  useEffect(() => {
    if (!fitSignal) return;
    const { camera, controls, scene, invalidate } = get();
    const ctl = controls as unknown as OrbitControlsLike | null;
    if (!ctl) return;
    const part = scene.getObjectByName("qcs-part");
    if (!part) return;
    const box = new THREE.Box3().setFromObject(part, true);
    if (box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3()).length() || 1;
    const dir = new THREE.Vector3()
      .subVectors(camera.position, ctl.target)
      .normalize();
    if (dir.lengthSq() < 1e-6) dir.set(0.5, 0.4, 1).normalize();
    camera.position.copy(center).addScaledVector(dir, size * 1.4);
    ctl.target.copy(center);
    ctl.update();
    invalidate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fitSignal]);

  return null;
}

/** Сцена вьюпорта: свет + Bounds-подгонка + сетка + управление.
 * 2.5D-режим — ортокамера без вращения («чертёжный» вид). */
function ViewportCanvas({
  ortho,
  zoomSignal,
  fitSignal,
  children,
}: {
  ortho: boolean;
  zoomSignal: ZoomSignal;
  fitSignal: number;
  children: React.ReactNode;
}) {
  return (
    <Canvas
      frameloop="demand"
      orthographic={ortho}
      camera={
        ortho
          ? { position: [0, 120, 500], near: -10000, far: 50000, zoom: 1 }
          : { position: [260, 200, 260], near: 1, far: 20000 }
      }
    >
      <ambientLight intensity={0.7} />
      <directionalLight position={[300, 500, 200]} intensity={1.4} />
      <directionalLight position={[-300, 200, -200]} intensity={0.4} />
      <Bounds fit clip observe margin={1.4}>
        <group name="qcs-part">{children}</group>
      </Bounds>
      <Grid
        infiniteGrid
        cellSize={10}
        sectionSize={50}
        fadeDistance={4000}
        cellColor="#d4d4d8"
        sectionColor="#a1a1aa"
      />
      <OrbitControls makeDefault enableRotate={!ortho} />
      {!ortho && (
        <GizmoHelper alignment="bottom-right" margin={[56, 56]}>
          <GizmoViewport
            axisColors={["#c2410c", "#15803d", "#1d4ed8"]}
            labelColor="white"
          />
        </GizmoHelper>
      )}
      <CameraRig zoomSignal={zoomSignal} fitSignal={fitSignal} />
    </Canvas>
  );
}

export default function Viewport25d({
  result,
  capability,
}: {
  result?: CalculationResult | null;
  capability: boolean | null;
}) {
  const features = useConstructorStore((s) => s.features);

  const mode = useConstructorStore((s) => s.mode);
  const scadCode = useConstructorStore((s) => s.scadCode);
  const scadStl = useConstructorStore((s) => s.scadStl);
  const scadError = useConstructorStore((s) => s.scadError);
  const scadRouteDeclarations = useConstructorStore((s) => s.scadRouteDeclarations);
  const setScadPreview = useConstructorStore((s) => s.setScadPreview);
  const setScadError = useConstructorStore((s) => s.setScadError);
  const blankStrategy = useConstructorStore((s) => s.blankStrategy);
  const allowanceMm = useConstructorStore((s) => s.allowanceMm);
  const modelStlId = useConstructorStore((s) => s.modelStlId);
  const modelStlBase64 = useConstructorStore((s) => s.modelStlBase64);
  const modelMeshHash = useConstructorStore((s) => s.modelMeta?.mesh_sha256);
  const scadMeshHash = useConstructorStore((s) => s.scadMeta?.mesh_sha256);
  const blankVisible = useConstructorStore((s) => s.blankVisible);
  const setBlankVisible = useConstructorStore((s) => s.setBlankVisible);
  const viewportMode = useConstructorStore((s) => s.viewportMode);
  const setViewportMode = useConstructorStore((s) => s.setViewportMode);
  const token = useAuthStore((s) => s.token);

  // Ориентация модели во вьюпорте (Euler XYZ, рад): шаги по 90°;
  // поворот косметический — bbox для расчёта остаётся из OpenSCAD-осей
  const [scadSpin, setScadSpin] = useState<[number, number, number]>([
    0,
    0,
    0,
  ]);
  const [zoomSignal, setZoomSignal] = useState<ZoomSignal>({ dir: 1, n: 0 });
  const [fitSignal, setFitSignal] = useState(0);
  const previewSeq = useRef(0);
  const [anchorSelection, setAnchorSelection] = useState<{
    modelKey: string;
    triangleIndex: number | null;
    pickedOnModel?: boolean;
  } | null>(null);
  const [annotationDraft, setAnnotationDraft] = useState<PilotAnnotationFile | null>(null);

  useEffect(() => {
    if (mode !== "SCAD_CUSTOMIZER") return;
    const state = useConstructorStore.getState();
    if (!state.scadCode.trim()) state.setScadCode(generateScadFromStore(state));
  }, [mode]);

  // Перед предпросмотром исправляем склеившиеся строки и обрывы старого SCAD.
  useEffect(() => {
    if (!token || mode === "MODEL" || !scadCode.trim()) return;
    const normalized = repairTruncatedHelpers(normalizePickedCode(scadCode));
    if (normalized !== scadCode) {
      useConstructorStore.getState().setScadCode(normalized);
      return;
    }
    const current = ++previewSeq.current;
    // P1: устаревшая компиляция отменяется на сети (сервер может уже
    // исполнять её — но ответ не будет записан и не займёт конвейер UI)
    const controller = new AbortController();
    const timer = setTimeout(() => {
      apiFetch<ScadPreviewResponse>("/scad/preview", token, {
        method: "POST",
        body: {
          scad_code: scadCode,
          ...(scadRouteDeclarations ? { route_declarations: scadRouteDeclarations } : {}),
        },
        signal: controller.signal,
      })
        .then((res) => {
          if (controller.signal.aborted || previewSeq.current !== current) return;
          const meta: ScadPreviewMeta = {
            mesh_sha256: res.mesh_sha256,
            bbox_mm: res.bbox_mm,
            v_net_cm3: res.v_net_cm3,
            valid_for_calculation: res.valid_for_calculation,
            compile_ms: res.compile_ms,
            suggested_route: res.suggested_route ?? null,
          };
          setScadPreview(scadCode, res.stl_base64, meta);
        })
        .catch((err: unknown) => {
          if (err instanceof DOMException && err.name === "AbortError") {
            return; // отменён более новым превью
          }
          if (previewSeq.current !== current) return;
          // 500/сеть ≠ ошибка компиляции: не вводим в заблуждение
          setScadError(
            isServerUnreachable(err)
              ? SERVER_UNREACHABLE_MESSAGE
              : err instanceof ApiError
                ? err.message
                : "Ошибка компиляции SCAD",
          );
        });
    }, 400);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [mode, scadCode, scadRouteDeclarations, token, setScadPreview, setScadError]);

  const isModel = mode === "MODEL";

  const modelOverlays = useMemo(
    () =>
      isModel
        ? features.filter(
            (f): f is CsgFeature => f.type === "CSG_FEATURE" && f.enabled,
          )
        : [],
    [isModel, features],
  );

  const activeRouteFeature = useConstructorStore(selectActiveRouteFeature);
  const routeCutRequest = useConstructorStore((s) => s.routeCutRequest);
  const residualSetupOperationId = useConstructorStore((s) => s.residualSetupOperationId);
  const stepReviewSelection = useConstructorStore((s) => s.stepReviewSelection);
  const stepRecognition = useConstructorStore((s) => s.modelMeta?.recognition);
  const routePinned = useConstructorStore((s) => s.selectedRouteFeature != null);
  const clearRouteHighlight = useConstructorStore((s) => s.clearRouteHighlight);
  const route = useConstructorStore((s) => s.suggestedRoute);
  const routeFaceCount = route?.mesh_face_count;
  const stlForRender = isModel ? modelStlBase64 : scadStl;
  // Одна исходная сетка для обоих видов и проверки привязки маршрута.
  const base = useMemo(() => stlForRender ? parseStlModel(stlForRender) : null, [stlForRender]);
  useEffect(() => () => base?.mesh.dispose(), [base]);
  const modelFaceCount = base ? base.mesh.attributes.position.count / 3 : null;
  const modelHash = isModel ? modelMeshHash : scadMeshHash;
  const annotationModelKey = isModel && modelStlId && modelMeshHash && modelFaceCount
    ? `${modelStlId}:${modelMeshHash}` : null;
  const activeAnchorSelection = anchorSelection?.modelKey === annotationModelKey ? anchorSelection : null;
  const pickingAnchor = activeAnchorSelection != null;
  const pickedTriangleIndex = activeAnchorSelection?.triangleIndex ?? null;
  const anchor = useMemo(
    () => pickedTriangleIndex != null && modelFaceCount && modelMeshHash
      ? resolveAnnotationAnchor(stepRecognition, pickedTriangleIndex, modelFaceCount, modelMeshHash)
      : null,
    [pickedTriangleIndex, stepRecognition, modelFaceCount, modelMeshHash],
  );
  const anchorHighlight = useMemo<RouteHighlight | null>(
    () => anchor ? { faceRanges: [anchor.faceRange], approximateZones: [], cutZones: [] } : null,
    [anchor],
  );
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (pickingAnchor) {
        setAnchorSelection(null);
        return;
      }
      const state = useConstructorStore.getState();
      if (selectActiveRouteFeature(state) || state.stepReviewSelection != null) state.clearRouteHighlight();
      else state.setSelectedFeatureId(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pickingAnchor]);

  const stepReviewHighlight = useMemo(
    () => isModel ? resolveStepReviewHighlight(stepRecognition, stepReviewSelection, modelFaceCount, modelHash) : null,
    [isModel, stepRecognition, stepReviewSelection, modelFaceCount, modelHash],
  );
  const routeHighlight = useMemo(
    () => resolveRouteHighlight(activeRouteFeature, modelFaceCount, routeFaceCount, modelHash, route?.mesh_sha256),
    [activeRouteFeature, modelFaceCount, routeFaceCount, modelHash, route?.mesh_sha256],
  );
  const [sectionStep, setSectionStep] = useState<RecognizedRouteFeature | null>(null);
  const [cutResult, setCutResult] = useState<{
    request: NonNullable<typeof routeCutRequest>;
    mesh: RouteCutMesh | null;
    setupOperationId?: string | null;
    regionIndex?: number | null;
    faceSelection?: CutFaceSelection | null;
    message?: string;
  } | null>(null);
  const cutRef = routeHighlight && routePinned ? route?.cut_ref : null;
  const visibleCut = routeCutRequest?.feature === activeRouteFeature && routeCutRequest?.ref === cutRef
    ? routeCutRequest : null;
  const currentCut = cutResult?.request === visibleCut ? cutResult : null;
  const calculationReport = result?.report;
  const setupReport = visibleCut && route?.route_source === "calculation"
    && calculationReport?.mesh_route?.cut_ref === visibleCut.ref
    ? calculationReport.setup_reference : null;
  const setupOperationId = setupReport?.status === "compared" ? residualSetupOperationId : null;
  const regions = currentCut?.mesh?.regions;
  const matchingRegionIndices = useMemo(
    () => setupOperationId ? findSetupResidualRegions(regions, setupReport, setupOperationId) : null,
    [regions, setupReport, setupOperationId],
  );
  const cutSelection = (currentCut?.setupOperationId ?? null) === setupOperationId ? currentCut : null;
  const regionIndex = cutSelection?.regionIndex ?? matchingRegionIndices?.[0] ?? null;
  const cutRegion = regions?.[regionIndex ?? -1] ?? null;
  const displayedCut = setupOperationId && !cutRegion ? null : currentCut?.mesh ?? null;
  const updateCutSelection = (nextRegion: number | null, nextFaces?: CutFaceSelection | null) => {
    if (currentCut?.mesh) {
      setCutResult({ ...currentCut, setupOperationId, regionIndex: nextRegion, faceSelection: nextFaces });
    }
  };
  const cutRegionHighlight = useMemo(
    () => isModel && cutRegion?.step_face_ids?.length
      ? resolveStepReviewHighlight(stepRecognition, cutRegion.step_face_ids, modelFaceCount, modelHash)
      : null,
    [isModel, cutRegion, stepRecognition, modelFaceCount, modelHash],
  );
  const setupMatches = useMemo(
    () => cutRegionHighlight ? matchResidualSetupLinks(cutRegion?.step_face_ids, setupReport) : null,
    [cutRegion, cutRegionHighlight, setupReport],
  );
  const faceSelection = cutSelection?.faceSelection;
  const selectedSetupOperation = faceSelection === undefined ? setupOperationId
    : faceSelection?.kind === "operation" ? faceSelection.id : null;
  const setupMatchHighlight = useMemo(() => {
    const match = setupMatches?.find(({ operationId }) => operationId === selectedSetupOperation);
    if (!match) return null;
    const faceIds = [...new Set(match.links.flatMap(({ sharedFaceIds }) => sharedFaceIds))];
    return resolveStepReviewHighlight(stepRecognition, faceIds, modelFaceCount, modelHash);
  }, [setupMatches, selectedSetupOperation, stepRecognition, modelFaceCount, modelHash]);
  const allRegionFacesShown = faceSelection?.kind === "region";
  const visibleStepHighlight = stepReviewHighlight ?? setupMatchHighlight
    ?? (allRegionFacesShown ? cutRegionHighlight : null);
  const displayedHighlight = visibleStepHighlight ?? (setupOperationId ? null : routeHighlight);
  const cutMessage = visibleCut && !currentCut ? "Подготавливаем объём съёма…" : currentCut?.message
    ?? (setupOperationId && currentCut?.mesh && matchingRegionIndices === null
      ? "Привязка областей к граням STEP недоступна." : undefined);
  useEffect(() => {
    if (!visibleCut || !token) return;
    const controller = new AbortController();
    apiFetch<RouteCutMesh>(`/scad/route-cut/${visibleCut.ref}/${visibleCut.feature.step_order}`, token, {
      signal: controller.signal,
    })
      .then((mesh) => {
        if (!controller.signal.aborted) setCutResult({ request: visibleCut, mesh });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setCutResult({
          request: visibleCut, mesh: null,
          message: error instanceof Error ? error.message : "Объём съёма недоступен.",
        });
      });
    return () => controller.abort();
  }, [visibleCut, token]);
  const requestCut = () => {
    if (!activeRouteFeature) return;
    const state = useConstructorStore.getState();
    if (currentCut?.mesh || setupOperationId) state.hideRouteCut();
    else state.showRouteCut(activeRouteFeature);
  };
  const pickModelFace = (face: number) => {
    if (pickingAnchor && annotationModelKey) {
      setAnchorSelection({ modelKey: annotationModelKey, triangleIndex: face, pickedOnModel: true });
      return true;
    }
    if (!route?.mesh_sha256 || route.mesh_sha256 !== modelHash || routeFaceCount !== modelFaceCount) return false;
    const steps = route.features.filter((step) =>
      step.face_ranges?.some(([start, end]) => face >= start && face < end),
    );
    if (!steps.length) return false;
    const state = useConstructorStore.getState();
    const index = state.selectedRouteFeature ? steps.indexOf(state.selectedRouteFeature) : -1;
    const step = steps[(index + 1) % steps.length];
    if (step !== state.selectedRouteFeature) state.toggleRouteFeatureSelection(step);
    state.setRightTab("breakdown");
    state.setCalculationView("plan");
    return true;
  };
  const annotationTriangle = (format: AnnotationFormat, savedAnchor: number) =>
    modelFaceCount && modelMeshHash
      ? resolveStoredAnnotationTriangle(stepRecognition, format, savedAnchor, modelFaceCount, modelMeshHash)
      : null;
  const showAnnotationAnchor = (format: AnnotationFormat, savedAnchor: number) => {
    if (!pickingAnchor || !annotationModelKey) return false;
    const triangleIndex = annotationTriangle(format, savedAnchor);
    if (triangleIndex == null) return false;
    setAnchorSelection({ modelKey: annotationModelKey, triangleIndex });
    return true;
  };
  // Канонизация: зоны/центр лежачей детали приходят в повёрнутой системе
  const zoneRotation = useMemo(
    () => analysisToStlMatrix(route?.axis_rotation),
    [route?.axis_rotation],
  );

  // Габаритный контейнер заготовки вокруг STL («правки.md» Блок 1.2 + Ф3):
  // круг ГОСТ (Ø×L) для вращения, иначе плита с припуском; позицию
  // считает ScadModel по сырой сетке; тумблер 👁 «Заготовка» в тулбаре
  const blankSpec = useMemo<BlankContainerSpec | null>(() => {
    if (blankStrategy === "REWORK_ONLY" || !blankVisible) {
      return null;
    }
    if (result?.round_stock) {
      const cut = result.round_stock.after_sawing;
      return { kind: "cylinder", d: cut.diameter_mm, l: cut.length_mm };
    }
    if (result?.stock_box_mm) {
      return { kind: "box", dimensions: result.stock_box_mm };
    }
    if (route?.stock_diameter_mm != null && route.stock_length_mm != null) {
      // Цилиндр из маршрута: у детального распознавания (ось Z) есть и
      // точная посадка (center_xy + z_start); фолбэк-план после фикса
      // лежачих валов даёт честные extents-размеры без Z-позиции — тогда
      // контейнер ориентируется/центрируется по bbox сетки в ScadModel.
      const cylinder: Extract<BlankContainerSpec, { kind: "cylinder" }> = {
        kind: "cylinder",
        d: route.stock_diameter_mm,
        l: route.stock_length_mm,
      };
      if (
        route.mesh_face_count &&
        route.stock_center_xy &&
        route.stock_z_start_mm != null
      ) {
        const center = new THREE.Vector3(
          route.stock_center_xy[0],
          route.stock_center_xy[1],
          route.stock_z_start_mm + route.stock_length_mm / 2,
        );
        // Канонизация: центр — в повёрнутой системе, разворачиваем в STL
        if (zoneRotation) center.applyMatrix4(zoneRotation);
        cylinder.center = [center.x, center.y, center.z];
      }
      return cylinder;
    }
    if (!result) return null;
    if (
      result.standard_stock_diameter_mm != null &&
      result.blank_length_mm != null
    ) {
      return {
        kind: "cylinder",
        d: result.standard_stock_diameter_mm,
        l: result.blank_length_mm,
      };
    }
    return { kind: "box", allowance: allowanceMm };
  }, [result, route, blankStrategy, blankVisible, allowanceMm, zoneRotation]);

  const part = base && (
    <ScadModel
      base={base}
      spin={scadSpin}
      overlays={isModel && !pickingAnchor ? modelOverlays : []}
      blank={blankSpec}
      routeHighlight={pickingAnchor ? anchorHighlight : displayedHighlight}
      routeFaceCount={pickingAnchor || visibleStepHighlight ? modelFaceCount : routeFaceCount}
      drawFaceBoundary={!pickingAnchor && !visibleStepHighlight}
      zoneRotation={zoneRotation}
      cut={pickingAnchor ? null : displayedCut}
      cutRegion={cutRegion}
      onPickFace={pickModelFace}
    />
  );

  // Габариты заготовки из расчёта (стандартный прокат ГОСТ, Этап 1 ТЭО)
  const roundStock = result?.round_stock;
  const blankInfo = roundStock
    ? `Ø${roundStock.after_sawing.diameter_mm} × ${roundStock.after_sawing.length_mm} мм после распила · расход ${roundStock.purchase.length_mm} мм`
    : result?.stock_box_mm
    ? `Плита ${result.stock_box_mm.map((value) => Number(value.toFixed(3))).join(" × ")} мм`
    : route?.mesh_face_count && blankSpec?.kind === "cylinder"
    ? "Круг маршрута Ø" + blankSpec.d + " × " + blankSpec.l + " мм"
    :
    result &&
    (result.standard_stock_diameter_mm != null ||
      result.blank_length_mm != null)
      ? [
          result.standard_stock_diameter_mm != null
            ? `Ø${Math.round(result.standard_stock_diameter_mm)}`
            : null,
          result.blank_length_mm != null
            ? `× ${Math.round(result.blank_length_mm)} мм`
            : null,
          result.blank_weight_kg != null
            ? `· масса ${result.blank_weight_kg} кг`
            : null,
        ]
          .filter(Boolean)
          .join(" ")
      : null;

  return (
    <div className="relative h-full w-full bg-slate-950/5">
      {/* Плавающий тулбар видов (ТЗ CAD-Workbench, Э3) */}
      <div className="absolute left-1/2 top-3 z-10 flex -translate-x-1/2 items-center gap-1.5 rounded-full border bg-background/90 px-2.5 py-1 shadow-sm backdrop-blur">
        {(
          [
            ["25d", "2.5D-чертёж"],
            ["3d", "3D"],
            ["split", "Оба"],
          ] as const
        ).map(([value, label]) => (
          <button
            key={value}
            type="button"
            aria-pressed={viewportMode === value}
            onClick={() => setViewportMode(value)}
            className={`rounded-full px-2.5 py-0.5 text-xs transition-colors ${
              viewportMode === value
                ? "bg-zinc-900 text-white"
                : "text-zinc-600 hover:bg-zinc-100"
            }`}
          >
            {label}
          </button>
        ))}
        <span className="mx-0.5 h-4 w-px bg-zinc-300" />
        <button
          type="button"
          title="Приблизить"
          onClick={() => setZoomSignal({ dir: 1, n: zoomSignal.n + 1 })}
          className="rounded-full px-2 py-0.5 text-xs text-zinc-600 hover:bg-zinc-100"
        >
          +
        </button>
        <button
          type="button"
          title="Отдалить"
          onClick={() => setZoomSignal({ dir: -1, n: zoomSignal.n + 1 })}
          className="rounded-full px-2 py-0.5 text-xs text-zinc-600 hover:bg-zinc-100"
        >
          −
        </button>
        <button
          type="button"
          title="Вписать в экран"
          onClick={() => setFitSignal(fitSignal + 1)}
          className="rounded-full px-2 py-0.5 text-xs text-zinc-600 hover:bg-zinc-100"
        >
          ⤢
        </button>
        <button
          type="button"
          aria-pressed={blankVisible}
          title={
            blankVisible
              ? "Скрыть контейнер заготовки"
              : "Показать контейнер заготовки"
          }
          onClick={() => setBlankVisible(!blankVisible)}
          className={`rounded-full px-2.5 py-0.5 text-xs transition-colors ${
            blankVisible
              ? "bg-zinc-900 text-white"
              : "text-zinc-600 hover:bg-zinc-100"
          }`}
        >
          Заготовка
        </button>
        {isModel && (
          <>
            <span className="mx-0.5 h-4 w-px bg-zinc-300" />
            {(["X", "Y", "Z"] as const).map((axis, idx) => (
              <button
                key={axis}
                type="button"
                title={`Повернуть на 90° вокруг ${axis} (косметика; оси расчёта — из модели)`}
                onClick={() =>
                  setScadSpin((s) => {
                    const next: [number, number, number] = [...s];
                    next[idx] += Math.PI / 2;
                    return next;
                  })
                }
                className="rounded-full px-2 py-0.5 text-xs text-zinc-600 hover:bg-zinc-100"
              >
                ↻{axis}
              </button>
            ))}
            <button
              type="button"
              onClick={() => setScadSpin([0, 0, 0])}
              className="rounded-full px-2 py-0.5 text-xs text-zinc-600 hover:bg-zinc-100"
            >
              Сброс
            </button>
          </>
        )}
      </div>

      {/* Габариты заготовки — всегда на виду */}
      {blankInfo && (
        <div
          className="absolute left-3 top-3 z-10 rounded-md border bg-background/85 px-2 py-1 text-[11px] text-zinc-600 shadow-sm backdrop-blur"
          title="Заготовка: стандартный прокат ГОСТ / плита по припускам"
        >
          Заготовка: {blankInfo}
        </div>
      )}

      {((capability === false && !base) || activeRouteFeature || annotationModelKey) && (
        <div className="pointer-events-none absolute inset-x-3 top-14 z-10 flex flex-col items-start gap-2">
          {capability === false && !base && (
            <div className="self-center rounded border border-amber-200 bg-amber-50 px-3 py-1 text-xs text-amber-700">
              Предпросмотр SCAD недоступен. Серверу требуется OpenSCAD.
            </div>
          )}
          {annotationModelKey && (
            <section aria-label="Опоры разметки модели"
              className="pointer-events-auto max-w-xs rounded-md border bg-background/95 px-2.5 py-1.5 text-xs shadow-sm">
              <button type="button" className="font-medium text-blue-800 underline"
                aria-pressed={pickingAnchor}
                title="Выбрать опору на модели · Esc закрывает режим"
                onClick={() => setAnchorSelection(pickingAnchor ? null : {
                  modelKey: annotationModelKey, triangleIndex: null,
                })}>
                Опоры разметки
              </button>
              {pickingAnchor && modelMeshHash && (
                <div className="mt-1 space-y-1">
                  <p role="status">
                    {anchor ? (
                      <>
                        {anchor.stepFaceId != null && (
                          <span className="block">Грань STEP <code>{anchor.stepFaceId}</code></span>
                        )}
                        <span className="block">Треугольник STL <code>{pickedTriangleIndex}</code></span>
                      </>
                    ) : pickedTriangleIndex == null ? "Выберите поверхность модели щелчком."
                      : "Привязка выбранного треугольника недоступна."}
                  </p>
                  {anchor && (
                    <details>
                      <summary className="cursor-pointer">Контрольные суммы файлов</summary>
                      {anchor.stepFaceId != null && (
                        <p className="mt-1">SHA-256 STEP
                          <code className="block select-all break-all">{stepRecognition?.source.revision_sha256}</code>
                        </p>
                      )}
                      <p className="mt-1">SHA-256 STL
                        <code className="block select-all break-all">{modelMeshHash}</code>
                      </p>
                    </details>
                  )}
                  <AnnotationDraftEditor
                    file={annotationDraft}
                    onChange={setAnnotationDraft}
                    onShowAnchor={showAnnotationAnchor}
                    anchorExists={(format, id) => annotationTriangle(format, id) != null}
                    canReplace={activeAnchorSelection?.pickedOnModel === true}
                    model={{
                      meshHash: modelMeshHash,
                      step: stepRecognition?.source.format === "step" ? {
                        revision: stepRecognition.source.revision_sha256,
                        occurrenceId: stepRecognition.source.assembly_position?.occurrence_id ?? null,
                      } : undefined,
                    }}
                    pick={anchor && pickedTriangleIndex != null ? {
                      stepFaceId: anchor.stepFaceId,
                      triangleIndex: pickedTriangleIndex,
                    } : null}
                  />
                </div>
              )}
            </section>
          )}
          {activeRouteFeature && !pickingAnchor && (
            <RouteHighlightInfo
              feature={activeRouteFeature}
              highlight={displayedHighlight}
              pinned={routePinned}
              onClear={clearRouteHighlight}
              onSection={routeHighlight && base && (!setupOperationId || displayedCut) ? () =>
                setSectionStep(sectionStep === activeRouteFeature ? null : activeRouteFeature) : undefined}
              onCut={cutRef && Number(activeRouteFeature.exact_volume_mm3) > 0 ? requestCut : undefined}
              cut={displayedCut}
              regionIndex={regionIndex}
              onCutRegion={updateCutSelection}
              residualFilter={setupOperationId && visibleCut ? {
                operationId: setupOperationId,
                regionIndices: matchingRegionIndices,
                onClear: () => {
                  const state = useConstructorStore.getState();
                  if (currentCut?.message) state.hideRouteCut();
                  state.showRouteCut(visibleCut.feature);
                },
              } : undefined}
              showStepFaces={allRegionFacesShown}
              onToggleStepFaces={cutRegionHighlight ? () =>
                updateCutSelection(regionIndex, allRegionFacesShown ? null : { kind: "region" }) : undefined}
              setupMatches={setupMatches}
              selectedSetupOperation={selectedSetupOperation}
              onToggleSetupOperation={setupMatches?.length ? (id) =>
                updateCutSelection(regionIndex, selectedSetupOperation === id ? null : { kind: "operation", id })
                : undefined}
              cutMessage={cutMessage}
            >
              {routePinned && routeHighlight && base && sectionStep === activeRouteFeature && (!setupOperationId || displayedCut) && (
                <RouteSectionView mesh={base.mesh} zoneRotation={zoneRotation}
                  ranges={setupOperationId ? displayedHighlight?.faceRanges ?? [] : routeHighlight.faceRanges}
                  feature={activeRouteFeature}
                   cut={displayedCut} cutRegion={cutRegion}
                   centerXY={activeRouteFeature.operation_code === "review" && base.scadBox
                     ? [(base.scadBox.min.x + base.scadBox.max.x) / 2, (base.scadBox.min.y + base.scadBox.max.y) / 2]
                     : route?.stock_center_xy}
                  datumZ={route?.stock_z_start_mm} />
              )}
            </RouteHighlightInfo>
          )}
        </div>
      )}

      {viewportMode === "split" ? (
        <div className="flex h-full w-full">
          <div className="h-full min-w-0 flex-1 border-r">
            <ViewportCanvas
              ortho
              zoomSignal={zoomSignal}
              fitSignal={fitSignal}
            >
              {part}
            </ViewportCanvas>
          </div>
          <div className="h-full min-w-0 flex-1">
            <ViewportCanvas
              ortho={false}
              zoomSignal={zoomSignal}
              fitSignal={fitSignal}
            >
              {part}
            </ViewportCanvas>
          </div>
        </div>
      ) : (
        <ViewportCanvas
          ortho={viewportMode === "25d"}
          zoomSignal={zoomSignal}
          fitSignal={fitSignal}
        >
          {part}
        </ViewportCanvas>
      )}

      {scadError && (
        <div className="absolute bottom-2 right-2 z-10 max-w-md rounded-md border border-red-200 bg-red-50/95 px-2 py-1 font-mono text-[11px] text-red-600 shadow-sm backdrop-blur">
          {scadError}
        </div>
      )}
    </div>
  );
}
