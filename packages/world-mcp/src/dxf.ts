/**
 * Reads a DXF drawing and flattens it into coloured lines on the floor, in metres.
 *
 * DXF is a list of pairs: a number that says what follows, and a value. Blocks (drawn once, used
 * often) are followed to any depth. Shapes that are not lines, such as hatches, are left out.
 */
import { createRequire } from 'node:module'

/** x' = a x + c y + e, y' = b x + d y + f */
type Matrix = [number, number, number, number, number, number]
type Point = [number, number]
type Rgb = [number, number, number]

const METRES: Record<string, number> = {
  mm: 0.001, cm: 0.01, dm: 0.1, m: 1, km: 1000, in: 0.0254, ft: 0.3048, yd: 0.9144,
}
/** What $INSUNITS says about a drawing. */
const INSUNITS: Record<number, string> = { 1: 'in', 2: 'ft', 4: 'mm', 5: 'cm', 6: 'm', 7: 'km', 10: 'yd', 14: 'dm' }
export const DRAWING_UNITS = ['file', ...Object.keys(METRES)]

const MAX_SEGMENTS = 3_000_000
/** Curves may be off by this much, in metres. */
const TOLERANCE = 0.005

export interface Drawing {
  /** Pairs of points as x, z, x, z, by colour. The middle of the drawing is at 0, 0. */
  lines: Map<string, { color: Rgb; points: Float32Array }>
  units: string
  /** Extent in metres. */
  size: Point
  /** How many of each kind of entity could not be drawn. */
  skipped: Record<string, number>
  /** Texts with characters the built-in font lacks. */
  unreadableTexts: number
}

class Entity {
  /** Vertices of an old polyline, or attributes of a block. */
  parts: Entity[] = []
  constructor(
    readonly type: string,
    readonly codes: number[] = [],
    readonly values: string[] = []
  ) {}

  text(code: number): string | undefined {
    const i = this.codes.indexOf(code)
    return i < 0 ? undefined : this.values[i]
  }
  num(code: number, fallback = 0): number {
    const value = Number.parseFloat(this.text(code) ?? '')
    return Number.isFinite(value) ? value : fallback
  }
  all(code: number): number[] {
    return this.values.filter((_, i) => this.codes[i] === code).map(Number.parseFloat)
  }
  point(code: number): Point {
    return [this.num(code), this.num(code + 10)]
  }
  /** Every point with this code, for shapes that repeat it. */
  points(code: number): Point[] {
    const xs = this.all(code)
    const ys = this.all(code + 10)
    return xs.map((x, i) => [x, ys[i] ?? 0])
  }
}

interface Layer {
  color: number
  trueColor?: number
  shown: boolean
}

interface Block {
  base: Point
  entities: Entity[]
}

function decode(data: Buffer): string {
  if (data.toString('latin1', 0, 22).startsWith('AutoCAD Binary DXF')) {
    throw new Error('This is a binary DXF. Save the drawing as an ASCII DXF')
  }
  // From AutoCAD 2007 on, DXF is UTF-8.
  const version = /\$ACADVER\s+1\s+AC(\d+)/.exec(data.toString('latin1', 0, 4096))
  return data.toString(version && Number(version[1]) < 1021 ? 'latin1' : 'utf-8')
}

function read(text: string) {
  const rows = text.split(/\r\n|\r|\n/)
  const layers = new Map<string, Layer>()
  const blocks = new Map<string, Block>()
  const entities: Entity[] = []
  let insunits = 0
  let section = ''
  let block: Block | null = null
  let owner: Entity | null = null

  const finish = (e: Entity) => {
    if (e.type === 'LAYER' && section === 'TABLES') {
      const color = e.num(62, 7)
      const trueColor = e.text(420) === undefined ? undefined : e.num(420)
      layers.set(e.text(2) ?? '', { color: Math.abs(color), trueColor, shown: color >= 0 && !(e.num(70) & 1) })
    } else if (section === 'BLOCKS' && e.type === 'BLOCK') {
      block = { base: e.point(10), entities: [] }
      blocks.set((e.text(2) ?? '').toUpperCase(), block)
    } else if (e.type === 'ENDBLK') {
      block = null
    } else if (section === 'ENTITIES' || (section === 'BLOCKS' && block)) {
      if (e.type === 'SEQEND') owner = null
      else if (owner && (e.type === 'VERTEX' || e.type === 'ATTRIB')) owner.parts.push(e)
      else {
        owner = e.type === 'POLYLINE' || (e.type === 'INSERT' && e.num(66)) ? e : null
        ;(block?.entities ?? entities).push(e)
      }
    }
  }

  let current: Entity | null = null
  let header = ''
  let known = false
  for (let i = 0; i + 1 < rows.length; i += 2) {
    const code = Number.parseInt(rows[i], 10)
    if (Number.isNaN(code)) throw new Error(known ? 'The DXF file is damaged' : 'This is not a DXF file')
    const value = rows[i + 1]
    if (code !== 0) {
      if (section === '' && code === 2 && current?.type === 'SECTION') {
        section = value.trim()
        known = true
        current = null
      } else if (section === 'HEADER') {
        if (code === 9) header = value.trim()
        else if (header === '$INSUNITS' && code === 70) insunits = Number.parseInt(value, 10)
      } else if (current) {
        current.codes.push(code)
        // Text keeps its spaces; everything else is a name or a number.
        current.values.push(code === 1 || code === 3 ? value : value.trim())
      }
      continue
    }
    if (current) finish(current)
    const type = value.trim()
    if (type === 'EOF') {
      current = null
      break
    }
    if (type === 'ENDSEC') {
      section = ''
      block = null
      owner = null
      current = null
    } else {
      current = new Entity(type)
    }
  }
  if (current) finish(current)
  if (!known) throw new Error('This is not a DXF file')
  return { layers, blocks, entities, insunits }
}

const times = (m: Matrix, n: Matrix): Matrix => [
  m[0] * n[0] + m[2] * n[1],
  m[1] * n[0] + m[3] * n[1],
  m[0] * n[2] + m[2] * n[3],
  m[1] * n[2] + m[3] * n[3],
  m[0] * n[4] + m[2] * n[5] + m[4],
  m[1] * n[4] + m[3] * n[5] + m[5],
]
const move = (x: number, y: number): Matrix => [1, 0, 0, 1, x, y]
const turn = (degrees: number): Matrix => {
  const a = (degrees * Math.PI) / 180
  return [Math.cos(a), Math.sin(a), -Math.sin(a), Math.cos(a), 0, 0]
}

/** Flat shapes are stored in a coordinate system of their own, which mirrored parts turn over. */
function ownAxes(e: Entity): Matrix {
  const [x, y, z] = [e.num(210), e.num(220), e.num(230, 1)]
  if (x === 0 && y === 0 && z > 0) return [1, 0, 0, 1, 0, 0]
  const size = Math.hypot(x, y, z) || 1
  const n = [x / size, y / size, z / size]
  const across = Math.abs(n[0]) < 1 / 64 && Math.abs(n[1]) < 1 / 64 ? [n[2], 0, -n[0]] : [-n[1], n[0], 0]
  const width = Math.hypot(...across)
  const a = across.map((v) => v / width)
  const b = [n[1] * a[2] - n[2] * a[1], n[2] * a[0] - n[0] * a[2]]
  return [a[0], a[1], b[0], b[1], 0, 0]
}

const STANDARD: Rgb[] = [
  [1, 1, 1], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 1, 1], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0.5, 0.5, 0.5], [0.75, 0.75, 0.75],
]

/** AutoCAD's numbered colours: 24 hues in 10 shades, then greys. */
function indexed(i: number): Rgb {
  if (i < 10) return STANDARD[Math.max(0, i)]
  if (i >= 250) {
    const grey = 0.2 + ((i - 250) / 5) * 0.8
    return [grey, grey, grey]
  }
  const hue = Math.floor((i - 10) / 10) / 4
  const value = [1, 0.65, 0.5, 0.3, 0.15][Math.floor((i % 10) / 2)]
  const saturation = i % 2 ? 0.5 : 1
  const channel = (n: number) => {
    const k = (n + hue) % 6
    return value - value * saturation * Math.max(0, Math.min(k, 4 - k, 1))
  }
  return [channel(5), channel(3), channel(1)]
}

/** Drawings are made for black or white paper; on the dark floor every line has to stay visible. */
function forDarkFloor(color: Rgb): Rgb {
  const strongest = Math.max(...color)
  if (strongest < 0.15) return [0.85, 0.88, 0.92]
  const lift = strongest < 0.7 ? 0.7 / strongest : 1
  return color.map((c) => Number((0.25 + 0.7 * Math.min(1, c * lift)).toFixed(3))) as Rgb
}

const fromNumber = (rgb: number): Rgb => [((rgb >> 16) & 255) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255]

interface Font {
  resolution: number
  glyphs: Record<string, { ha: number; o?: string }>
}
const font = createRequire(import.meta.url)('three/examples/fonts/helvetiker_regular.typeface.json') as Font
/** Drawings give the height of capitals, which in this font are 1013 units high. */
const FONT_SCALE = 1 / 1013

const letterWidth = (char: string) => (font.glyphs[char]?.ha ?? font.resolution * 0.9) * FONT_SCALE
const textWidth = (text: string) => [...text].reduce((w, c) => w + letterWidth(c), 0)

const symbols = (text: string) =>
  text
    .replace(/%%[cC]/g, 'Ø')
    .replace(/%%[dD]/g, '°')
    .replace(/%%[pP]/g, '±')
    .replace(/%%[uUoOkK]/g, '')
    .replace(/\\U\+([0-9a-fA-F]{4})/g, (_, hex) => String.fromCharCode(Number.parseInt(hex, 16)))

/** The words of an MTEXT, without its formatting codes. */
function plainLines(source: string): string[] {
  return symbols(source)
    .replace(/\\\\/g, '\u0001')
    .replace(/\\([{}])/g, (_, c) => (c === '{' ? '\u0002' : '\u0003'))
    .replace(/\\S([^;]*?)[#^/]([^;]*);/g, '$1/$2')
    .replace(/\\[ACFHQTWfp][^;]*;/g, '')
    .replace(/\\[LlOoKk]/g, '')
    .replace(/\\~/g, ' ')
    .replace(/[{}]/g, '')
    .split(/\\P|\\N|\^J/)
    .map((line) => line.replace(/\^I/g, '  ').replace(/\u0001/g, '\\').replace(/\u0002/g, '{').replace(/\u0003/g, '}'))
}

function wrap(line: string, width: number): string[] {
  if (!(width > 0) || textWidth(line) <= width) return [line]
  const lines: string[] = []
  for (const word of line.split(' ')) {
    const last = lines.at(-1)
    if (last !== undefined && textWidth(`${last} ${word}`) <= width) lines[lines.length - 1] = `${last} ${word}`
    else lines.push(word)
  }
  return lines
}

/** A point on a B-spline, by de Boor's method. Weights are carried as a third coordinate. */
function onSpline(t: number, degree: number, knots: number[], points: [number, number, number][]): Point {
  let k = degree
  while (k < points.length - 1 && t >= knots[k + 1]) k++
  const d = Array.from({ length: degree + 1 }, (_, j) => [...points[j + k - degree]])
  for (let r = 1; r <= degree; r++) {
    for (let j = degree; j >= r; j--) {
      const from = knots[j + k - degree]
      const span = knots[j + 1 + k - r] - from
      const u = span ? (t - from) / span : 0
      for (let n = 0; n < 3; n++) d[j][n] = (1 - u) * d[j - 1][n] + u * d[j][n]
    }
  }
  const [x, y, w] = d[degree]
  return [x / w, y / w]
}

interface Context {
  color: Rgb
  layer: string
  depth: number
}

class Flattener {
  readonly lines = new Map<string, { color: Rgb; points: number[] }>()
  readonly skipped: Record<string, number> = {}
  unreadableTexts = 0
  segments = 0

  constructor(
    private readonly file: ReturnType<typeof read>,
    private readonly withText: boolean
  ) {}

  private skip(type: string) {
    this.skipped[type] = (this.skipped[type] ?? 0) + 1
  }

  private path(points: Point[], m: Matrix, color: Rgb, closed = false) {
    const at = points.map(([x, y]): Point => [m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]])
    if (closed && at.length > 2) at.push(at[0])
    const key = color.join()
    if (!this.lines.has(key)) this.lines.set(key, { color, points: [] })
    const { points: out } = this.lines.get(key)!
    for (let i = 1; i < at.length; i++) {
      const [[ax, ay], [bx, by]] = [at[i - 1], at[i]]
      if (![ax, ay, bx, by].every(Number.isFinite)) continue
      if (++this.segments > MAX_SEGMENTS) throw new RangeError('too many lines')
      out.push(ax, ay, bx, by)
    }
  }

  private arc([cx, cy]: Point, r: number, from: number, sweep: number, m: Matrix): Point[] {
    const metres = r * Math.sqrt(Math.abs(m[0] * m[3] - m[1] * m[2])) || TOLERANCE
    const step = 2 * Math.acos(Math.max(0, 1 - TOLERANCE / metres))
    const n = Math.ceil(Math.abs(sweep) / Math.min(Math.PI / 12, Math.max(Math.PI / 180, step))) || 1
    return Array.from({ length: n + 1 }, (_, i) => {
      const a = from + (sweep * i) / n
      return [cx + r * Math.cos(a), cy + r * Math.sin(a)]
    })
  }

  /** A polyline whose sides may be arcs: the bulge is the tangent of a quarter of the arc's angle. */
  private withBulges(points: { at: Point; bulge: number }[], closed: boolean, m: Matrix): Point[] {
    const out: Point[] = points.length ? [points[0].at] : []
    const sides = closed ? points.length : points.length - 1
    for (let i = 0; i < sides; i++) {
      const { at: a, bulge } = points[i]
      const b = points[(i + 1) % points.length].at
      const chord = Math.hypot(b[0] - a[0], b[1] - a[1])
      if (bulge && chord) {
        const k = (1 / bulge - bulge) / 4
        const center: Point = [(a[0] + b[0]) / 2 - (b[1] - a[1]) * k, (a[1] + b[1]) / 2 + (b[0] - a[0]) * k]
        const start = Math.atan2(a[1] - center[1], a[0] - center[0])
        const r = Math.hypot(a[0] - center[0], a[1] - center[1])
        out.push(...this.arc(center, r, start, 4 * Math.atan(bulge), m).slice(1, -1))
      }
      out.push(b)
    }
    return out
  }

  private write(lines: string[], height: number, m: Matrix, color: Rgb, across: number, down: number, spacing = 1.66) {
    if (!this.withText || !lines.some((l) => l.trim())) return
    if (lines.some((l) => [...l].some((c) => !font.glyphs[c] && c.trim()))) this.unreadableTexts++
    const block = 1 + (lines.length - 1) * spacing
    lines.forEach((line, row) => {
      let x = -textWidth(line) * across
      const y = down * block - 1 - row * spacing
      for (const char of line) {
        const at = times(m, [height, 0, 0, height, x * height, y * height])
        const width = letterWidth(char)
        const outline = font.glyphs[char]?.o
        if (outline) this.letter(outline, at, color)
        // An empty box shows where a character is missing.
        else if (!font.glyphs[char] && char.trim()) {
          this.path([[0.1, 0], [width - 0.1, 0], [width - 0.1, 1], [0.1, 1]], at, color, true)
        }
        x += width
      }
    })
  }

  private letter(outline: string, m: Matrix, color: Rgb) {
    const parts = outline.split(' ')
    let shape: Point[] = []
    for (let i = 0; i < parts.length; ) {
      const command = parts[i++]
      if (command === 'm') {
        this.path(shape, m, color, true)
        shape = []
      }
      if (command === 'm' || command === 'l' || command === 'q' || command === 'b') {
        shape.push([Number(parts[i]) * FONT_SCALE, Number(parts[i + 1]) * FONT_SCALE])
        // Curves are drawn straight. At the size of letters on a floor plan this is not visible.
        i += command === 'q' ? 4 : command === 'b' ? 6 : 2
      }
    }
    this.path(shape, m, color, true)
  }

  private block(name: string, m: Matrix, context: Context) {
    const block = this.file.blocks.get(name.toUpperCase())
    // The depth limit stops a block that contains itself.
    if (!block || context.depth > 20) return false
    this.draw(block.entities, times(m, move(-block.base[0], -block.base[1])), { ...context, depth: context.depth + 1 })
    return true
  }

  draw(entities: Entity[], m: Matrix, context: Context) {
    for (const e of entities) this.entity(e, m, context)
  }

  private entity(e: Entity, m: Matrix, context: Context) {
    const own = e.text(8) ?? '0'
    // Things on layer 0 of a block belong to the layer the block is put on.
    const name = own === '0' && context.depth ? context.layer : own
    const layer = this.file.layers.get(name)
    if (e.num(67) || e.num(60) || layer?.shown === false) return

    const index = e.num(62, 256)
    let color = context.color
    if (e.text(420) !== undefined) color = forDarkFloor(fromNumber(e.num(420)))
    else if (index === 256) {
      color = forDarkFloor(layer?.trueColor !== undefined ? fromNumber(layer.trueColor) : indexed(layer?.color ?? 7))
    } else if (index !== 0) color = forDarkFloor(indexed(Math.abs(index)))

    const flat = times(m, ownAxes(e))
    const radians = Math.PI / 180
    switch (e.type) {
      case 'LINE':
        return this.path([e.point(10), e.point(11)], m, color)
      case 'CIRCLE':
        return this.path(this.arc(e.point(10), e.num(40), 0, 2 * Math.PI, m), flat, color)
      case 'ARC': {
        const from = e.num(50) * radians
        let sweep = (e.num(51) * radians - from) % (2 * Math.PI)
        if (sweep <= 0) sweep += 2 * Math.PI
        return this.path(this.arc(e.point(10), e.num(40), from, sweep, m), flat, color)
      }
      case 'ELLIPSE': {
        const [cx, cy] = e.point(10)
        const [ax, ay] = e.point(11)
        const k = e.num(40, 1) * Math.sign(e.num(230, 1) || 1)
        const from = e.num(41)
        let sweep = e.num(42, 2 * Math.PI) - from
        if (sweep <= 0) sweep += 2 * Math.PI
        const shape: Matrix = [ax, ay, -ay * k, ax * k, cx, cy]
        const placed = times(m, shape)
        // Sized by its long axis, so that a very flat ellipse still gets enough points.
        const long: Matrix = [Math.hypot(ax, ay) * Math.hypot(m[0], m[1]), 0, 0, Math.hypot(ax, ay) * Math.hypot(m[0], m[1]), 0, 0]
        return this.path(this.arc([0, 0], 1, from, sweep, long), placed, color)
      }
      case 'LWPOLYLINE': {
        const points: { at: Point; bulge: number }[] = []
        e.codes.forEach((code, i) => {
          const value = Number.parseFloat(e.values[i])
          if (code === 10) points.push({ at: [value, 0], bulge: 0 })
          else if (code === 20 && points.length) points.at(-1)!.at[1] = value
          else if (code === 42 && points.length) points.at(-1)!.bulge = value
        })
        return this.path(this.withBulges(points, Boolean(e.num(70) & 1), m), flat, color)
      }
      case 'POLYLINE': {
        const flags = e.num(70)
        if (flags & (16 | 64)) return this.skip('3D MESH')
        // 16 marks the control points of a smoothed line, which are not on it.
        const points = e.parts
          .filter((v) => v.type === 'VERTEX' && !(v.num(70) & 16))
          .map((v) => ({ at: v.point(10), bulge: v.num(42) }))
        return this.path(this.withBulges(points, Boolean(flags & 1), m), flags & 8 ? m : flat, color)
      }
      case 'SPLINE': {
        const degree = e.num(71, 3)
        const knots = e.all(40)
        const weights = e.all(41)
        const control = e.points(10).map(([x, y], i): [number, number, number] => {
          const w = weights[i] || 1
          return [x * w, y * w, w]
        })
        if (control.length <= degree || knots.length < control.length + degree + 1) {
          return this.path(e.points(11), m, color, Boolean(e.num(70) & 1))
        }
        const [t0, t1] = [knots[degree], knots[control.length]]
        const n = Math.min(2000, (control.length - degree) * 10)
        const points = Array.from({ length: n + 1 }, (_, i) => onSpline(t0 + ((t1 - t0) * i) / n, degree, knots, control))
        return this.path(points, m, color)
      }
      case 'SOLID':
      case 'TRACE':
        return this.path([10, 11, 13, 12].filter((c) => e.text(c) !== undefined).map((c) => e.point(c)), flat, color, true)
      case '3DFACE':
        return this.path([10, 11, 12, 13].filter((c) => e.text(c) !== undefined).map((c) => e.point(c)), m, color, true)
      case 'LEADER':
        return this.path(e.points(10), m, color)
      case 'TEXT':
      case 'ATTRIB': {
        if (e.type === 'ATTRIB' && e.num(70) & 1) return // hidden attribute
        const align = e.num(72)
        const vertical = e.num(e.type === 'ATTRIB' ? 74 : 73)
        const [x, y] = (align || vertical) && e.text(11) !== undefined && align !== 3 && align !== 5 ? e.point(11) : e.point(10)
        const flags = e.num(71)
        const mirror: Matrix = [e.num(41, 1) * (flags & 2 ? -1 : 1), 0, 0, flags & 4 ? -1 : 1, 0, 0]
        const across = align === 1 || align === 4 ? 0.5 : align === 2 ? 1 : 0
        const down = align === 4 || vertical === 2 ? 0.5 : vertical === 3 ? 0 : 1
        return this.write([symbols(e.text(1) ?? '')], e.num(40, 1), times(flat, times(move(x, y), times(turn(e.num(50)), mirror))), color, across, down)
      }
      case 'MTEXT': {
        const height = e.num(40, 1)
        const source = e.values.filter((_, i) => e.codes[i] === 3).join('') + (e.text(1) ?? '')
        const lines = plainLines(source).flatMap((line) => wrap(line, e.num(41) / height))
        const [dx, dy] = e.point(11)
        const angle = e.text(11) !== undefined ? Math.atan2(dy, dx) / radians : e.num(50)
        const place = Math.max(0, e.num(71, 1) - 1)
        const [x, y] = e.point(10)
        const mirrored = ownAxes(e)[0] < 0 ? -1 : 1
        const at = times(m, times(move(x, y), times(turn(angle), [1, 0, 0, mirrored, 0, 0])))
        return this.write(lines, height, at, color, (place % 3) / 2, Math.floor(place / 3) / 2, 1.66 * e.num(44, 1))
      }
      case 'INSERT': {
        const [x, y] = e.point(10)
        const placed = times(flat, times(move(x, y), turn(e.num(50))))
        const scale: Matrix = [e.num(41, 1) || 1, 0, 0, e.num(42, 1) || 1, 0, 0]
        const inner = { color, layer: name, depth: context.depth }
        const columns = Math.max(1, e.num(70, 1))
        const rows = Math.max(1, e.num(71, 1))
        for (let i = 0; i < columns * rows; i++) {
          const cell = move((i % columns) * e.num(44), Math.floor(i / columns) * e.num(45))
          if (!this.block(e.text(2) ?? '', times(placed, times(cell, scale)), inner)) return this.skip('MISSING BLOCK')
        }
        return this.draw(e.parts, m, context)
      }
      // These come with a block that already holds their lines and text.
      case 'DIMENSION':
      case 'ARC_DIMENSION':
      case 'ACAD_TABLE': {
        const at = e.type === 'ACAD_TABLE' ? times(m, move(...e.point(10))) : m
        if (!this.block(e.text(2) ?? '', at, { color, layer: name, depth: context.depth })) this.skip(e.type)
        return
      }
      // Points, endless helper lines, windows onto the paper and definitions have nothing to show.
      case 'POINT':
      case 'XLINE':
      case 'RAY':
      case 'VIEWPORT':
      case 'ATTDEF':
        return
      default:
        this.skip(e.type)
    }
  }
}

export function readDrawing(data: Buffer, units: string): Drawing {
  const file = read(decode(data))
  const unit = units === 'file' ? INSUNITS[file.insunits] : units
  if (!unit || !METRES[unit]) {
    throw new Error('The drawing does not say which units it uses. Choose them and try again')
  }
  const k = METRES[unit]
  const flatten = (withText: boolean) => {
    const flat = new Flattener(file, withText)
    flat.draw(file.entities, [k, 0, 0, k, 0, 0], { color: forDarkFloor(indexed(7)), layer: '0', depth: 0 })
    return flat
  }
  let flat: Flattener
  let dropped = false
  try {
    flat = flatten(true)
  } catch (err) {
    if (!(err instanceof RangeError)) throw err
    try {
      flat = flatten(false)
      dropped = true
    } catch {
      throw new Error('The drawing is too detailed. Remove or hide layers you do not need, and save it again')
    }
  }
  if (flat.segments === 0) throw new Error('There are no visible lines in this drawing')

  const min = [Infinity, Infinity]
  const max = [-Infinity, -Infinity]
  for (const { points } of flat.lines.values()) {
    for (let i = 0; i < points.length; i++) {
      min[i % 2] = Math.min(min[i % 2], points[i])
      max[i % 2] = Math.max(max[i % 2], points[i])
    }
  }
  const middle = [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2]
  const lines: Drawing['lines'] = new Map()
  for (const [key, { color, points }] of flat.lines) {
    if (!points.length) continue
    // Up on the drawing is away from the viewer in the 3D world, which is -z.
    lines.set(key, { color, points: Float32Array.from(points, (v, i) => (i % 2 ? middle[1] - v : v - middle[0])) })
  }
  return {
    lines,
    units: unit,
    size: [max[0] - min[0], max[1] - min[1]].map((v) => Number(v.toFixed(3))) as Point,
    skipped: dropped ? { ...flat.skipped, 'ALL TEXT': 1 } : flat.skipped,
    unreadableTexts: flat.unreadableTexts,
  }
}
