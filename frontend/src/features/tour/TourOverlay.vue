<script setup lang="ts">
/**
 * 新手引导层：把真实界面上的按钮**圈出来**，旁边放一张说明卡，一步一步带着点。
 *
 * 它取代了原来那个五步的大弹窗（`features/onboarding/OnboardingWizard.vue`）。弹窗把话都
 * 讲对了，可它挡在界面前面讲——关掉之后，人面前还是那个不知道该点哪的界面。
 *
 * 分工：**讲什么**在 `chapters.ts`，**走到哪**在 `stores/tour.ts`，这里只管三件事——
 * 找到要圈的元素并跟住它、必要时先跳到那一页、在合适的时候让到一边。
 *
 * 几个刻意的取舍：
 *
 *   1. **每帧重新量一遍**，不靠 ResizeObserver / 滚动事件拼。要跟住的东西太杂（面板拖宽、
 *      停靠栏开合、懒加载的页面、列表滚动），一帧一次 `getBoundingClientRect` 反而是最
 *      不会漏的写法；只在引导开着且没暂停时跑。
 *   2. **暗场是一个 SVG path**（`geometry.ts::maskPath`）：按 evenodd 把圈挖掉，于是它既
 *      压暗别处、又挡住别处的点击，而洞里天然点得穿。步骤没放行（`interactive` / `go`）
 *      时再往洞上盖一块透明的。
 *   3. **有弹窗开着就整层让位**。用户从圈住的按钮点开了「新建角色」，那个弹窗自己会把话
 *      讲清楚；引导压在上面只会两头挡。弹窗关掉后原地回来。
 *   4. **人走开了不追**。圈住的地方放行点击时，人可能顺手点去了别的页面——这时收成右下角
 *      的一个小条（暂停），而不是把他拽回来。点「继续」才跳回那一步所在的页面。
 *   5. **找不到要圈的东西不装没事**（硬约束 4）。等一会儿还没有，就把说明卡摆到屏幕中间
 *      并写明原因，「下一步」照样能按——引导永远不会把人困在一块按不动的暗场后面。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  GraduationCap,
  List,
  MousePointerClick,
  Pause,
  Play,
  X,
} from '@lucide/vue'
import AppButton from '@/shared/ui/AppButton.vue'
import { featureByRoute } from '@/app/features'
import { useConsoleStore } from '@/stores/console'
import { useProjectStore } from '@/stores/project'
import { useSessionStore } from '@/stores/session'
import { useShellStore } from '@/stores/shell'
import { useTourStore } from '@/stores/tour'
import { projectGate, targetsOf, type TourStep } from './chapters'
import {
  approach,
  maskPath,
  onScreen,
  placeCard,
  ringOf,
  roundedRect,
  sameRect,
  unionOf,
  type Rect,
} from './geometry'

const tour = useTourStore()
const proj = useProjectStore()
const session = useSessionStore()
const shell = useShellStore()
const consolePanel = useConsoleStore()
const route = useRoute()
const router = useRouter()

/** reka-ui 的弹窗开着时长这样。引导自己不是弹窗，所以不会把自己算进去。 */
const DIALOG = '[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]'
/** 等多久还找不到要圈的东西就认输（毫秒）。懒加载的页面通常几百毫秒内就出来了。 */
const LOST_AFTER = 1500
const calm = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false

/** 与 `ActivityBar` 同一个口径：URL 里的 pid 优先，设置页这类没有 pid 的页面退到 store。 */
const openPid = computed(() => (route.params.pid as string | undefined) ?? proj.current?.id ?? null)

/** 这一节要在项目里演示，而眼下没有打开的项目：先摆「进一个项目」那一步。 */
const gated = computed(() => tour.active && !!tour.chapter?.needsProject && !openPid.value)
const gate = computed(() => projectGate(session.can))
const step = computed<TourStep | null>(() => {
  if (!tour.active) return null
  return gated.value ? gate.value : tour.step
})
/** 这一步的身份。步骤 id 只在一节里唯一，所以带上章节。 */
const stepKey = computed(() => {
  if (!tour.active || tour.paused || tour.menu || !step.value) return ''
  return gated.value ? 'gate' : `${tour.chapter?.id ?? ''}/${step.value.id}`
})

const viewport = reactive({ w: window.innerWidth, h: window.innerHeight })
/** 画在屏幕上的圈（滑动中的位置，不一定已经到位）。 */
const holes = ref<Rect[]>([])
/** 这一步要圈的东西此刻在屏幕上。 */
const located = ref(false)
/** 等够久了还是没有。 */
const lost = ref(false)
/** 有弹窗开着：整层让位。 */
const dialog = ref(false)
/** 换了一步之后说明卡量过尺寸没有——没量过之前先不露面，免得闪一下错位。 */
const measured = ref(false)
const nudging = ref(false)
const cardEl = ref<HTMLElement | null>(null)
const primary = ref<InstanceType<typeof AppButton> | null>(null)
const cardSize = reactive({ w: 320, h: 200 })

const showing = computed(() => tour.active && !tour.paused && !dialog.value)
const wanted = computed(() => (step.value && !tour.menu ? targetsOf(step.value) : []))
const spot = computed(() => wanted.value.length > 0 && located.value && holes.value.length > 0)
/** 圈住的地方点不点得动。 */
const open = computed(() => !!step.value && (step.value.interactive === true || !!step.value.go))
const mask = computed(() => maskPath(viewport, spot.value ? holes.value : []))
const cardAt = computed(() =>
  placeCard(spot.value ? unionOf(holes.value) : null, cardSize, viewport, step.value?.placement),
)
/** 说明卡露不露面：目录与开场白直接露；圈按钮的那些要等圈到了（或者认输了）再露。 */
const cardReady = computed(
  () => measured.value && (wanted.value.length === 0 || spot.value || lost.value),
)

/** `go` 那一步要去的页面，人已经站在上面了（多半是按「上一步」退回来的）。 */
const already = computed(() => !!step.value?.go && route.name === step.value.go)
/** 没能跳到这一步所在的页面（路由守卫拦了，例如当前页有没保存的改动）。 */
const stuck = computed(() => lost.value && !!step.value?.route && route.name !== step.value.route)

const hint = computed(() => {
  const s = step.value
  if (!s || lost.value) return ''
  if (gated.value) return '进了项目，引导会自动接着走。'
  if (s.go) {
    return already.value
      ? '你已经在这一页了，直接按「下一步」。'
      : '在圈住的地方照着做，或者直接按「下一步」。'
  }
  return s.interactive ? '圈住的地方现在可以直接操作。' : ''
})

const nextLabel = computed(() => {
  if (tour.isFirst) return '开始'
  if (tour.isLast) return '完成'
  return tour.index >= tour.steps.length - 1 ? '下一节' : '下一步'
})

let frame = 0
let token = 0
let enteredAt = 0
let revealed = false
let navigating = false
let undo: (() => void) | null = null
/** 已经站到这一步所在的页面上了。之后路由再变，就是人自己走开的。 */
let armedFor = ''

function find(id: string): Element | null {
  return document.querySelector(`[data-tour="${id}"]`)
}

function rectOf(el: Element): Rect {
  const b = el.getBoundingClientRect()
  return { x: b.left, y: b.top, w: b.width, h: b.height }
}

/**
 * 把目标滚进它所在的滚动容器里。
 *
 * 不用 `scrollIntoView`：它会把 `overflow: hidden` 的外层也一起滚（整个工作台骨架就是
 * 这种容器），界面会被顶歪。这里只动 `overflow: auto / scroll` 的祖先。
 */
function reveal(el: Element): void {
  const EDGE = 12
  for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
    const style = getComputedStyle(box)
    const frameOf = box.getBoundingClientRect()
    const r = el.getBoundingClientRect()
    if (/auto|scroll/.test(style.overflowY) && box.scrollHeight > box.clientHeight + 1) {
      if (r.top < frameOf.top + EDGE || r.bottom > frameOf.bottom - EDGE) {
        // 放得下就摆到中间，放不下就对齐顶边
        box.scrollTop +=
          r.height <= frameOf.height - EDGE * 2
            ? r.top + r.height / 2 - (frameOf.top + frameOf.height / 2)
            : r.top - frameOf.top - EDGE
      }
    }
    if (/auto|scroll/.test(style.overflowX) && box.scrollWidth > box.clientWidth + 1) {
      if (r.left < frameOf.left + EDGE || r.right > frameOf.right - EDGE) {
        box.scrollLeft +=
          r.width <= frameOf.width - EDGE * 2
            ? r.left + r.width / 2 - (frameOf.left + frameOf.width / 2)
            : r.left - frameOf.left - EDGE
      }
    }
  }
}

/** 每帧一次：量视口、量说明卡、找到要圈的元素并把圈往它那儿挪。 */
function measure(): void {
  viewport.w = window.innerWidth
  viewport.h = window.innerHeight
  dialog.value = document.querySelector(DIALOG) !== null
  const card = cardEl.value
  if (card) {
    cardSize.w = card.offsetWidth
    cardSize.h = card.offsetHeight
    measured.value = true
  }
  const ids = wanted.value
  if (!ids.length) {
    located.value = false
    lost.value = false
    return
  }
  const els = ids.map(find).filter((el): el is Element => el !== null)
  if (els.length && !revealed && !dialog.value) {
    revealed = true
    const first = els[0]
    if (first) reveal(first)
  }
  const rects = els
    .map(rectOf)
    .filter((r) => onScreen(r, viewport))
    .map((r) => ringOf(r, viewport))
  if (!rects.length) {
    located.value = false
    if (!navigating && performance.now() - enteredAt > LOST_AFTER) lost.value = true
    return
  }
  lost.value = false
  const from = holes.value
  // 上一步的圈还在屏幕上、数目也对得上，就滑过去；否则直接落位
  const glide = !calm && located.value && from.length === rects.length
  const to = glide ? rects.map((r, i) => approach(from[i] ?? r, r)) : rects
  located.value = true
  if (to.length !== from.length || to.some((r, i) => !sameRect(r, from[i] ?? r))) holes.value = to
}

function tick(): void {
  measure()
  frame = requestAnimationFrame(tick)
}

watch(
  () => tour.active && !tour.paused,
  (on) => {
    if (on && !frame) frame = requestAnimationFrame(tick)
    if (!on && frame) {
      cancelAnimationFrame(frame)
      frame = 0
      dialog.value = false
    }
  },
  { immediate: true },
)

/** 进这一步之前先把哪一栏打开；返回「恢复原样」，原本就开着的返回 null（不替用户关掉）。 */
const PREPARE: Record<NonNullable<TourStep['prepare']>, () => (() => void) | null> = {
  director: () => {
    if (shell.directorOpen) return null
    shell.showDirector()
    return () => shell.closeDirector()
  },
  console: () => {
    if (consolePanel.open && consolePanel.tab === 'jobs') return null
    const was = { open: consolePanel.open, tab: consolePanel.tab }
    consolePanel.show('jobs')
    return () => {
      if (was.open) consolePanel.tab = was.tab
      else consolePanel.close()
    }
  },
}

/** 项目内的页面要带上 pid；应用级的（项目列表、设置）直接去。 */
function locate(name: string): RouteLocationRaw | null {
  if (featureByRoute(name)?.scope !== 'project') return { name }
  return openPid.value ? { name, params: { pid: openPid.value } } : null
}

const sleep = (ms: number): Promise<void> => new Promise((done) => window.setTimeout(done, ms))

/**
 * 进一步：恢复上一步动过的栏、打开这一步要的栏、不在那一页就跳过去。
 *
 * 跳转会重试两次：项目刚打开的那一下，项目页自己也在往概览页跳，两次 `push` 撞在一起时
 * 后发的那个赢——等一拍再跳一次就过去了。三次都没过去多半是路由守卫拦的，交给 `stuck` 说。
 */
async function enter(key: string): Promise<void> {
  const mine = ++token
  undo?.()
  undo = null
  armedFor = ''
  navigating = false
  lost.value = false
  measured.value = false
  revealed = false
  enteredAt = performance.now()
  const s = step.value
  if (!key || !s) return
  if (s.prepare) undo = PREPARE[s.prepare]()
  if (!s.route) return
  navigating = true
  try {
    for (let attempt = 0; attempt < 3 && route.name !== s.route; attempt++) {
      const to = locate(s.route)
      if (!to) break
      await router.push(to).catch(() => undefined)
      if (mine !== token) return
      if (route.name !== s.route) await sleep(200)
      if (mine !== token) return
    }
  } finally {
    if (mine === token) {
      navigating = false
      enteredAt = performance.now()
    }
  }
  if (route.name === s.route) armedFor = key
}

watch(stepKey, (key) => void enter(key), { immediate: true })

watch(
  () => route.name,
  (name) => {
    const s = step.value
    const key = stepKey.value
    if (!s || !key) return
    // 点了圈住的导航，走到了这一步要去的那一页
    if (s.go && name === s.go) {
      tour.next()
      return
    }
    // 人自己走开了：不追，收成小条
    if (armedFor === key && s.route && name !== s.route) tour.pause()
  },
)

/** 换了一步（或者从暂停、弹窗里回来）：焦点落到「下一步」上，键盘能直接接着按。 */
watch([stepKey, showing], async () => {
  if (!showing.value) return
  await nextTick()
  const el = primary.value?.$el as HTMLElement | undefined
  el?.focus({ preventScroll: true })
})

function retry(): void {
  void enter(stepKey.value)
}

/** 点在暗场上：按不动，但让说明卡动一下，告诉人「该看这里」。 */
function nudge(): void {
  nudging.value = false
  void nextTick(() => (nudging.value = true))
}

function onKey(e: KeyboardEvent): void {
  if (!showing.value) return
  if (e.key === 'Escape') {
    // Esc 是「让开」而不是「退出」：目录收起，步骤收成小条
    if (tour.menu) tour.closeMenu()
    else tour.pause()
    return
  }
  if (tour.menu || e.ctrlKey || e.metaKey || e.altKey) return
  const at = e.target as HTMLElement | null
  if (at && (at.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName))) return
  if (e.key === 'ArrowRight' && !gated.value) {
    e.preventDefault()
    tour.next()
  } else if (e.key === 'ArrowLeft' && !tour.isFirst) {
    e.preventDefault()
    tour.prev()
  }
}

onMounted(() => window.addEventListener('keydown', onKey))

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  if (frame) cancelAnimationFrame(frame)
  token += 1
  undo?.()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="showing" data-tour-ui class="tour-layer">
      <svg class="tour-svg" :width="viewport.w" :height="viewport.h" aria-hidden="true">
        <path class="tour-dim" :d="mask" fill-rule="evenodd" @pointerdown="nudge()" />
        <template v-if="spot">
          <g v-for="(hole, i) in holes" :key="i">
            <!-- 这一步没放行：洞上再盖一块透明的，看得见点不动 -->
            <path v-if="!open" class="tour-cover" :d="roundedRect(hole)" @pointerdown="nudge()" />
            <path class="tour-glow" :d="roundedRect(hole)" />
            <path class="tour-ring" :d="roundedRect(hole)" />
          </g>
        </template>
      </svg>

      <section
        ref="cardEl"
        class="tour-card border-accent/50 bg-base-1 absolute w-80 max-w-[calc(100vw-16px)] rounded-md border shadow-2xl"
        :class="{ 'tour-card-hidden': !cardReady, 'tour-nudge': nudging }"
        :style="{ left: `${cardAt.x}px`, top: `${cardAt.y}px` }"
        role="region"
        aria-label="新手引导"
        aria-live="polite"
        @animationend="nudging = false"
      >
        <header class="border-line-1 flex h-row items-center gap-1.5 border-b pr-1.5 pl-2.5">
          <GraduationCap :size="12" class="text-accent shrink-0" />
          <span class="text-fg-2 min-w-0 flex-1 truncate text-2xs">
            <template v-if="tour.menu">新手引导 · 目录</template>
            <template v-else>
              第 {{ tour.chapterIndex + 1 }} / {{ tour.chapters.length }} 节 ·
              {{ tour.chapter?.title }}
            </template>
          </span>
          <button
            v-if="!tour.menu"
            type="button"
            class="tour-icon"
            title="目录：直接挑一节看"
            @click="tour.openMenu()"
          >
            <List :size="12" />
          </button>
          <button
            v-if="!tour.menu"
            type="button"
            class="tour-icon"
            title="先自己试试：引导收到右下角，位置留着（Esc）"
            @click="tour.pause()"
          >
            <Pause :size="12" />
          </button>
          <button
            type="button"
            class="tour-icon"
            title="退出引导。以后想再看，点标题栏的「引导」"
            @click="tour.exit()"
          >
            <X :size="12" />
          </button>
        </header>

        <!-- 目录：挑一节。走完过的打勾，正看到一半的那一节接着上次那一步 -->
        <template v-if="tour.menu">
          <ul class="max-h-[60vh] overflow-auto py-1">
            <li v-for="(c, i) in tour.chapters" :key="c.id">
              <button
                type="button"
                class="hover:bg-base-2 flex w-full items-start gap-2 px-3 py-1.5 text-left"
                @click="tour.goChapter(c.id)"
              >
                <span
                  class="mt-px flex size-4 shrink-0 items-center justify-center rounded-full border text-2xs"
                  :class="
                    tour.done.includes(c.id)
                      ? 'border-st-done/40 text-st-done bg-st-done/10'
                      : c.id === tour.chapter?.id
                        ? 'border-accent/60 text-accent bg-accent-dim'
                        : 'border-line-2 text-fg-3'
                  "
                >
                  <Check v-if="tour.done.includes(c.id)" :size="9" />
                  <template v-else>{{ i + 1 }}</template>
                </span>
                <span class="min-w-0 flex-1">
                  <span class="text-fg-1 block text-xs">
                    {{ c.title }}
                    <span
                      v-if="c.id === tour.chapter?.id && !tour.isFirst"
                      class="text-accent text-2xs"
                    >
                      · 上次看到第 {{ tour.index + 1 }} 步
                    </span>
                  </span>
                  <span class="text-fg-3 block text-2xs">
                    {{ c.summary }} · {{ c.steps.length }} 步
                  </span>
                </span>
              </button>
            </li>
          </ul>
          <footer class="border-line-1 flex items-center gap-1.5 border-t px-2.5 py-2">
            <AppButton size="sm" variant="ghost" @click="tour.restart()">从头走一遍</AppButton>
            <span class="flex-1" />
            <AppButton v-if="!tour.fromIdle" ref="primary" size="sm" @click="tour.closeMenu()">
              回到刚才那一步
            </AppButton>
          </footer>
        </template>

        <!-- 一步：标题 + 正文 + 该做什么 -->
        <template v-else-if="step">
          <div class="px-3 py-2.5">
            <h2 class="text-fg-1 text-sm font-medium">{{ step.title }}</h2>
            <p
              v-for="line in step.body"
              :key="line"
              class="text-fg-2 mt-1.5 text-xs leading-relaxed"
            >
              {{ line }}
            </p>
            <p v-if="hint" class="text-accent-hi mt-2 flex items-start gap-1.5 text-xs">
              <MousePointerClick :size="12" class="mt-0.5 shrink-0" />{{ hint }}
            </p>
            <!-- 圈不出来不装没事：说清为什么，并且「下一步」照样能按 -->
            <div v-if="lost" class="text-st-review mt-2 text-2xs leading-relaxed">
              <template v-if="stuck">
                没能跳到这一步所在的页面——多半是当前页面有改了没保存的内容拦住了跳转。处理完再试。
              </template>
              <template v-else>
                这一步要圈的地方现在不在屏幕上：页面还没加载完，或者当前状态下它没有显示。
              </template>
              <button type="button" class="text-accent ml-1 underline" @click="retry()">
                再试一次
              </button>
            </div>
          </div>
          <footer class="border-line-1 flex items-center gap-1.5 border-t px-2.5 py-2">
            <template v-if="gated">
              <span class="flex-1" />
              <AppButton ref="primary" size="sm" variant="ghost" @click="tour.openMenu()">
                先看别的章节
              </AppButton>
            </template>
            <template v-else>
              <!-- 这一节走到第几步 -->
              <span class="flex min-w-0 flex-1 items-center gap-1" aria-hidden="true">
                <span
                  v-for="(s, i) in tour.steps"
                  :key="s.id"
                  class="size-1.5 rounded-full"
                  :class="
                    i === tour.index ? 'bg-accent' : i < tour.index ? 'bg-accent/40' : 'bg-line-2'
                  "
                />
              </span>
              <AppButton v-if="tour.isFirst" size="sm" variant="ghost" @click="tour.exit()">
                以后再说
              </AppButton>
              <AppButton v-else size="sm" variant="ghost" @click="tour.prev()">
                <ArrowLeft :size="10" />上一步
              </AppButton>
              <AppButton ref="primary" size="sm" variant="primary" @click="tour.next()">
                <Check v-if="tour.isLast" :size="10" />{{ nextLabel
                }}<ArrowRight v-if="!tour.isLast" :size="10" />
              </AppButton>
            </template>
          </footer>
        </template>
      </section>
    </div>

    <!-- 暂停：收成右下角一个小条，界面整个让出来 -->
    <div
      v-else-if="tour.active && tour.paused"
      data-tour-ui
      class="tour-chip border-accent/50 bg-base-1 fixed right-3 bottom-9 flex items-center gap-2 rounded-md border py-1.5 pr-1.5 pl-2.5 shadow-2xl"
      role="status"
      @pointerdown.stop
    >
      <GraduationCap :size="12" class="text-accent shrink-0" />
      <span class="text-fg-2 text-2xs">
        引导已暂停 · {{ tour.chapter?.title }}（{{ tour.index + 1 }} / {{ tour.steps.length }}）
      </span>
      <AppButton size="sm" variant="primary" @click="tour.resume()">
        <Play :size="10" />继续
      </AppButton>
      <button type="button" class="tour-icon" title="退出引导" @click="tour.exit()">
        <X :size="12" />
      </button>
    </div>
  </Teleport>
</template>

<style scoped>
/* 整层不吃点击：该挡的由暗场那个 path 挡，该让的（圈里）自然点得穿。
   弹窗开着时 reka-ui 会把 body 设成 pointer-events: none，所以能点的几处都显式写 auto。 */
.tour-layer {
  position: fixed;
  inset: 0;
  z-index: 70;
  pointer-events: none;
}

.tour-svg {
  position: absolute;
  inset: 0;
  display: block;
}

.tour-dim {
  fill: rgb(6 8 10 / 0.62);
  pointer-events: auto;
}

.tour-cover {
  fill: transparent;
  pointer-events: all;
}

.tour-ring,
.tour-glow {
  fill: none;
  stroke: var(--color-accent);
  pointer-events: none;
}

.tour-ring {
  stroke-width: 2;
}

/* 外面那一圈呼吸的光：一眼找到圈在哪 */
.tour-glow {
  stroke-width: 7;
  opacity: 0.3;
  animation: tour-pulse 1.6s ease-in-out infinite;
}

.tour-card {
  pointer-events: auto;
}

/* 还没量过尺寸 / 还没圈到：占着位置但不露面（要量它，所以不能 display: none） */
.tour-card-hidden {
  visibility: hidden;
  pointer-events: none;
}

.tour-nudge {
  animation: tour-nudge 0.28s ease-out;
}

.tour-chip {
  z-index: 70;
  pointer-events: auto;
}

.tour-icon {
  display: flex;
  height: 1.25rem;
  width: 1.25rem;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  color: var(--color-fg-3);
}

.tour-icon:hover {
  background: var(--color-base-3);
  color: var(--color-fg-1);
}

@keyframes tour-pulse {
  0%,
  100% {
    opacity: 0.12;
  }
  50% {
    opacity: 0.42;
  }
}

@keyframes tour-nudge {
  0% {
    transform: scale(1);
  }
  40% {
    transform: scale(1.03);
  }
  100% {
    transform: scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .tour-glow,
  .tour-nudge {
    animation: none;
  }
}
</style>
