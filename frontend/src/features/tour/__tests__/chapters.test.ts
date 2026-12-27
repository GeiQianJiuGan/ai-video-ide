import { describe, expect, it } from 'vitest'
import routerSource from '@/app/router.ts?raw'
import { APP_NAV, PROJECT_NAV, featureByRoute } from '@/app/features'
import {
  CHAPTERS,
  chaptersFor,
  projectGate,
  targetsOf,
  type TourCan,
  type TourStep,
} from '../chapters'

/**
 * 引导圈的是**真按钮**：每一步的 `target` 都得是某个模板里真的写着的 `data-tour`。
 * 页面改版把锚点挪没了，引导就会圈出一块空气——所以在这里逐条对账。
 */
const templates = Object.values(
  import.meta.glob('/src/**/*.vue', { query: '?raw', import: 'default', eager: true }),
).join('\n')

/** 模板里写死的锚点：`data-tour="x"`。 */
const literal = new Set([...templates.matchAll(/[^:]data-tour="([a-z0-9-]+)"/g)].map((m) => m[1]))

/**
 * 两族动态锚点：左栏每个导航项是 `nav-<功能 id>`（`ActivityBar.vue`），设置页每一组是
 * `settings-<分组 id>`（`SettingsView.vue`；分组 id 来自后端 `appsettings.GROUPS`，
 * 这里列的是引导实际要圈的那两组）。
 */
const FAMILIES: Array<{ prefix: string; pattern: string; ids: readonly string[] }> = [
  { prefix: 'nav-', pattern: ':data-tour="`nav-${', ids: [...APP_NAV, ...PROJECT_NAV] },
  { prefix: 'settings-', pattern: ':data-tour="`settings-${group.id}`"', ids: ['video', 'llm'] },
]

function anchored(id: string): boolean {
  if (literal.has(id)) return true
  return FAMILIES.some(
    (f) =>
      id.startsWith(f.prefix) &&
      templates.includes(f.pattern) &&
      f.ids.includes(id.slice(f.prefix.length)),
  )
}

const routeNames = new Set([...routerSource.matchAll(/name: '([a-z-]+)'/g)].map((m) => m[1]))

const OWNER: TourCan = {
  host_paths: true,
  settings: true,
  tela: true,
  create_project: true,
  write: true,
  generate: true,
  delete: true,
  library: true,
}
const GUEST: TourCan = {
  ...OWNER,
  host_paths: false,
  settings: false,
  tela: false,
  create_project: false,
}

const everyStep: Array<{ chapter: string; needsProject: boolean; step: TourStep }> = [
  ...CHAPTERS.flatMap((c) =>
    c.steps.map((step) => ({ chapter: c.id, needsProject: c.needsProject === true, step })),
  ),
  { chapter: '（进项目那一步）', needsProject: false, step: projectGate(OWNER) },
  { chapter: '（进项目那一步）', needsProject: false, step: projectGate(GUEST) },
]

describe('新手引导的内容', () => {
  it('每一步圈的锚点都真的写在某个模板里', () => {
    const missing = everyStep.flatMap(({ chapter, step }) =>
      targetsOf(step)
        .filter((id) => !anchored(id))
        .map((id) => `${chapter}/${step.id} → ${id}`),
    )
    expect(missing).toEqual([])
    // 对账本身没有失灵：模板确实被读到了，编出来的锚点对不上
    expect(literal.size).toBeGreaterThan(20)
    expect(anchored('no-such-anchor')).toBe(false)
    expect(anchored('nav-no-such-page')).toBe(false)
  })

  it('要去的页面都是真路由；写了 go 的那一步必须圈着能点过去的东西', () => {
    for (const { chapter, step } of everyStep) {
      const where = `${chapter}/${step.id}`
      if (step.route) expect(routeNames.has(step.route), `${where} 的 route`).toBe(true)
      if (step.go) {
        expect(routeNames.has(step.go), `${where} 的 go`).toBe(true)
        expect(targetsOf(step).length, `${where} 没有可点的目标`).toBeGreaterThan(0)
      }
    }
  })

  it('章节 id 不重复，一节里的步骤 id 不重复，每一步都有话可说', () => {
    expect(new Set(CHAPTERS.map((c) => c.id)).size).toBe(CHAPTERS.length)
    for (const c of CHAPTERS) {
      expect(new Set(c.steps.map((s) => s.id)).size, c.id).toBe(c.steps.length)
      for (const s of c.steps) {
        expect(s.title.trim(), `${c.id}/${s.id}`).not.toBe('')
        expect(s.body.length, `${c.id}/${s.id}`).toBeGreaterThan(0)
      }
    }
  })

  it('要站在项目里才看得到的东西，所在的那一节必须标 needsProject', () => {
    // 否则没打开项目时引导会跳去一个带不上 pid 的页面，或者去圈一个此刻不存在的导航项
    const projectNav = new Set<string>(PROJECT_NAV)
    for (const { chapter, needsProject, step } of everyStep) {
      const inProject =
        featureByRoute(step.route)?.scope === 'project' ||
        targetsOf(step).some((id) => id.startsWith('nav-') && projectNav.has(id.slice(4))) ||
        targetsOf(step).some((id) => ['nav-exit', 'nav-mode', 'title-director'].includes(id))
      if (inProject) expect(needsProject, `${chapter}/${step.id}`).toBe(true)
    }
  })

  it('受限访问者看不到只有管理员进得去的地方：设置页那一节、AI 导演那两步', () => {
    const seen = chaptersFor(GUEST)
    const targets = seen.flatMap((c) => c.steps.flatMap(targetsOf))
    expect(seen.map((c) => c.id)).not.toContain('service')
    expect(targets.some((id) => id.startsWith('settings-') || id === 'nav-settings')).toBe(false)
    expect(targets).not.toContain('title-director')
    expect(targets).not.toContain('director-dock')
    // 其余照旧：认识界面、进项目、备素材、写剧本、分镜、时间线、收尾
    expect(seen.map((c) => c.id)).toEqual([
      'shell',
      'project',
      'cast',
      'story',
      'board',
      'generate',
      'timeline',
      'finish',
    ])
    // 本机什么都看得到，一节不少
    expect(chaptersFor(OWNER)).toHaveLength(CHAPTERS.length)
  })

  it('「先进一个项目」只列这位访问者真的走得通的路', () => {
    const owner = projectGate(OWNER).body.join('\n')
    expect(owner).toContain('演示项目')
    expect(owner).toContain('新建项目')
    const guest = projectGate(GUEST).body.join('\n')
    expect(guest).not.toContain('演示项目')
    expect(guest).not.toContain('新建项目')
    expect(guest).toContain('打开')
  })
})
