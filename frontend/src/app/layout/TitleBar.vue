<script setup lang="ts">
/**
 * 顶部标题栏：应用身份 + 当前位置面包屑 + 全局动作（AI 导演 / 导出工程包 / 引导 / 命令面板）。
 *
 * 这是「应用感」的锚点：任何时候都能看出自己在哪个项目、哪个功能里。
 *
 * 右边那几颗按钮是**跨页的动作**，所以只能长在这里：
 *   - AI 导演是右侧停靠栏（`DirectorDock`），跟着人从剧本走到流程图都不消失；
 *   - 导出工程包以前只长在项目管理页上，而打开工程之后应用级导航整排消失（两级互斥），
 *     于是「打开了工程却导不出这个工程」——它必须在工程内也有入口。
 * 两个开合状态都在 `stores/shell.ts` 里，弹窗与停靠栏本体挂在 `WorkbenchLayout` 上。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { Bot, ChevronRight, Command, Film, GraduationCap, LogOut, PackagePlus } from '@lucide/vue'
import { featureByRoute } from '@/app/features'
import { useDirectorStore } from '@/stores/director'
import { useProjectStore } from '@/stores/project'
import { useSessionStore } from '@/stores/session'
import { useShellStore } from '@/stores/shell'
import { useTourStore } from '@/stores/tour'

const props = defineProps<{ projectId: string | null }>()
const emit = defineEmits<{ openPalette: [] }>()

const route = useRoute()
const proj = useProjectStore()
const shell = useShellStore()
const session = useSessionStore()
const director = useDirectorStore()
const tour = useTourStore()

/**
 * 「引导」那颗按钮。没开着时落在目录上（先挑看哪一节）；暂停着就接着走；正开着时点它
 * 是收起来——引导圈着别处时这颗按钮在暗场后面点不到，能点到它的只有键盘。
 */
function toggleTour(): void {
  if (!tour.active) tour.openMenu()
  else if (tour.paused) tour.resume()
  else tour.pause()
}

function requestLogout(): void {
  window.dispatchEvent(new CustomEvent('aivs:logout'))
}

/**
 * AI 导演那颗按钮的 tooltip。有一轮在后台跑时改口：停靠栏收起来之后，这颗按钮是唯一
 * 还看得出「它在干活」的地方——长任务一跑几十分钟，不该要求那一栏一直开着。
 */
const directorTitle = computed(() => {
  const run = director.run
  if (!director.streaming || !run)
    return '右侧 AI 导演：跟它说一句话，它提一份可逐条审阅的提案（按下采用之前库里什么都不会变）。这一栏跟着你换页，不会关掉'
  const where = run.rounds ? `第 ${run.rounds} 轮` : '刚开始'
  return `AI 导演有一轮正在后台运行（${where} · 已产出 ${run.ops} 条提案）。点开看进度；收起这一栏、换页面都不会打断它`
})
const feature = computed(() => featureByRoute(route.name as string | undefined))

const place = computed(() => {
  if (feature.value) return feature.value.title
  if (route.name === 'settings') return '设置'
  return '工作台'
})

/**
 * 项目段只在项目内页面显示。
 * 站在项目管理页 / 素材库 / 设置里说「未打开项目 ›」是噪音——
 * 那些页面本来就不需要工程。
 */
const showProject = computed(() => feature.value?.scope !== 'app' && route.name !== 'settings')

/** 面包屑上显示的是人看得懂的项目名；工程还没加载出来时退回 pid。 */
const projectLabel = computed(() => {
  if (!props.projectId) return '未打开项目'
  if (proj.current?.id === props.projectId) return proj.current.name
  return props.projectId
})

/** 悬停能看到工程在磁盘上的位置——「这是哪个项目」不能只靠名字猜。 */
const projectTitle = computed(() =>
  proj.current?.id === props.projectId ? proj.current.dir : '未打开任何工程',
)
</script>

<template>
  <header
    class="bg-base-1/95 border-line-1 flex h-10 shrink-0 items-center gap-2.5 border-b px-3 text-xs shadow-[inset_0_-1px_0_rgba(0,0,0,0.25)]"
  >
    <span class="flex shrink-0 items-center gap-2 font-semibold tracking-tight">
      <span
        class="border-accent/35 bg-accent/14 text-accent flex size-6 items-center justify-center rounded-sm border"
      >
        <Film :size="13" :stroke-width="1.9" />
      </span>
      <span class="text-fg-1">AI Video Studio</span>
    </span>

    <span class="bg-line-1 h-4 w-px shrink-0" />

    <nav class="flex min-w-0 items-center gap-1.5" data-tour="title-place">
      <template v-if="showProject">
        <span
          class="text-fg-3 truncate rounded-xs px-1.5 py-0.5 text-xs"
          :class="!projectId && 'text-fg-4'"
          :title="projectTitle"
        >
          {{ projectLabel }}
        </span>
        <ChevronRight :size="13" class="text-fg-4 shrink-0" />
      </template>
      <span
        class="border-line-1/80 bg-base-2/80 text-fg-1 truncate rounded-xs border px-2 py-0.5 text-xs font-medium"
      >
        {{ place }}
      </span>
    </nav>

    <div class="ml-auto flex shrink-0 items-center gap-1.5">
      <!-- 工程内才有对象可谈 / 可导：没打开工程时这两颗按钮不画，而不是画成灰的 -->
      <template v-if="projectId">
        <button
          type="button"
          data-tour="title-director"
          class="flex h-7 items-center gap-1.5 rounded-sm border px-2.5 text-xs font-medium transition-all duration-150"
          :class="
            shell.directorOpen
              ? 'border-accent/45 bg-accent/14 text-accent-hi'
              : 'border-line-1 bg-base-2/70 text-fg-2 hover:border-line-2 hover:bg-base-3 hover:text-fg-1'
          "
          :title="directorTitle"
          @click="shell.toggleDirector()"
        >
          <Bot :size="13" />AI 导演
          <!-- 有一轮在后台跑：停靠栏收着也看得出它在干活 -->
          <span
            v-if="director.streaming"
            class="bg-accent inline-block size-1.5 animate-pulse rounded-full"
            role="status"
            aria-label="AI 导演正在后台运行"
          />
          <kbd class="text-fg-4 hidden font-mono sm:inline-flex">Ctrl I</kbd>
        </button>
        <!-- 导出工程包在权限表里是管理员的事（它能把整个工程带走）：没这个权限就不摆 -->
        <button
          v-if="session.can.host_paths"
          type="button"
          class="border-line-1 bg-base-2/70 text-fg-2 hover:border-line-2 hover:bg-base-3 hover:text-fg-1 flex h-7 items-center gap-1.5 rounded-sm border px-2.5 text-xs transition-all duration-150"
          title="把当前工程导出成一个 .aivspkg 包（先出账单再动手）。密钥与服务地址一律不进包"
          @click="shell.openExport()"
        >
          <PackagePlus :size="13" />导出工程
        </button>
      </template>
      <!--
        新手引导的常驻入口：圈出按钮一步步带着点（`features/tour/TourOverlay.vue`）。
        它对每一位访问者都在——线上的受限访问者进不了设置页，这里是他唯一找得到引导的地方。
      -->
      <button
        type="button"
        data-tour="title-tour"
        class="flex h-7 items-center gap-1.5 rounded-sm border px-2.5 text-xs transition-all duration-150"
        :class="
          tour.active
            ? 'border-accent/45 bg-accent/14 text-accent-hi'
            : 'border-line-1 bg-base-2/70 text-fg-2 hover:border-line-2 hover:bg-base-3 hover:text-fg-1'
        "
        :title="
          tour.active
            ? tour.paused
              ? '引导暂停着，点一下接着走'
              : '引导正开着，点一下先收起来'
            : '新手引导：把按钮圈出来，一步一步带你用。可以从目录里直接挑一节'
        "
        @click="toggleTour()"
      >
        <GraduationCap :size="13" />引导
      </button>
      <button
        type="button"
        data-tour="title-palette"
        class="border-line-1 bg-base-2/70 text-fg-2 hover:border-line-2 hover:bg-base-3 hover:text-fg-1 flex h-7 items-center gap-1.5 rounded-sm border px-2.5 text-xs transition-all duration-150"
        title="打开命令面板，搜索并跳转到任意功能"
        @click="emit('openPalette')"
      >
        <Command :size="12" />搜索功能
        <kbd class="text-fg-4 hidden font-mono sm:inline-flex">Ctrl K</kbd>
      </button>
      <button
        v-if="session.online"
        type="button"
        class="border-line-1 bg-base-2/50 text-fg-3 hover:border-st-failed/35 hover:bg-st-failed/10 hover:text-st-failed flex h-7 items-center gap-1 rounded-sm border px-2 text-2xs transition-all duration-150"
        title="结束当前访问会话"
        @click="requestLogout()"
      >
        <LogOut :size="12" />退出
      </button>
    </div>
  </header>
</template>
