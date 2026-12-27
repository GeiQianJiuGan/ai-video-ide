<script setup lang="ts">
/**
 * 左侧 Activity Bar：全局导航。
 *
 * **两级互斥**，段的存在由「有没有打开工程」决定，两段绝不同时出现：
 *   没打开工程 —— 只有 scope: app 的项目管理 / 素材库。这是应用的起始状态；
 *   打开工程后 —— 顶上一个「← 项目列表」，下面全是按创作流程分组的项目内功能。
 *     项目管理与素材库此刻**消失**：它们不属于这个工程，混在同一条栏里会让
 *     「点一下就掉出工程」变成随时可能踩到的地雷。
 *
 * 「有没有打开工程」看的是 `proj.current`，**不是当前 URL 里有没有 pid**。设置页
 * （`/settings`）这类应用级路由上没有 pid，可工程明明还开着——按 URL 判断的话
 * 那两个应用级入口就会在设置页上重新冒出来，点一下直接掉出工程。所以两段的
 * 开关统一由 `openPid`（URL 的 pid → 退回 store 里的当前工程）决定，项目内功能
 * 在设置页照样列出并带上这个 pid，设置页不是单向门。
 *
 * 退出工程只有一个入口，就是顶上那一条。它做的事是「离开这个工作区」而不是
 * 「关掉后端的工程」：队列继续在后台跑（这也是控制台常驻的理由），回来时
 * 从最近列表点进去就接着用，不会打断正在生成的镜头。
 *
 * 人在应用级页面上（设置、或从某个对话框跳去素材库）时顶上还多一条「返回工程」：
 * 它带着工程名，把人送回离开前那一层，而不用在下面的分组里自己找概览。
 *
 * 没打开工程时不画一排灰锁：那些功能此刻根本没有对象可操作，画出来只是噪音。
 * 每项 hover 出现全名与作用，未启用的功能带锁标记。
 */
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Lock, Settings } from '@lucide/vue'
import {
  APP_NAV_FEATURES,
  GROUPS,
  NAV_LABEL,
  PROJECT_NAV_FEATURES,
  type Feature,
} from '@/app/features'
import { useProjectStore } from '@/stores/project'
import { useSessionStore } from '@/stores/session'
import { useStoryStore } from '@/stores/story'
import {
  PRODUCTION_MODES,
  loadProductionMode,
  productionModeForRoute,
  saveProductionMode,
  showProductionFeature,
  type ProductionMode,
} from '@/app/productionNavigation'

const route = useRoute()
const router = useRouter()
const proj = useProjectStore()
const session = useSessionStore()
const storyState = useStoryStore()

const routePid = computed(() => (route.params.pid as string | undefined) ?? null)

/**
 * 当前打开的工程。URL 里的 pid 优先（深链接、刷新页面时 store 可能还没补齐），
 * 没有时退到 store——设置页这类应用级路由上没有 pid，但工程还开着。
 */
const openPid = computed(() => routePid.value ?? proj.current?.id ?? null)
const productionMode = ref<ProductionMode>('direct')
const switching = ref(false)
const switchError = ref('')

// A deep link or command-palette jump reveals the menu that owns that page.
// Shared pages preserve the project's last selected menu.
watch(
  [openPid, () => route.name, () => route.query.production],
  ([pid, name, explicit], [previousPid]) => {
    if (!pid) return
    const owner = productionModeForRoute(String(name || ''))
    if (pid !== previousPid) productionMode.value = loadProductionMode(pid)
    if (owner) productionMode.value = owner
    if (!owner && (explicit === 'frames' || explicit === 'direct')) productionMode.value = explicit
    saveProductionMode(pid, productionMode.value)
  },
  { immediate: true },
)

async function switchProductionMode(mode: ProductionMode): Promise<void> {
  const pid = openPid.value
  if (!pid || switching.value || mode === productionMode.value) return
  switching.value = true
  switchError.value = ''
  try {
    const owner = productionModeForRoute(String(route.name || ''))
    if (route.name === 'storyboard' || (owner && owner !== mode)) {
      // Await the current editor's save/leave guard before changing the menu.
      const sid = String(
        route.name === 'shot'
          ? route.params.sid || ''
          : storyState.selectedShotId || route.query.shot || '',
      )
      const failed = await router.push({
        name: 'storyboard',
        params: { pid },
        query: { production: mode, ...(sid ? { shot: sid } : {}) },
      })
      if (failed) return
    }
    productionMode.value = mode
    saveProductionMode(pid, mode)
  } catch (err) {
    switchError.value = err instanceof Error ? err.message : '切换失败，请先保存当前草稿'
  } finally {
    switching.value = false
  }
}

/** 应用级功能只在没打开工程时出现——这就是「两级」的那道界。 */
/**
 * 应用级导航。**照「这位访问者能做什么」筛一遍**（`stores/session.ts`）：预设图是「这台机器
 * 怎么调模型」，线上部署里只有管理员管得了；素材库要 `library` 权限。摆一个点进去就是 403 的
 * 入口，比不摆更糟。本机直连时这几项全为真，导航一个不少。
 */
const appItems = computed<Feature[]>(() =>
  openPid.value
    ? []
    : APP_NAV_FEATURES.filter((f) =>
        f.id === 'presets'
          ? session.can.settings
          : f.id === 'tela'
            ? session.can.tela
            : f.id === 'library'
              ? session.can.library
              : true,
      ),
)

/** 概览固定放在项目列表下方，不参与素材层 / 叙事层分组。 */
const overviewItem = computed<Feature | null>(() => {
  if (!openPid.value) return null
  return PROJECT_NAV_FEATURES.find((feature) => feature.id === 'dashboard') ?? null
})

/** 项目内分组：没打开工程时整段为空，模板里连标题都不画。 */
const grouped = computed<{ title: string; items: Feature[] }[]>(() => {
  if (!openPid.value) return []
  return GROUPS.map((g) => ({
    title: g.title,
    items: PROJECT_NAV_FEATURES.filter(
      (f) =>
        f.id !== 'dashboard' &&
        f.group === g.id &&
        showProductionFeature(f.id, productionMode.value),
    ),
  })).filter((g) => g.items.length > 0)
})

function tip(f: Feature): string {
  if (f.id === 'storyboard')
    return productionMode.value === 'frames'
      ? '制帧分镜 · 共用分镜板，引用制作图片中已采用的帧图生成视频'
      : '直出分镜 · 镜头剧情、视频提示词、生成与版本'
  return `${f.title} · ${f.purpose}${f.ready ? '' : `（${f.milestone} 启用）`}`
}

/**
 * 退出工程。清掉前端持有的「当前工程」，但**不调后端的 close**——
 * 后端 close 会停止 pump 并中断正在跑的生成；这里只改变浏览位置。
 */
function leaveProject(): void {
  proj.leave()
  void router.push({ name: 'projects' })
}
</script>

<template>
  <nav
    data-tour="nav"
    class="bg-base-1 border-line-1 flex w-rail shrink-0 flex-col items-center gap-1 overflow-y-auto border-r py-2"
  >
    <!-- 这一栏里的 `data-tour` 是新手引导圈按钮用的锚点（`features/tour/chapters.ts`），不参与样式与行为 -->
    <!-- 打开工程后：唯一的出口。它替掉了原来那两个应用级菜单 -->
    <button
      v-if="openPid"
      type="button"
      data-tour="nav-exit"
      class="text-fg-3 hover:text-fg-1 hover:bg-base-2 flex w-12 shrink-0 flex-col items-center gap-1 rounded-md py-1.5 transition-colors"
      :title="`返回项目列表 · 离开这个工程的工作区（已入队的生成任务继续在后台跑，回来时接着看）${proj.current ? ` · 当前：${proj.current.name}` : ''}`"
      @click="leaveProject()"
    >
      <ArrowLeft :size="17" :stroke-width="1.65" />
      <span class="w-full truncate text-center text-[10px] leading-none">项目列表</span>
    </button>

    <!-- 概览是工程入口，固定在项目列表之下、所有创作层级之上。 -->
    <RouterLink
      v-if="overviewItem"
      :to="{ name: overviewItem.route, params: { pid: openPid } }"
      :data-tour="`nav-${overviewItem.id}`"
      class="text-fg-3 hover:text-fg-1 hover:bg-base-2 relative flex w-12 shrink-0 flex-col items-center gap-1 rounded-md py-1.5 transition-colors"
      exact-active-class="bg-accent-dim/70 text-accent font-medium before:bg-accent before:absolute before:top-1/2 before:-left-1.5 before:h-4 before:w-0.5 before:-translate-y-1/2 before:rounded-full"
      :title="tip(overviewItem)"
    >
      <component :is="overviewItem.icon" :size="17" :stroke-width="1.65" />
      <span class="w-full truncate text-center text-[10px] leading-none">
        {{ NAV_LABEL[overviewItem.id] ?? overviewItem.title }}
      </span>
    </RouterLink>

    <div
      v-if="openPid"
      data-tour="nav-mode"
      class="border-line-1 bg-base-2/60 my-1 flex w-12 shrink-0 flex-col gap-0.5 rounded-md border p-0.5"
      role="group"
      aria-label="制作方式"
    >
      <span class="text-fg-4 py-0.5 text-center text-[9px] leading-none">模式</span>
      <button
        v-for="mode in PRODUCTION_MODES"
        :key="mode.id"
        type="button"
        class="rounded-sm px-1 py-1 text-[10px] leading-none font-medium transition-colors"
        :class="
          productionMode === mode.id
            ? 'bg-accent-dim text-accent shadow-xs'
            : 'text-fg-3 hover:bg-base-3/60 hover:text-fg-1'
        "
        :aria-label="mode.label"
        :aria-pressed="productionMode === mode.id"
        :disabled="switching"
        :title="`${mode.label} · ${mode.description}`"
        @click="switchProductionMode(mode.id)"
      >
        {{ mode.short }}
      </button>
      <span
        v-if="switchError"
        role="alert"
        class="text-st-failed text-center text-[8px]"
        :title="switchError"
        >切换失败</span
      >
    </div>

    <!-- 没打开工程时才有应用级功能：项目管理 / 素材库 -->
    <RouterLink
      v-for="f in appItems"
      :key="f.id"
      :to="{ name: f.route }"
      :data-tour="`nav-${f.id}`"
      class="text-fg-3 hover:text-fg-1 hover:bg-base-2 relative flex w-12 shrink-0 flex-col items-center gap-1 rounded-md py-1.5 transition-colors"
      active-class="bg-accent-dim/70 text-accent font-medium before:bg-accent before:absolute before:top-1/2 before:-left-1.5 before:h-4 before:w-0.5 before:-translate-y-1/2 before:rounded-full"
      :title="tip(f)"
    >
      <component :is="f.icon" :size="17" :stroke-width="1.65" />
      <span class="w-full truncate text-center text-[10px] leading-none">
        {{ NAV_LABEL[f.id] ?? f.title }}
      </span>
      <Lock v-if="!f.ready" :size="9" class="text-fg-4 absolute top-1 right-1" />
    </RouterLink>

    <template v-for="group in grouped" :key="group.title">
      <div class="mt-2 mb-0.5 flex w-full flex-col items-center">
        <span class="text-fg-4 text-[9px] leading-none font-medium tracking-wider">
          {{ group.title }}
        </span>
        <div class="bg-line-1 mt-1.5 h-px w-7" />
      </div>

      <RouterLink
        v-for="f in group.items"
        :key="f.id"
        :to="{ name: f.route, params: { pid: openPid } }"
        :data-tour="`nav-${f.id}`"
        class="text-fg-3 hover:text-fg-1 hover:bg-base-2 relative flex w-12 shrink-0 flex-col items-center gap-1 rounded-md py-1.5 transition-colors"
        exact-active-class="bg-accent-dim/70 text-accent font-medium before:bg-accent before:absolute before:top-1/2 before:-left-1.5 before:h-4 before:w-0.5 before:-translate-y-1/2 before:rounded-full"
        :title="tip(f)"
      >
        <component :is="f.icon" :size="17" :stroke-width="1.65" />
        <span class="w-full truncate text-center text-[10px] leading-none">
          {{
            f.id === 'storyboard'
              ? productionMode === 'frames'
                ? '制帧分镜'
                : '直出分镜'
              : (NAV_LABEL[f.id] ?? f.title)
          }}
        </span>
        <Lock v-if="!f.ready" :size="9" class="text-fg-4 absolute top-1 right-1" />
      </RouterLink>
    </template>

    <!-- 应用级设置是「这台机器怎么用」：线上部署里只有管理员改得了，别的访问者不摆这个入口 -->
    <RouterLink
      v-if="session.can.settings"
      to="/settings"
      data-tour="nav-settings"
      class="text-fg-3 hover:text-fg-1 hover:bg-base-2 relative mt-auto flex w-12 shrink-0 flex-col items-center gap-1 rounded-md py-1.5 transition-colors"
      active-class="bg-accent-dim/70 text-accent font-medium before:bg-accent before:absolute before:top-1/2 before:-left-1.5 before:h-4 before:w-0.5 before:-translate-y-1/2 before:rounded-full"
      title="设置 · 应用级配置、外部依赖状态与实时事件（不会退出当前工程）"
    >
      <Settings :size="17" :stroke-width="1.65" />
      <span class="text-[10px] leading-none">设置</span>
    </RouterLink>
  </nav>
</template>
