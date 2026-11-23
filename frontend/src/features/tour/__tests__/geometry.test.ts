import { describe, expect, it } from 'vitest'
import {
  GAP,
  MARGIN,
  approach,
  maskPath,
  onScreen,
  placeCard,
  ringOf,
  roundedRect,
  unionOf,
} from '../geometry'

const VIEW = { w: 1280, h: 800 }
const CARD = { w: 320, h: 180 }

describe('引导层的几何', () => {
  it('圈比目标外扩一圈；贴着屏幕边的目标夹回视口里，框始终画得全', () => {
    expect(ringOf({ x: 100, y: 50, w: 80, h: 20 }, VIEW)).toEqual({ x: 96, y: 46, w: 88, h: 28 })
    // 左栏：贴着左边与上下边
    const rail = ringOf({ x: 0, y: 28, w: 48, h: 748 }, VIEW)
    expect(rail.x).toBeGreaterThan(0)
    expect(rail.x + rail.w).toBe(52)
    // 状态条：贴着底边与左右边
    const bar = ringOf({ x: 0, y: 776, w: 1280, h: 24 }, VIEW)
    expect(bar.y + bar.h).toBeLessThan(VIEW.h)
    expect(bar.x + bar.w).toBeLessThan(VIEW.w)
  })

  it('没有面积、或者整个在屏幕外面的目标不算看得见', () => {
    expect(onScreen({ x: 10, y: 10, w: 0, h: 0 }, VIEW)).toBe(false)
    expect(onScreen({ x: 10, y: 900, w: 50, h: 20 }, VIEW)).toBe(false)
    expect(onScreen({ x: -40, y: 10, w: 50, h: 20 }, VIEW)).toBe(true)
  })

  it('没有圈时说明卡摆在屏幕正中', () => {
    expect(placeCard(null, CARD, VIEW)).toEqual({ x: 480, y: 310, side: 'center' })
  })

  it('工具条上的按钮：说明卡默认摆在它下面，并且不出屏', () => {
    const button = { x: 60, y: 70, w: 80, h: 20 }
    const at = placeCard(button, CARD, VIEW)
    expect(at.side).toBe('bottom')
    expect(at.y).toBe(button.y + button.h + GAP)
    // 按钮靠左，居中对齐会出屏，所以被夹回来
    expect(at.x).toBe(MARGIN)
  })

  it('照步骤想要的那一边摆；那一边摆不下就换一边', () => {
    const nav = { x: 0, y: 200, w: 48, h: 40 }
    expect(placeCard(nav, CARD, VIEW, 'right').side).toBe('right')
    // 左边只有 0 像素：想摆左边也摆不下，退到摆得下的第一边
    expect(placeCard(nav, CARD, VIEW, 'left').side).toBe('bottom')
    // 底下的状态条：下面没地方，只能往上
    const status = { x: 0, y: 776, w: 1280, h: 24 }
    const above = placeCard(status, CARD, VIEW)
    expect(above.side).toBe('top')
    expect(above.y + CARD.h).toBeLessThanOrEqual(status.y - GAP)
  })

  it('圈住一整块面板、四边都摆不下时压在圈里的角上，仍然不出屏', () => {
    const page = { x: 52, y: 32, w: 1224, h: 740 }
    const at = placeCard(page, CARD, VIEW)
    expect(at.side).toBe('inside')
    expect(at.x + CARD.w).toBeLessThanOrEqual(VIEW.w - MARGIN)
    expect(at.y + CARD.h).toBeLessThanOrEqual(VIEW.h - MARGIN)
    expect(at.x).toBeGreaterThanOrEqual(MARGIN)
  })

  it('视口比说明卡还小也不会算出负坐标', () => {
    const at = placeCard({ x: 10, y: 10, w: 20, h: 20 }, CARD, { w: 300, h: 150 })
    expect(at.x).toBe(MARGIN)
    expect(at.y).toBe(MARGIN)
  })

  it('几个圈的外接矩形', () => {
    expect(unionOf([])).toBeNull()
    expect(
      unionOf([
        { x: 10, y: 10, w: 20, h: 20 },
        { x: 100, y: 40, w: 50, h: 10 },
      ]),
    ).toEqual({ x: 10, y: 10, w: 140, h: 40 })
  })

  it('暗场路径 = 整屏一块 + 每个圈一个子路径（evenodd 挖洞）', () => {
    const d = maskPath(VIEW, [
      { x: 10, y: 10, w: 100, h: 40 },
      { x: 300, y: 300, w: 50, h: 50 },
    ])
    expect(d.startsWith('M0 0H1280V800H0Z')).toBe(true)
    expect(d.match(/Z/g)).toHaveLength(3)
    // 圆角不超过矩形的一半：再小的目标也不会画出自相交的路径
    expect(roundedRect({ x: 0, y: 0, w: 4, h: 4 }, 10)).toContain('A2 2')
  })

  it('圈往目标滑：每帧靠近一截，差不到半像素直接到位', () => {
    const from = { x: 0, y: 0, w: 10, h: 10 }
    const to = { x: 100, y: 0, w: 10.3, h: 10 }
    const next = approach(from, to)
    expect(next.x).toBeGreaterThan(0)
    expect(next.x).toBeLessThan(100)
    expect(next.w).toBe(10.3)
    let cur = from
    for (let i = 0; i < 60; i++) cur = approach(cur, to)
    expect(cur).toEqual(to)
  })
})
