import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  patch: vi.fn(),
  planDemo: vi.fn(),
  createDemo: vi.fn(),
}))

vi.mock('@/shared/api/endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: '' },
}))
vi.mock('@/shared/api/onboarding', () => ({ onboardingApi: mocks }))

import { CHAPTERS } from '@/features/tour/chapters'
import { useSessionStore } from '../session'
import { useTourStore } from '../tour'

const STATE = {
  completed: false,
  skipped: false,
  step: 'welcome',
  steps: ['welcome'],
  first_run: true,
  demo_dir: '',
  demo_seeded_at: '',
  default_demo_dir: 'D:/docs/演示项目',
  demo_exists: false,
}

/** 一个够用的 localStorage：测「刷新页面之后还记不记得」要两个 store 读同一份。 */
function stubStorage(): Map<string, string> {
  const data = new Map<string, string>()
  vi.stubGlobal('window', {
    localStorage: {
      getItem: (key: string) => data.get(key) ?? null,
      setItem: (key: string, value: string) => void data.set(key, value),
    },
  })
  return data
}

/** 线上部署里的受限访问者：进不了设置页，也读不了后端那份引导状态。 */
function asGuest(): void {
  const session = useSessionStore()
  session.profile = {
    ...session.profile,
    mode: 'server',
    admin: false,
    can: { ...session.profile.can, host_paths: false, settings: false, create_project: false },
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mocks.get.mockResolvedValue({ ...STATE })
  mocks.patch.mockImplementation(async (patch: object) => ({
    ...STATE,
    first_run: false,
    ...patch,
  }))
})

afterEach(() => vi.unstubAllGlobals())

describe('新手引导的走位', () => {
  it('从第一步一路「下一步」：章节挨个打勾，走完后收起并告诉后端不用再弹', async () => {
    const tour = useTourStore()
    await tour.boot()
    expect(tour.active).toBe(true)
    expect(tour.chapter?.id).toBe('shell')
    expect(tour.step?.id).toBe('welcome')
    expect(tour.isFirst).toBe(true)

    const visited: string[] = []
    for (let guard = 0; guard < 200 && tour.active; guard++) {
      visited.push(`${tour.chapter?.id}/${tour.step?.id}`)
      tour.next()
    }
    await vi.waitFor(() => expect(mocks.patch).toHaveBeenCalledWith({ completed: true }))

    // 本机什么都能做：每一节每一步都走到了，一步不重复
    const all = CHAPTERS.flatMap((c) => c.steps.map((s) => `${c.id}/${s.id}`))
    expect(visited).toEqual(all)
    expect(tour.active).toBe(false)
    expect(tour.seen).toBe(true)
    expect(tour.done).toEqual(CHAPTERS.map((c) => c.id))
    // 走完之后位置回到开头：下次打开是从头看，不是停在最后一步
    expect(tour.step?.id).toBe('welcome')
  })

  it('「上一步」在一节的开头会回到上一节的最后一步；已经是第一步就原地不动', () => {
    const tour = useTourStore()
    tour.start()
    tour.prev()
    expect(tour.step?.id).toBe('welcome')

    tour.goChapter('cast')
    expect(tour.index).toBe(0)
    tour.prev()
    expect(tour.chapter?.id).toBe('project')
    expect(tour.index).toBe(tour.steps.length - 1)
  })

  it('目录：跳到别的一节从那一节的头开始；点正在看的那一节接着上次那一步', () => {
    const tour = useTourStore()
    tour.goChapter('cast')
    tour.next()
    tour.next()
    const at = tour.step?.id
    tour.openMenu()
    expect(tour.menu).toBe(true)
    tour.goChapter('cast')
    expect(tour.menu).toBe(false)
    expect(tour.step?.id).toBe(at)
    tour.goChapter('timeline')
    expect(tour.index).toBe(0)
    tour.goChapter('不存在的一节')
    expect(tour.chapter?.id).toBe('timeline')
    // 指定落在哪一步（设置页的「圈给我看」）；那一步不存在就照常从头
    tour.goChapter('service', 'settings-video')
    expect(tour.step?.id).toBe('settings-video')
    tour.goChapter('cast', '没有这一步')
    expect(tour.index).toBe(0)
  })

  it('受限访问者看不到要管理员权限的章节与步骤，退出也不去写后端那份状态', async () => {
    asGuest()
    const tour = useTourStore()
    await tour.boot()
    expect(mocks.get).not.toHaveBeenCalled()
    // 从没看过：自动开始
    expect(tour.active).toBe(true)
    expect(tour.chapters.map((c) => c.id)).not.toContain('service')
    const story = tour.chapters.find((c) => c.id === 'story')
    expect(story?.steps.map((s) => s.id)).not.toContain('director-dock')

    await tour.exit()
    expect(tour.active).toBe(false)
    expect(tour.seen).toBe(true)
    expect(mocks.patch).not.toHaveBeenCalled()
  })

  it('管得了这台机器的人：只在首次运行时自动开始；退出写 skipped，不重复写', async () => {
    mocks.get.mockResolvedValue({ ...STATE, first_run: false, completed: true })
    const done = useTourStore()
    await done.boot()
    expect(done.active).toBe(false)

    setActivePinia(createPinia())
    mocks.get.mockResolvedValue({ ...STATE })
    const fresh = useTourStore()
    await fresh.boot()
    expect(fresh.active).toBe(true)
    await fresh.exit()
    expect(mocks.patch).toHaveBeenCalledTimes(1)
    expect(mocks.patch).toHaveBeenCalledWith({ skipped: true })
    // 已经记过「跳过」了：再开再退不用再写一遍
    fresh.start()
    await fresh.exit()
    expect(mocks.patch).toHaveBeenCalledTimes(1)
  })

  it('暂停只是收起来：位置留着，继续之后还在那一步', () => {
    const tour = useTourStore()
    tour.goChapter('story')
    tour.next()
    const at = tour.step?.id
    tour.pause()
    expect(tour.active).toBe(true)
    expect(tour.paused).toBe(true)
    tour.resume()
    expect(tour.paused).toBe(false)
    expect(tour.step?.id).toBe(at)
  })

  it('刷新页面之后接着上次那一步；暂停着的仍然暂停', async () => {
    const data = stubStorage()
    asGuest()
    const before = useTourStore()
    before.goChapter('cast')
    before.next()
    before.pause()
    await vi.waitFor(() => expect(data.get('aivs-tour')).toContain('"paused":true'))

    setActivePinia(createPinia())
    asGuest()
    const after = useTourStore()
    expect(after.active).toBe(false)
    await after.boot()
    expect(after.active).toBe(true)
    expect(after.paused).toBe(true)
    expect(after.chapter?.id).toBe('cast')
    expect(after.step?.id).toBe(before.step?.id)
  })

  it('存下来的位置已经不存在（改版 / 换了权限）就回到第一步，而不是停在一块空白上', async () => {
    const data = stubStorage()
    data.set(
      'aivs-tour',
      JSON.stringify({ chapter: 'service', step: 'settings-video', active: true }),
    )
    asGuest()
    const tour = useTourStore()
    await tour.boot()
    expect(tour.active).toBe(true)
    expect(tour.chapter?.id).toBe('shell')
    expect(tour.step?.id).toBe('welcome')

    data.set('aivs-tour', '{坏掉的 JSON')
    setActivePinia(createPinia())
    expect(useTourStore().step?.id).toBe('welcome')
  })
})
