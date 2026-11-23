/**
 * 新手引导的状态：走到哪一节哪一步、开着没有、暂停没有。
 *
 * 内容（章节 / 步骤 / 文案）在 `features/tour/chapters.ts`，画圈与跳页在
 * `features/tour/TourOverlay.vue`。这里只管「现在是第几步」——**不碰路由也不碰 DOM**，
 * 所以走位的规矩能直接单测。
 *
 * 三件事各记在哪：
 *
 *   1. **走到哪了**记在这台浏览器里（localStorage）。引导教的是「这个人」，换个人、换台电脑
 *      本来就该从头看；线上的受限访问者也读不了后端那份应用级状态（它在权限表里是管理员的）。
 *   2. **要不要自动弹**：管得了这台机器的人照旧认后端的 `onboarding.json`（`first_run` 且
 *      没走完也没跳过，见 `stores/onboarding.ts`）——桌面版清了浏览器缓存也不会再弹一次；
 *      别的访问者认本地的 `seen`。
 *   3. **退出 ≠ 走完**，但两者都不会再自动弹：退出写 `skipped`，走完写 `completed`
 *      （接口没变，还是 `PATCH /onboarding`）。想再看随时从标题栏的「引导」进。
 *
 * 暂停是另一回事：人想先自己点点看，引导就收成右下角的一个小条，位置原样留着。
 */

import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { chaptersFor, type TourChapter, type TourStep } from '@/features/tour/chapters'
import { useOnboardingStore } from './onboarding'
import { useSessionStore } from './session'

const KEY = 'aivs-tour'

interface Saved {
  chapter?: string
  step?: string
  done?: string[]
  seen?: boolean
  active?: boolean
  paused?: boolean
}

/** 读上次的位置：localStorage 不可用或内容坏了，都不该让应用起不来。 */
function load(): Saved {
  try {
    const raw = window.localStorage.getItem(KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Saved
    return typeof parsed === 'object' && parsed !== null ? parsed : {}
  } catch {
    return {}
  }
}

export const useTourStore = defineStore('tour', () => {
  const session = useSessionStore()
  const saved = load()

  /** 引导开着没有。开着不等于画在屏幕上：暂停时只剩右下角一个小条。 */
  const active = ref(false)
  const paused = ref(false)
  /** 说明卡现在显示的是目录（挑一节）而不是某一步。 */
  const menu = ref(false)
  /** 目录是在引导没开着的时候打开的（标题栏那颗按钮）：这时关掉目录就是整个收起来。 */
  const fromIdle = ref(false)
  const chapterId = ref(typeof saved.chapter === 'string' ? saved.chapter : '')
  const stepId = ref(typeof saved.step === 'string' ? saved.step : '')
  /** 走完过的章节 id。目录上打勾用。 */
  const done = ref<string[]>(
    Array.isArray(saved.done) ? saved.done.filter((id) => typeof id === 'string') : [],
  )
  /** 这台浏览器上看过（或者明确退出过）引导——没权限读后端状态的访问者靠它决定弹不弹。 */
  const seen = ref(saved.seen === true)

  /** 这位访问者看得到的章节。权限变了（登录、换 Key）它跟着变。 */
  const chapters = computed<TourChapter[]>(() => chaptersFor(session.can))
  const chapterIndex = computed(() =>
    Math.max(
      0,
      chapters.value.findIndex((c) => c.id === chapterId.value),
    ),
  )
  const chapter = computed<TourChapter | null>(() => chapters.value[chapterIndex.value] ?? null)
  const steps = computed<TourStep[]>(() => chapter.value?.steps ?? [])
  const index = computed(() =>
    Math.max(
      0,
      steps.value.findIndex((s) => s.id === stepId.value),
    ),
  )
  const step = computed<TourStep | null>(() => steps.value[index.value] ?? null)
  const isFirst = computed(() => chapterIndex.value === 0 && index.value === 0)
  const isLast = computed(
    () => chapterIndex.value >= chapters.value.length - 1 && index.value >= steps.value.length - 1,
  )

  watch([active, paused, chapterId, stepId, done, seen], () => {
    try {
      window.localStorage.setItem(
        KEY,
        JSON.stringify({
          chapter: chapterId.value,
          step: stepId.value,
          done: done.value,
          seen: seen.value,
          active: active.value,
          paused: paused.value,
        } satisfies Saved),
      )
    } catch {
      // 存不下就算了：这一轮照常能走，只是刷新后从头开始
    }
  })

  function place(chapter: string, stepAt?: string): void {
    chapterId.value = chapter
    const list = chapters.value.find((c) => c.id === chapter)?.steps ?? []
    stepId.value = stepAt ?? list[0]?.id ?? ''
  }

  /** 存下来的位置已经不在了（改版删了那一步 / 换了一把看不到那一节的 Key）就回到能落脚的地方。 */
  function settle(): void {
    if (!chapters.value.some((c) => c.id === chapterId.value)) {
      place(chapters.value[0]?.id ?? '')
    } else if (!steps.value.some((s) => s.id === stepId.value)) {
      stepId.value = steps.value[0]?.id ?? ''
    }
  }

  function show(): void {
    active.value = true
    paused.value = false
    menu.value = false
    fromIdle.value = false
  }

  /** 打开引导，接着上次那一步（没看过就是第一步）。 */
  function start(): void {
    settle()
    show()
  }

  /** 从头再走一遍：目录上的勾也清掉。 */
  function restart(): void {
    done.value = []
    place(chapters.value[0]?.id ?? '')
    show()
  }

  /** 打开引导并落在目录上——标题栏那颗按钮走这条：先让人挑看哪一节。 */
  function openMenu(): void {
    const idle = !active.value
    settle()
    show()
    menu.value = true
    fromIdle.value = idle
  }

  /** 收起目录。本来在看某一步的回到那一步；只是点开目录看了一眼的，整个收起来。 */
  function closeMenu(): void {
    if (fromIdle.value) void exit()
    else menu.value = false
  }

  /**
   * 跳到某一节。点的是正看到一半的那一节就接着上次那一步，不从这一节的头再来；
   * 给了 `at` 就直接落在那一步上（设置页的「圈给我看」：人已经在那一页了，不必再从
   * 「点左下角的设置」讲起）。
   */
  function goChapter(id: string, at?: string): void {
    const target = chapters.value.find((c) => c.id === id)
    if (!target) return
    if (at && target.steps.some((s) => s.id === at)) place(id, at)
    else if (id !== chapterId.value) place(id)
    else settle()
    show()
  }

  function next(): void {
    const following = steps.value[index.value + 1]
    if (following) {
      stepId.value = following.id
      return
    }
    const cur = chapter.value
    if (cur && !done.value.includes(cur.id)) done.value = [...done.value, cur.id]
    const after = chapters.value[chapterIndex.value + 1]
    if (after) place(after.id)
    else void finish()
  }

  /** 往回一步；已经在一节的开头就回到上一节的最后一步。 */
  function prev(): void {
    const before = steps.value[index.value - 1]
    if (before) {
      stepId.value = before.id
      return
    }
    const earlier = chapters.value[chapterIndex.value - 1]
    if (earlier) place(earlier.id, earlier.steps[earlier.steps.length - 1]?.id)
  }

  /** 先自己试试：引导收成一个小条，位置留着。 */
  function pause(): void {
    if (active.value) paused.value = true
  }

  function resume(): void {
    if (!active.value) return
    paused.value = false
    menu.value = false
  }

  /**
   * 告诉后端「不用再自动弹了」。只有管得了这台机器的人有那份状态可写；别人认的是本地的
   * `seen`。失败不抛（`stores/onboarding.ts` 自己接住并留在 `lastError` 里）：记不住的后果
   * 只是下次启动再弹一次，不值得为它挡住「退出」。
   */
  async function remember(completed: boolean): Promise<void> {
    if (!session.can.settings) return
    const wiz = useOnboardingStore()
    if (completed) {
      if (!wiz.state?.completed) await wiz.complete()
    } else if (!wiz.state?.completed && !wiz.state?.skipped) {
      await wiz.skip()
    }
  }

  function hide(): void {
    active.value = false
    paused.value = false
    menu.value = false
    fromIdle.value = false
    seen.value = true
  }

  /** 退出：不再自动弹，位置留着（下次从标题栏进来接着看）。 */
  async function exit(): Promise<void> {
    hide()
    await remember(false)
  }

  /** 走完：全部打勾，位置回到开头（下次打开是从头看，不是停在最后一步）。 */
  async function finish(): Promise<void> {
    done.value = chapters.value.map((c) => c.id)
    place(chapters.value[0]?.id ?? '')
    hide()
    await remember(true)
  }

  /**
   * 进应用时调一次：上次看到一半就刷新了页面的，原样摆回来（暂停着的仍然暂停）；
   * 从没看过的人自动开始。
   */
  async function boot(): Promise<void> {
    if (session.can.settings) await useOnboardingStore().load()
    if (active.value) return
    if (saved.active === true) {
      settle()
      active.value = true
      paused.value = saved.paused === true
      return
    }
    const fresh = session.can.settings ? useOnboardingStore().shouldAutoOpen : !seen.value
    if (fresh) start()
  }

  return {
    active,
    paused,
    menu,
    fromIdle,
    chapterId,
    stepId,
    done,
    seen,
    chapters,
    chapterIndex,
    chapter,
    steps,
    index,
    step,
    isFirst,
    isLast,
    start,
    restart,
    openMenu,
    closeMenu,
    goChapter,
    next,
    prev,
    pause,
    resume,
    exit,
    finish,
    boot,
  }
})
