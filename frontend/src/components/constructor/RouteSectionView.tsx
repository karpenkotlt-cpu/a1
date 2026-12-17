import { useMemo, useState } from "react";
import * as THREE from "three";

import type { RecognizedRouteFeature } from "@/lib/constructor-types";
import { cutFrameToAnalysis, cutMeshGeometry, formatRouteDimensions, type ResidualRegion, type RouteCutMesh } from "@/lib/route-paint";

function sectionSegments(
  mesh: THREE.BufferGeometry,
  matrix: THREE.Matrix4,
  origin: THREE.Vector3,
  direction: THREE.Vector3,
  isSelected: (face: number) => boolean,
) {
  const normal = new THREE.Vector3(-direction.y, direction.x, 0);
  const positions = mesh.getAttribute("position");
  const vertices = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  const distances = [0, 0, 0];
  const points = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  const outline: string[] = [];
  const highlighted: string[] = [];
  const box = new THREE.Box2();
  const projected = new THREE.Vector2();
  const faceCount = (mesh.index?.count ?? positions.count) / 3;
  for (let face = 0; face < faceCount; face += 1) {
    for (let i = 0; i < 3; i += 1) {
      const offset = face * 3 + i;
      const index = mesh.index?.getX(offset) ?? offset;
      vertices[i].fromBufferAttribute(positions, index).applyMatrix4(matrix).sub(origin);
      distances[i] = vertices[i].dot(normal);
    }
    let count = 0;
    for (let i = 0; i < 3; i += 1) {
      const j = (i + 1) % 3;
      if ((distances[i] < 0) === (distances[j] < 0)) continue;
      points[count].lerpVectors(vertices[i], vertices[j], distances[i] / (distances[i] - distances[j]));
      count += 1;
    }
    if (count !== 2 || points[0].distanceToSquared(points[1]) < 1e-12) continue;
    const pair = points.slice(0, 2).map((point) => {
      projected.set(point.dot(direction), -point.z);
      box.expandByPoint(projected);
      return `${projected.x.toFixed(3)},${projected.y.toFixed(3)}`;
    });
    (isSelected(face) ? highlighted : outline).push(`M${pair[0]}L${pair[1]}`);
  }
  return { outline: outline.join(" "), highlighted: highlighted.join(" "), box };
}

export function RouteSectionView({
  mesh,
  zoneRotation,
  feature,
  ranges,
  cut,
  cutRegion,
  centerXY,
  datumZ,
}: {
  mesh: THREE.BufferGeometry;
  zoneRotation: THREE.Matrix4 | null;
  feature: RecognizedRouteFeature;
  ranges: readonly [number, number][];
  cut: RouteCutMesh | null;
  cutRegion: ResidualRegion | null;
  centerXY?: [number, number];
  datumZ?: number | null;
}) {
  const [zoneIndex, setZoneIndex] = useState(0);
  const zones = feature.cut_zones;
  const zone = zones?.[zoneIndex];
  const section = useMemo(() => {
    const frame = zone && "profile_xy" in zone ? zone.frame : null;
    const toSection = frame ? cutFrameToAnalysis(frame).invert() : new THREE.Matrix4();
    const angle = zone && "angle_rad" in zone
      ? zone.angle_rad + ("profile_xy" in zone ? Math.PI / 2 : 0)
      : 0;
    const direction = new THREE.Vector3(Math.cos(angle), Math.sin(angle), 0);
    const regionCenter = cutRegion ? cutRegion.bounds_mm[0].map((low, axis) =>
      (low + cutRegion.bounds_mm[1][axis]) / 2,
    ) : null;
    const origin = new THREE.Vector3(
      regionCenter?.[0] ?? zone?.x_mm ?? centerXY?.[0] ?? 0,
      (regionCenter?.[1] ?? zone?.y_mm ?? centerXY?.[1] ?? 0) + 1e-5,
      frame ? zone?.z_min_mm ?? 0 : datumZ ?? feature.z_start_mm,
    );
    const matrix = new THREE.Matrix4().makeRotationX(Math.PI / 2);
    if (zoneRotation) matrix.premultiply(zoneRotation.clone().invert());
    matrix.premultiply(toSection);
    const selected = new Uint8Array(mesh.getAttribute("position").count / 3);
    for (const [start, end] of ranges) selected.fill(1, start, end);
    const result = sectionSegments(mesh, matrix, origin, direction, (face) => selected[face] === 1);
    const volume = cut ? cutMeshGeometry(cut, cutRegion) : null;
    const cutSection = volume
      ? sectionSegments(volume, toSection, origin, direction, () => false)
      : null;
    volume?.dispose();
    if (cutSection) result.box.union(cutSection.box);
    const size = result.box.getSize(new THREE.Vector2());
    if (result.box.isEmpty() || size.lengthSq() === 0) return null;
    const pad = Math.max(size.x, size.y) * 0.06;
    return {
      ...result,
      cut: cutSection?.outline,
      viewBox: `${result.box.min.x - pad} ${result.box.min.y - pad} ${size.x + 2 * pad} ${size.y + 2 * pad}`,
      datum: origin.z,
      local: frame != null,
    };
  }, [mesh, zoneRotation, feature, ranges, cut, cutRegion, zone, centerXY, datumZ]);
  return (
    <figure className="w-full border-t pt-2">
      <figcaption className="font-medium">{section?.local ? "Местный поперечный разрез" : "Разрез по оси перехода"}</figcaption>
      {zones && zones.length > 1 && (
        <label className="mt-1 flex items-center gap-2 text-muted-foreground">
          Зона разреза
          <select className="pointer-events-auto rounded border bg-background px-1 text-foreground"
            value={zoneIndex} onChange={(event) => setZoneIndex(Number(event.target.value))}>
            {zones.map((_, index) => <option key={index} value={index}>{index + 1}</option>)}
          </select>
        </label>
      )}
      {section ? (
        <>
          <svg className="h-28 w-full" viewBox={section.viewBox} role="img" aria-label="Контуры модели и выбранной зоны в разрезе">
            <path d={section.outline} fill="none" stroke="currentColor" strokeOpacity=".6" vectorEffect="non-scaling-stroke" />
            <path d={section.highlighted} fill="none" stroke="#ea580c" strokeWidth="2" vectorEffect="non-scaling-stroke" />
            {section.cut && <path d={section.cut} fill="none" stroke="#0e7490" strokeDasharray="4 2" vectorEffect="non-scaling-stroke" />}
          </svg>
          {!section.local && <p className="text-muted-foreground">
            {datumZ != null ? "От начала заготовки" : "От границы перехода"} по оси · {(feature.z_start_mm - section.datum).toFixed(2)}…{(feature.z_end_mm - section.datum).toFixed(2)} мм
          </p>}
        </>
      ) : <p className="text-muted-foreground">В этой плоскости нет сечения модели.</p>}
      <p className="text-muted-foreground">{formatRouteDimensions(feature)}</p>
    </figure>
  );
}
