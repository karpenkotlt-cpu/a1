/**
 * Экстрактор технологических признаков из SCAD-кода.
 *
 * Два уровня доверия («правки.md», Блок 2: оба применяются автоматически,
 * с dedupe по размерам и возможностью удалить - удалённое не возвращается):
 *
 * 1. Явные теги — `// @feature HOLE_ARRAY count=6 d=11 depth=20 through=true drill=CARBIDE`
 *
 * 2. Best-effort эвристика — вычитаемые cylinder(...) внутри difference()
 *    с for(i=[0:n-1]) — кандидаты на сверловку; осевой цилиндр —
 *    маркер расточки (T2). Аргументы-переменные резолвятся по
 *    объявлениям `x = число;` — распознанная фича помнит источник
 *    (строка/переменная) для подсветки «операция → код» (Блок 3.3).
 */

export type OperationFamily = "TURNING" | "PRISMATIC" | "UNKNOWN";

import type { SuggestedRoute } from "@/lib/constructor-types";

export interface HoleCandidate {
  count: number;
  diameter: number;
  depth: number;
  isThrough: boolean;
  drillType: "CARBIDE" | "HSS";
  /** Номер строки кода-источника (для подсветки «операция → код»). */
  line?: number | null;
  /** Имя переменной главного размера (для подсветки ползунка Customizer). */
  sourceVar?: string | null;
  /** Квалитет из @feature-тега (tol=IT7 — расточка H7); умолчание IT11. */
  tolerance?: string | null;
  /** Строка отключена в коде (`// off:`) — фича выключена в дереве. */
  disabled?: boolean;
}

/** Распознанный паз/карман: cube в difference («правки» Ф2). */
export interface PocketCandidate {
  count: number;
  length: number;
  width: number;
  depth: number;
  line?: number | null;
  sourceVar?: string | null;
  /** Строка отключена в коде (`// off:`) — фича выключена в дереве. */
  disabled?: boolean;
}

/** Распознанная фаска/конус: cylinder(d1≠d2) в difference —
 * информационная сводка (в расчёт не тарифицируется отдельно). */
export interface ChamferCandidate {
  d1: number;
  d2: number;
  h: number;
  line?: number | null;
}

export interface ScadExtraction {
  /** Из @feature-тегов: применяются без подтверждения. */
  tagged: HoleCandidate[];
  /** Эвристические кандидаты: применяются автоматически с dedupe
   * («правки.md», Блок 2.1); удалённые пользователем не возвращаются. */
  heuristic: HoleCandidate[];
  /** Пазы/карманы (cube в difference, ± линейный цикл). */
  pockets: PocketCandidate[];
  /** Фаски/конусы (d1≠d2) — сводка для инженера. */
  chamfers: ChamferCandidate[];
  /** Осевой вычитаемый цилиндр → шаблон T2 (INNER_OPERATION). */
  hasCentralBore: boolean;
  family: OperationFamily;
}

const TAG_PATTERN = /@feature\s+HOLE_ARRAY\b([^\n]*)/g;
const FOR_COUNT_MINUS_ONE = /\[\s*0\s*:\s*(\d+)\s*-\s*1\s*\]/;
const FOR_COUNT_INCLUSIVE = /\[\s*0\s*:\s*(\d+)\s*\]/;

function parseArgs(raw: string): Record<string, string> {
  const args: Record<string, string> = {};
  for (const match of raw.matchAll(/([A-Za-z_]\w*)\s*=\s*([^\s,)]+)/g)) {
    args[match[1]] = match[2];
  }
  return args;
}

function numberArg(
  args: Record<string, string>,
  key: string,
  fallback: number,
): number {
  const value = Number.parseFloat(args[key] ?? "");
  return Number.isFinite(value) && value > 0 ? value : fallback;
}

/** Числовые переменные верхнего уровня (`x = 11;`) — резолв аргументов
 * вида `cylinder(d=hole_d, ...)` для эвристики и привязки к ползункам. */
function collectNumericVars(code: string): Map<string, number> {
  const vars = new Map<string, number>();
  for (const match of code.matchAll(
    /(?:^|\n)\s*([A-Za-z_]\w*)\s*=\s*(-?[\d.]+)\s*;/g,
  )) {
    const value = Number.parseFloat(match[2] ?? "");
    if (Number.isFinite(value)) vars.set(match[1]!, value);
  }
  return vars;
}

/** Аргумент примитива: литерал или имя переменной из собранного словаря.
 * Возвращает [значение, имя переменной|null]. */
function resolveArg(
  args: Record<string, string>,
  key: string,
  vars: Map<string, number>,
): [number, string | null] | null {
  const raw = args[key];
  if (raw === undefined) return null;
  const direct = Number.parseFloat(raw);
  if (Number.isFinite(direct) && direct > 0) return [direct, null];
  const viaVar = vars.get(raw);
  if (viaVar !== undefined && viaVar > 0) return [viaVar, raw];
  return null;
}

function lineOfOffset(code: string, offset: number): number {
  let line = 1;
  for (let i = 0; i < offset && i < code.length; i += 1) {
    if (code.charCodeAt(i) === 10) line += 1;
  }
  return line;
}

function sameHole(a: HoleCandidate, b: HoleCandidate): boolean {
  return (
    a.count === b.count &&
    Math.abs(a.diameter - b.diameter) < 0.01 &&
    Math.abs(a.depth - b.depth) < 0.01
  );
}

function samePocket(a: PocketCandidate, b: PocketCandidate): boolean {
  return (
    a.count === b.count &&
    Math.abs(a.length - b.length) < 0.1 &&
    Math.abs(a.width - b.width) < 0.1 &&
    Math.abs(a.depth - b.depth) < 0.1
  );
}

/** Верхнеуровневые стейтменты тела блока: разделение по «;» на глубине 0
 * (строки и комментарии учитываются). Первый ребёнок difference —
 * ПОЛОЖИТЕЛЬНОЕ тело, остальные — вычитаемые. */
interface Statement {
  text: string;
  offset: number;
}

function topLevelStatements(body: string): Statement[] {
  const statements: Statement[] = [];
  let depth = 0;
  let start = 0;
  let inStr: string | null = null;
  let lineComment = false;
  let blockComment = false;
  for (let i = 0; i < body.length; i++) {
    const c = body[i] ?? "";
    const next = body[i + 1] ?? "";
    if (lineComment) {
      if (c === "\n") lineComment = false;
      continue;
    }
    if (blockComment) {
      if (c === "*" && next === "/") {
        blockComment = false;
        i++;
      }
      continue;
    }
    if (inStr) {
      if (c === "\\") i++;
      else if (c === inStr) inStr = null;
      continue;
    }
    if (c === "/" && next === "/") {
      lineComment = true;
      i++;
      continue;
    }
    if (c === "/" && next === "*") {
      blockComment = true;
      i++;
      continue;
    }
    if (c === '"' || c === "'") {
      inStr = c;
      continue;
    }
    if (c === "{") depth++;
    else if (c === "}") {
      depth--;
      if (depth < 0) break;
    } else if (c === ";" && depth === 0) {
      statements.push({ text: body.slice(start, i), offset: start });
      start = i + 1;
    }
  }
  return statements.filter((s) => s.text.trim().length > 0);
}

/** Все корневые difference()-блоки: границы тела (внутри фигурных скобок). */
function rootDifferenceBodies(
  code: string,
): { bodyStart: number; bodyEnd: number }[] {
  const blocks: { bodyStart: number; bodyEnd: number }[] = [];
  const re = /difference\s*\(\s*\)\s*\{/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(code))) {
    // корневой блок: скобочный баланс до его начала должен быть нулевым
    let depthBefore = 0;
    for (let i = 0; i < match.index; i++) {
      const c = code[i] ?? "";
      if (c === "{") depthBefore++;
      else if (c === "}") depthBefore--;
    }
    if (depthBefore !== 0) continue;
    const openBrace = code.indexOf("{", match.index);
    let depth = 0;
    for (let i = openBrace; i < code.length; i++) {
      const c = code[i] ?? "";
      if (c === "{") depth++;
      else if (c === "}") {
        depth--;
        if (depth === 0) {
          blocks.push({ bodyStart: openBrace + 1, bodyEnd: i });
          break;
        }
      }
    }
  }
  return blocks;
}

/** Примитив внутри вычитаемого стейтмента: [translate|rotate]* cylinder|cube(args). */
const STATEMENT_PRIMITIVE =
  /((?:(?:translate|rotate)\s*\([^;{}()]*\)\s*)*)(cylinder|cube)\s*\(([^()]*)\)/g;

/** Число повторов из обёртки for стейтмента ([0:n-1] → n, [0:n] → n+1). */
function loopCount(statement: string): number {
  const loop = /for\s*\(\s*\w+\s*=\s*(\[[^\]]*\])\s*\)/.exec(statement);
  if (!loop) return 1;
  const range = loop[1] ?? "";
  const minusOne = FOR_COUNT_MINUS_ONE.exec(range);
  if (minusOne) return Number.parseInt(minusOne[1], 10);
  const inclusive = FOR_COUNT_INCLUSIVE.exec(range);
  if (inclusive) return Number.parseInt(inclusive[1], 10) + 1;
  return 1;
}

function parseTagLine(rest: string): HoleCandidate | null {
  const args = parseArgs(rest);
  const diameter = numberArg(args, "d", Number.NaN);
  if (!Number.isFinite(diameter)) return null;
  const depth = numberArg(args, "depth", Number.NaN);
  if (!Number.isFinite(depth)) return null;
  return {
    count: Math.max(1, Math.round(numberArg(args, "count", 1))),
    diameter,
    depth,
    isThrough: args.through === "true",
    drillType: args.drill === "HSS" ? "HSS" : "CARBIDE",
    line: null,
    sourceVar: null,
    tolerance: typeof args.tol === "string" && args.tol ? args.tol : null,
  };
}

/** Осевой вычитаемый цилиндр: без смещения XY у корня difference(). */
export function detectCentralBore(code: string): boolean {
  const root = /difference\s*\(\s*\)\s*\{/.exec(code);
  if (!root) return false;
  const tail = code.slice(root.index, root.index + 600);
  return /(?:^|\n)\s*(?:translate\(\[\s*0\s*,\s*0\s*[^\]]*\]\s*)?cylinder\s*\(/.test(
    tail,
  );
}

/**
 * Размеры центральной расточки из кода (только литералы:
 * `cylinder(h=80, d=60)` у корня difference). Выражения вида
 * `h = il1 + 2` не парсятся — нужен детект по наличию (см.
 * detectCentralBore) и размеры из формы шаблона.
 */
export function extractCentralBore(
  code: string,
): { diameter: number; length: number } | null {
  const root = /difference\s*\(\s*\)\s*\{/.exec(code);
  if (!root) return null;
  const tail = code.slice(root.index, root.index + 600);
  const match =
    /(?:^|\n)\s*(?:translate\(\[\s*0\s*,\s*0\s*(?:,[^\]]*)?\]\s*)?cylinder\s*\(([^)]*)\)/.exec(
      tail,
    );
  if (!match) return null;
  const args = parseArgs(match[1] ?? "");
  const diameter = args.d
    ? Number.parseFloat(args.d)
    : args.r
      ? Number.parseFloat(args.r) * 2
      : Number.NaN;
  const length = args.h ? Number.parseFloat(args.h) : Number.NaN;
  if (
    !Number.isFinite(diameter) ||
    diameter <= 0 ||
    !Number.isFinite(length) ||
    length <= 0
  ) {
    return null;
  }
  return { diameter, length };
}

/** Группа операций: тела вращения → токарная, кубы/выдавливание → фрезерная. */
export function detectOperationFamily(code: string): OperationFamily {
  const turning = /\b(rotate_extrude|cylinder)\s*\(/.test(code);
  const prismatic = /\b(cube|linear_extrude|square|polygon)\s*\(/.test(code);
  if (turning && !prismatic) return "TURNING";
  if (prismatic && !turning) return "PRISMATIC";
  if (turning && prismatic) return "PRISMATIC";
  return "UNKNOWN";
}

/** SCAD Parameter Linker («После внесения доработок», раздел 5): связывает
 * этапы STL-маршрута с переменными кода/Customizer. Переменная совпадает с
 * переходом, когда её значение равно Ø перехода (или его половине — радиус)
 * в допуске тесселяции; этап получает имена переменных и строку объявления
 * для двусторонней подсветки «операция ↔ ползунок/строка кода». */
export function linkScadParamsToRoute(
  route: SuggestedRoute,
  code: string,
): SuggestedRoute {
  if (!code || route.features.length === 0) return route;
  const vars: { name: string; value: number; line: number }[] = [];
  for (const match of code.matchAll(
    /(?:^|\n)[ \t]*([A-Za-z_]\w*)[ \t]*=[ \t]*([\d.]+)[ \t]*;/g,
  )) {
    const value = Number.parseFloat(match[2] ?? "");
    const name = match[1] ?? "";
    if (!Number.isFinite(value) || value < 2) continue;
    // Сепаратор `(?:^|\n)` входит в матч: считаем его же, иначе строка
    // объявления окажется на единицу меньше
    const line =
      (code.slice(0, (match.index ?? 0) + 1).match(/\n/g) ?? []).length + 1;
    vars.push({ name, value, line });
  }
  if (vars.length === 0) return route;

  const D_TOL = 0.75; // Ø: точные сечения дают номинал ± фаска тесселяции
  const R_TOL = 0.4; // радиус = Ø/2 — только для переменных-радиусов
  const isRadiusVar = (name: string) => name === "r" || name.startsWith("r_");
  const features = route.features.map((feature) => {
    if (feature.feature_id) return feature;
    const names: string[] = [];
    let line: number | null = null;
    const matchVar = (target: number, primary: boolean) => {
      if (target < 2) return;
      for (const v of vars) {
        // Полу-Ø матчинг только для радиусных имён: ширины/высоты (5 мм)
        // ложно ссылались на Ø10-переоды (kw2_width → фрезерная, КП «Червяк»)
        const hit =
          Math.abs(v.value - target) <= D_TOL ||
          (isRadiusVar(v.name) && Math.abs(v.value - target / 2) <= R_TOL);
        if (!hit || names.includes(v.name)) continue;
        names.push(v.name);
        if (primary && line == null) line = v.line;
      }
    };
    matchVar(feature.diameter_mm, true);
    matchVar(feature.inner_diameter_mm ?? 0, false);
    if (names.length === 0) return feature;
    return {
      ...feature,
      scad_param_names: names.slice(0, 4),
      scad_line_range:
        line != null ? ([line, line] as [number, number]) : null,
    };
  });
  return { ...route, features };
}

export function extractScadFeatures(code: string): ScadExtraction {
  const tagged: HoleCandidate[] = [];
  for (const match of code.matchAll(TAG_PATTERN)) {
    // тег в off-блоке (строка с префиксом `// off:`) не активирует фичу
    const lineStart = code.lastIndexOf("\n", match.index) + 1;
    if (/^\s*\/\/\s*off:/.test(code.slice(lineStart, match.index + 1))) {
      continue;
    }
    const hole = parseTagLine(match[1] ?? "");
    if (!hole) continue;
    let stmtLine = lineOfOffset(code, match.index);
    // Пик-формат («правки-3»): тег стоит непосредственно над statement —
    // фича ссылается на строку ПРИМИТИВА (CRUD-блок и подсветка точнее;
    // «голый» тег остаётся на своей строке)
    const tail = code.slice(match.index).split("\n");
    for (let i = 1; i < Math.min(tail.length, 4); i++) {
      const probe = tail[i] ?? "";
      if (/(cylinder|cube)\s*\(/.test(probe)) {
        stmtLine += i;
        break;
      }
      if (!/^\s*\/\//.test(probe)) break;
    }
    hole.line = stmtLine;
    tagged.push(hole);
  }

  // Эвристика («правки» Ф2): по всем корневым difference()-блокам —
  // верхнеуровневые стейтменты; первый = положительное тело (пропуск),
  // остальные — вычитаемые: cylinder → отверстие (± цикл) или фаска
  // (d1≠d2), осевые (translate≈0,0) = расточка → T2, не фича;
  // cube → паз/карман
  const heuristic: HoleCandidate[] = [];
  const pockets: PocketCandidate[] = [];
  const chamfers: ChamferCandidate[] = [];
  const vars = collectNumericVars(code);
  for (const block of rootDifferenceBodies(code)) {
    const statements = topLevelStatements(
      code.slice(block.bodyStart, block.bodyEnd),
    );
    for (const statement of statements.slice(1)) {
      const count = loopCount(statement.text);
      STATEMENT_PRIMITIVE.lastIndex = 0;
      let match: RegExpExecArray | null;
      while ((match = STATEMENT_PRIMITIVE.exec(statement.text))) {
        const prefix = match[1] ?? "";
        const kind = match[2] ?? "";
        const args = parseArgs(match[3] ?? "");
        const line = lineOfOffset(
          code,
          block.bodyStart + statement.offset + (match.index ?? 0),
        );
        // позиция примитива — из последнего translate префикса
        const translates = [
          ...prefix.matchAll(/translate\s*\(\s*\[([^\]]*)\]/g),
        ];
        const coords = (translates.at(-1)?.[1] ?? "")
          .split(",")
          .map((part) => Number.parseFloat(part.trim()));
        const tx = Number.isFinite(coords[0]) ? coords[0]! : 0;
        const ty = Number.isFinite(coords[1]) ? coords[1]! : 0;

        if (kind === "cylinder") {
          const d1 = resolveArg(args, "d1", vars);
          const d2 = resolveArg(args, "d2", vars);
          const hArg = resolveArg(args, "h", vars);
          if (d1 && d2 && Math.abs(d1[0] - d2[0]) > 0.01 && hArg) {
            chamfers.push({ d1: d1[0], d2: d2[0], h: hArg[0], line });
            continue;
          }
          let dArg = resolveArg(args, "d", vars);
          if (!dArg && args.r !== undefined) {
            const rArg = resolveArg(args, "r", vars);
            if (rArg) dArg = [rArg[0] * 2, rArg[1]];
          }
          if (!dArg || !hArg) continue;
          // осевой вырез = центральная расточка (T2), не фича-отверстие
          if (Math.abs(tx) < 0.01 && Math.abs(ty) < 0.01) continue;
          const candidate: HoleCandidate = {
            count: Math.max(1, count),
            diameter: dArg[0],
            depth: hArg[0],
            isThrough: false,
            drillType: "CARBIDE",
            line,
            sourceVar: dArg[1],
          };
          const covered =
            tagged.some((tag) => sameHole(tag, candidate)) ||
            heuristic.some((existing) => sameHole(existing, candidate));
          if (!covered) heuristic.push(candidate);
          continue;
        }

        // cube([L, W, H]) — паз/карман
        const lArg = resolveArg(args, "l", vars);
        const wArg = resolveArg(args, "w", vars);
        const hArg = resolveArg(args, "h", vars);
        if (!lArg || !wArg || !hArg) {
          // позиционные аргументы без имён: split по запятой
          const positional = (match[3] ?? "")
            .replace(/^\s*\[/, "")
            .replace(/\]\s*$/, "")
            .split(",")
            .map((part) => Number.parseFloat(part.trim()));
          if (positional.length !== 3 || positional.some((v) => !Number.isFinite(v))) {
            continue;
          }
          const [l, w, h] = positional as [number, number, number];
          const pocket: PocketCandidate = {
            count: Math.max(1, count),
            length: Math.max(l, w),
            width: Math.min(l, w),
            depth: h,
            line,
            sourceVar: null,
          };
          if (!pockets.some((existing) => samePocket(existing, pocket))) {
            pockets.push(pocket);
          }
          continue;
        }
        const pocket: PocketCandidate = {
          count: Math.max(1, count),
          length: Math.max(lArg[0], wArg[0]),
          width: Math.min(lArg[0], wArg[0]),
          depth: hArg[0],
          line,
          sourceVar: lArg[1],
        };
        if (!pockets.some((existing) => samePocket(existing, pocket))) {
          pockets.push(pocket);
        }
      }
    }
  }

  // «правки-3»: отключённые строки `// off: <statement>` — пикнутые
  // вырезы, выключенные чекбоксом дерева; фича остаётся в дереве
  // (disabled) и возвращается при обратном включении
  const OFF_LINE = /(?:^|\n)[ \t]*\/\/[ \t]*off:[ \t]*([^\n]*)/g;
  for (const offMatch of code.matchAll(OFF_LINE)) {
    const statement = offMatch[1] ?? "";
    const line = lineOfOffset(code, offMatch.index + (offMatch[0].indexOf(statement)));
    const count = loopCount(statement);
    STATEMENT_PRIMITIVE.lastIndex = 0;
    const match = STATEMENT_PRIMITIVE.exec(statement);
    if (!match) continue;
    const kind = match[2] ?? "";
    const args = parseArgs(match[3] ?? "");
    if (kind === "cylinder") {
      let dArg = resolveArg(args, "d", vars);
      if (!dArg && args.r !== undefined) {
        const rArg = resolveArg(args, "r", vars);
        if (rArg) dArg = [rArg[0] * 2, rArg[1]];
      }
      const hArg = resolveArg(args, "h", vars);
      if (!dArg || !hArg) continue;
      const candidate: HoleCandidate = {
        count: Math.max(1, count),
        diameter: dArg[0],
        depth: hArg[0],
        isThrough: false,
        drillType: "CARBIDE",
        line,
        sourceVar: dArg[1],
        disabled: true,
      };
      const covered =
        tagged.some((tag) => sameHole(tag, candidate)) ||
        heuristic.some((existing) => sameHole(existing, candidate));
      if (!covered) heuristic.push(candidate);
    } else {
      const positional = (match[3] ?? "")
        .replace(/^\s*\[/, "")
        .replace(/\]\s*$/, "")
        .split(",")
        .map((part) => Number.parseFloat(part.trim()));
      if (positional.length !== 3 || positional.some((v) => !Number.isFinite(v))) {
        continue;
      }
      const [l, w, h] = positional as [number, number, number];
      const pocket: PocketCandidate = {
        count: Math.max(1, count),
        length: Math.max(l, w),
        width: Math.min(l, w),
        depth: h,
        line,
        sourceVar: null,
        disabled: true,
      };
      if (!pockets.some((existing) => samePocket(existing, pocket))) {
        pockets.push(pocket);
      }
    }
  }

  return {
    tagged,
    heuristic,
    pockets,
    chamfers,
    hasCentralBore: detectCentralBore(code),
    family: detectOperationFamily(code),
  };
}
