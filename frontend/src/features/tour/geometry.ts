/**
 * 引导层的几何：圈画在哪、暗场怎么挖洞、说明卡摆哪一边。
 *
 * **全是纯函数，不碰 DOM**——量元素、读视口是 `TourOverlay.vue` 的事，这里只做算术，
 * 所以「卡片会不会摆到屏幕外面去」「圈贴边时会不会画不全」能直接单测，不用起浏览器。
 */

export interface Rect {
  x: number
  y: number
  w: number
  h: number
}

export interface Size {
  w: number
  h: number
}

export type Side = 'top' | 'bottom' | 'left' | 'right'

/** 圈比目标外扩几像素：贴着按钮边画的框会和按钮自己的边框糊在一起。 */
export const PAD = 4
/** 说明卡离圈多远。 */
export const GAP = 12
/** 说明卡离视口边多远。 */
export const MARGIN = 8
/** 圈的圆角。 */
export const RADIUS = 5

/** 这个矩形在屏幕上看得见吗：有面积，并且至少有一部分落在视口里。 */
export function onScreen(r: Rect, viewport: Size): boolean {
  if (r.w <= 0 || r.h <= 0) return false
  return r.x < viewport.w && r.y < viewport.h && r.x + r.w > 0 && r.y + r.h > 0
}

/**
 * 把目标外扩成「圈」，并夹在视口里。
 *
 * 贴着屏幕边的目标（左栏、状态条）外扩之后会出界，出界的那一边就画不出来了——
 * 所以夹回来，圈始终是完整的一个框。
 */
export function ringOf(target: Rect, viewport: Size, pad = PAD): Rect {
  const left = Math.max(1, target.x - pad)
  const top = Math.max(1, target.y - pad)
  const right = Math.min(viewport.w - 1, target.x + target.w + pad)
  const bottom = Math.min(viewport.h - 1, target.y + target.h + pad)
  return { x: left, y: top, w: Math.max(0, right - left), h: Math.max(0, bottom - top) }
}

/** 几个圈的外接矩形——说明卡要躲开的是它们全体。 */
export function unionOf(rects: Rect[]): Rect | null {
  const first = rects[0]
  if (!first) return null
  let left = first.x
  let top = first.y
  let right = first.x + first.w
  let bottom = first.y + first.h
  for (const r of rects.slice(1)) {
    left = Math.min(left, r.x)
    top = Math.min(top, r.y)
    right = Math.max(right, r.x + r.w)
    bottom = Math.max(bottom, r.y + r.h)
  }
  return { x: left, y: top, w: right - left, h: bottom - top }
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max))
}

export interface Placement {
  x: number
  y: number
  /** `center` = 没有圈，摆在屏幕中间；`inside` = 四边都摆不下，只好压在圈里的角上。 */
  side: Side | 'center' | 'inside'
}

/** 没指定偏好时依次试这几边：按钮多半在顶上的工具条里，所以先试下面。 */
const ORDER: Side[] = ['bottom', 'right', 'top', 'left']

/**
 * 说明卡摆哪。
 *
 * 规矩只有三条：**不出屏、不压住圈、尽量照步骤想要的那一边**。先试 `prefer`，摆不下就照
 * `ORDER` 挨个试；圈住的是一整块面板（四边都没地方）时退到圈里的右下角——压住一角总比
 * 摆到屏幕外面强。
 */
export function placeCard(
  anchor: Rect | null,
  card: Size,
  viewport: Size,
  prefer?: Side,
): Placement {
  const maxX = viewport.w - card.w - MARGIN
  const maxY = viewport.h - card.h - MARGIN
  if (!anchor) {
    return {
      x: clamp((viewport.w - card.w) / 2, MARGIN, maxX),
      y: clamp((viewport.h - card.h) / 2, MARGIN, maxY),
      side: 'center',
    }
  }
  const room: Record<Side, number> = {
    top: anchor.y,
    bottom: viewport.h - (anchor.y + anchor.h),
    left: anchor.x,
    right: viewport.w - (anchor.x + anchor.w),
  }
  const need: Record<Side, number> = {
    top: card.h + GAP + MARGIN,
    bottom: card.h + GAP + MARGIN,
    left: card.w + GAP + MARGIN,
    right: card.w + GAP + MARGIN,
  }
  const fits = (side: Side): boolean => room[side] >= need[side]
  const side = prefer && fits(prefer) ? prefer : ORDER.find(fits)
  if (!side) {
    return {
      x: clamp(anchor.x + anchor.w - card.w - GAP, MARGIN, maxX),
      y: clamp(anchor.y + anchor.h - card.h - GAP, MARGIN, maxY),
      side: 'inside',
    }
  }
  const midX = clamp(anchor.x + anchor.w / 2 - card.w / 2, MARGIN, maxX)
  const midY = clamp(anchor.y + anchor.h / 2 - card.h / 2, MARGIN, maxY)
  if (side === 'bottom') return { x: midX, y: anchor.y + anchor.h + GAP, side }
  if (side === 'top') return { x: midX, y: anchor.y - GAP - card.h, side }
  if (side === 'right') return { x: anchor.x + anchor.w + GAP, y: midY, side }
  return { x: anchor.x - GAP - card.w, y: midY, side }
}

function n(value: number): string {
  return String(Math.round(value * 10) / 10)
}

/** 一个圆角矩形的 SVG 子路径。 */
export function roundedRect(r: Rect, radius = RADIUS): string {
  const k = Math.max(0, Math.min(radius, r.w / 2, r.h / 2))
  const x2 = r.x + r.w
  const y2 = r.y + r.h
  return (
    `M${n(r.x + k)} ${n(r.y)}H${n(x2 - k)}A${n(k)} ${n(k)} 0 0 1 ${n(x2)} ${n(r.y + k)}` +
    `V${n(y2 - k)}A${n(k)} ${n(k)} 0 0 1 ${n(x2 - k)} ${n(y2)}` +
    `H${n(r.x + k)}A${n(k)} ${n(k)} 0 0 1 ${n(r.x)} ${n(y2 - k)}` +
    `V${n(r.y + k)}A${n(k)} ${n(k)} 0 0 1 ${n(r.x + k)} ${n(r.y)}Z`
  )
}

/**
 * 暗场的路径：整屏一块，按 `evenodd` 把每个圈挖掉。
 *
 * 暗场是**一个** SVG path，它同时干两件事——把别处压暗，和挡住别处的点击（SVG 的命中只认
 * 画出来的部分，挖掉的洞自然点得穿）。所以「圈住的地方能不能点」不用另算一遍矩形。
 */
export function maskPath(viewport: Size, holes: Rect[], radius = RADIUS): string {
  const outer = `M0 0H${n(viewport.w)}V${n(viewport.h)}H0Z`
  return outer + holes.map((h) => roundedRect(h, radius)).join('')
}

/**
 * 圈从上一处滑到下一处：每帧往目标靠一截，差不到半像素就直接到位。
 *
 * 直接跳过去的话，人要重新在屏幕上找「这一步圈的是哪」；滑过去眼睛会跟着走。
 */
export function approach(cur: Rect, dst: Rect, k = 0.28): Rect {
  const step = (a: number, b: number): number => (Math.abs(b - a) < 0.5 ? b : a + (b - a) * k)
  return {
    x: step(cur.x, dst.x),
    y: step(cur.y, dst.y),
    w: step(cur.w, dst.w),
    h: step(cur.h, dst.h),
  }
}

export function sameRect(a: Rect, b: Rect): boolean {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h
}
