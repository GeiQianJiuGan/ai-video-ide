<script setup lang="ts">
/**
 * 起始页：项目的新建 / 打开 / 最近列表。
 *
 * 一个项目 = 磁盘上一个自包含目录。这里的三条硬要求：
 *   1. 目录用后端提供的目录浏览器选（浏览器拿不到绝对路径），也允许手输兜底；
 *   2. 失败必须看得见：结构化错误连 suggestions 一起画出来，绝不静默；
 *   3. 最近列表里目录不在了的条目不隐藏，标成「目录不存在」并给「忘记」动作。
 *
 * 版式上刻意把「填什么」搬进弹窗、页面只留「有什么」：
 * 新建 / 打开都是一次性动作，常驻两张表单会把每次进来都要看的最近列表挤到下面去。
 * 环境自检也不在这里长驻——底部状态条一直在显示后端与依赖状态，这里只在
 * 后端没连上时留一条挡路的提示，因为那时候新建和打开都做不了。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  FolderOpen,
  FolderPlus,
  FolderSearch,
  GraduationCap,
  PackageOpen,
  RefreshCw,
  Trash2,
} from '@lucide/vue'
import AppPanel from '@/shared/ui/AppPanel.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppDialog from '@/shared/ui/AppDialog.vue'
import EmptyState from '@/shared/ui/EmptyState.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import DirPicker from '@/shared/ui/DirPicker.vue'
import ImportProjectDialog from '@/features/packages/ImportProjectDialog.vue'
import DemoProjectDialog from '@/features/onboarding/DemoProjectDialog.vue'
import type { DurationUnit, Project } from '@/shared/api/projects'
import { useProjectStore } from '@/stores/project'
import { useSessionStore } from '@/stores/session'
import { useSystemStore } from '@/stores/system'

const sys = useSystemStore()
const proj = useProjectStore()
const session = useSessionStore()
const router = useRouter()
const connected = computed(() => sys.health !== null)

/** 弹窗开关。两个动作互斥，同时开两张表单没有意义。 */
const creating = ref(false)
const customLocation = ref(false)
const opening = ref(false)

/**
 * 跨机搬迁：这一页只留「导入」。
 *
 * **导出不在这里**——导出的是「某一个工程」的库与素材，而这一页上根本没有打开的工程，
 * 以前那颗按钮指的是「上次打开的那个」，disabled 与否全靠 `proj.current` 碰运气。
 * 打开工程之后标题栏、命令面板、概览页三处都有「导出工程」（同一个弹窗，挂在
 * `WorkbenchLayout` 上），那才是它该在的地方。
 *
 * 导入相反：它的产物是一个**还不存在的工程**，只能在这一页做。
 */
const importing = ref(false)

/**
 * 演示项目：一份现成的小片子。弹窗自己先出账单（落在哪、会建什么），点了才动手
 * （`features/onboarding/DemoProjectDialog.vue`）。新手引导的「先进一个项目」那一步
 * 圈的就是这一页顶上这排按钮。
 */
const demoing = ref(false)

const form = ref({
  dir: '',
  name: '',
  width: 1920,
  height: 1080,
  fps: 25,
  duration_unit: 'frames' as DurationUnit,
})
const openDir = ref('')

/** 两个路径输入框共用一个目录选择器，picking 记住这次选的是哪一个。 */
const picking = ref<'create' | 'open' | null>(null)
const pickerStart = computed(() =>
  picking.value === 'create' ? form.value.dir : picking.value === 'open' ? openDir.value : '',
)

function browse(target: 'create' | 'open'): void {
  picking.value = target
}

function picked(path: string): void {
  if (picking.value === 'create') form.value.dir = path
  else if (picking.value === 'open') openDir.value = path
  picking.value = null
}

const canCreate = computed(
  () =>
    connected.value &&
    !proj.busy &&
    form.value.name.trim() !== '' &&
    (!customLocation.value || form.value.dir.trim() !== ''),
)

/**
 * 错误显示在哪：弹窗开着就显示在弹窗里（就地改路径重试），否则显示在页面上
 * （最近列表里点「打开」失败走这条）。同一条错误只画一次。
 */
const inDialog = computed(() => creating.value || opening.value || demoing.value)
const pageError = computed(() => (inDialog.value ? null : proj.lastError))

async function enter(pid: string): Promise<void> {
  await router.push({ name: 'dashboard', params: { pid } })
}

async function create(): Promise<void> {
  try {
    const project = await proj.create({
      ...form.value,
      dir: customLocation.value ? form.value.dir.trim() : undefined,
      name: form.value.name.trim(),
    })
    creating.value = false
    await enter(project.id)
  } catch {
    // 错误已由 store 记入 lastError，弹窗内的错误面板负责展示；弹窗保持打开好改路径
  }
}

/**
 * 从列表里进一个项目。能碰主机路径的（本机 / 线上管理员）照旧按目录打开；不能的按 id 进——
 * 线上部署里项目是按 id 授权的，访问者手里根本没有目录。
 */
async function openItem(item: { id: string; dir: string }): Promise<void> {
  if (session.can.host_paths && item.dir) return open(item.dir)
  try {
    const project = await proj.openById(item.id)
    await enter(project.id)
  } catch {
    // 错误已由 store 记入 lastError，页面上的错误面板负责展示
  }
}

async function open(dir: string): Promise<void> {
  try {
    const project = await proj.open(dir.trim())
    opening.value = false
    await enter(project.id)
  } catch {
    /* 同上 */
  }
}

/** 打开弹窗前先清掉上一次的失败，否则一进来就看到一条与本次无关的红字。 */
function startCreate(): void {
  proj.clearError()
  customLocation.value = false
  form.value.dir = ''
  creating.value = true
}

function startOpen(): void {
  proj.clearError()
  opening.value = true
}

/** 演示项目建好（或打开）了：store 已经持有它，直接进概览页。 */
async function demoed(project: Project): Promise<void> {
  await enter(project.id)
}

/**
 * 包已经还原好了，后端那边这个工程也已经打开。这里再走一次 `open(dir)`：
 * 前端的 store 需要持有那份 Project（`current` + 最近列表），而 open 是幂等的。
 */
async function imported(dir: string): Promise<void> {
  importing.value = false
  await open(dir)
}

function fmtTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

onMounted(() => void proj.refreshRecent())
</script>

<template>
  <div class="min-h-0 flex-1 overflow-auto p-4 md:p-6">
    <div class="mx-auto max-w-5xl space-y-4">
      <!-- `data-tour` 是新手引导圈按钮用的锚点（`features/tour/chapters.ts`），不参与样式与行为 -->
      <section
        class="border-line-1 bg-base-1 studio-surface relative overflow-hidden rounded-lg border p-5 md:p-6"
        data-tour="project-entry"
      >
        <div
          class="pointer-events-none absolute -top-20 -right-20 size-64 rounded-full opacity-25 blur-3xl"
          style="background: radial-gradient(circle, rgba(45, 212, 191, 0.3), transparent 70%)"
        />
        <div class="relative flex flex-col gap-4 sm:flex-row sm:items-start">
          <div class="min-w-0 flex-1">
            <p class="text-accent font-mono text-2xs font-medium tracking-[0.14em] uppercase">
              Studio Workspace
            </p>
            <h1 class="text-fg-1 mt-1 text-lg font-semibold tracking-tight">项目管理</h1>
            <!-- 线上部署里项目在服务器上，访问者看不到也拷不走那个目录：换一句对他成立的话 -->
            <p class="text-fg-3 mt-1.5 max-w-2xl text-xs leading-relaxed">
              {{
                session.can.host_paths
                  ? '一个项目就是磁盘上的一个自包含目录，工程库与素材都在里面，随时可以整体迁移继续制作。'
                  : '这里列的是你有权访问的项目。工程与素材托管在云端服务器，换一台设备登录即可无缝继续。'
              }}
            </p>
          </div>
          <div class="flex shrink-0 flex-wrap items-center gap-2">
            <AppButton
              v-if="session.can.create_project"
              variant="primary"
              :disabled="!connected"
              @click="startCreate()"
            >
              <FolderPlus :size="14" />新建项目
            </AppButton>
            <!-- 按目录打开要指后端机器上的路径：只有能碰主机路径的访问者才有这颗按钮 -->
            <AppButton v-if="session.can.host_paths" :disabled="!connected" @click="startOpen()">
              <FolderOpen :size="14" />打开工程
            </AppButton>
            <!-- 演示项目要在后端机器上建目录、改应用级状态：只有管得了这台机器的人才有这颗按钮 -->
            <AppButton
              v-if="session.can.settings"
              :disabled="!connected"
              title="一份现成的小片子，照着它看每一页是怎么组织的。会先列出要建什么、放在哪，确认了才动手"
              @click="demoing = true"
            >
              <GraduationCap :size="14" />演示项目
            </AppButton>
          </div>
        </div>

        <!-- 跨机搬迁：这一页只有「导入」，导出在工程里面（标题栏 / 命令面板 / 概览页） -->
        <!-- 导入工程包会在后端机器上落一个新工程目录（权限表里是管理员的事）：没这个权限就不摆 -->
        <div
          v-if="session.can.host_paths"
          class="border-line-1 relative mt-4 flex flex-col gap-2 border-t pt-3.5 sm:flex-row sm:items-center"
        >
          <p class="text-fg-4 min-w-0 flex-1 text-2xs leading-relaxed">
            跨机迁移：将另一台设备导出的
            <code class="border-line-1 bg-base-2 text-fg-2 rounded-xs border px-1 py-0.5 font-mono">
              .aivspkg
            </code>
            工程包导入到这里（含工程库与素材，密钥与服务地址一律不进包）。<span class="text-fg-2"
              >导出</span
            >在打开工程后的标题栏、命令面板或概览页操作。
          </p>
          <AppButton size="sm" :disabled="!connected" @click="importing = true">
            <PackageOpen :size="12" />导入工程包
          </AppButton>
        </div>

        <!-- 后端没连上时新建和打开都会失败，这条提示挡在动作前面，比事后报错有用 -->
        <div
          v-if="!connected"
          class="border-st-failed/35 bg-st-failed/8 relative mt-4 rounded-md border px-3.5 py-2.5 text-xs"
        >
          <p class="text-st-failed font-medium">后端未连接，现在无法新建或打开项目。</p>
          <p class="text-fg-3 mt-1 text-2xs">
            启动命令：
            <code class="text-fg-2 font-mono">
              cd backend &amp;&amp; AIVS_PORT=8765 python -m app.main
            </code>
          </p>
          <AppButton size="sm" variant="ghost" class="mt-2" @click="sys.refresh()">
            <RefreshCw :size="12" />重新自检
          </AppButton>
        </div>
      </section>

      <ErrorPanel v-if="pageError" :error="pageError" @dismiss="proj.clearError()" />

      <AppPanel :title="session.can.host_paths ? '最近打开' : '我的项目'" data-tour="project-list">
        <template #actions>
          <AppButton size="sm" variant="ghost" @click="proj.refreshRecent()">
            <RefreshCw :size="12" />刷新
          </AppButton>
        </template>
        <EmptyState
          v-if="proj.recent.length === 0"
          title="还没有任何项目"
          body="点击上方「新建项目」创建你的第一部片子，或打开演示项目快速熟悉角色、分镜与时间线协作流程。"
        >
          <AppButton
            v-if="session.can.create_project"
            variant="primary"
            :disabled="!connected"
            @click="startCreate()"
          >
            <FolderPlus :size="13" />新建项目
          </AppButton>
          <AppButton v-if="session.can.settings" :disabled="!connected" @click="demoing = true">
            <GraduationCap :size="13" />打开演示项目
          </AppButton>
        </EmptyState>
        <div v-else class="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 lg:grid-cols-3">
          <article
            v-for="item in proj.recent"
            :key="item.id || item.dir"
            class="border-line-1 bg-base-2/60 hover:border-accent/40 hover:bg-base-2 group flex flex-col justify-between rounded-md border p-3.5 transition-all duration-150"
          >
            <div class="min-w-0">
              <div class="flex items-start justify-between gap-2">
                <div class="flex min-w-0 items-center gap-2">
                  <div
                    class="border-line-2/80 bg-base-3/80 text-accent group-hover:border-accent/35 flex size-8 shrink-0 items-center justify-center rounded-sm border transition-colors"
                  >
                    <FolderOpen :size="15" />
                  </div>
                  <div class="min-w-0">
                    <h2 class="text-fg-1 truncate text-sm font-semibold">{{ item.name }}</h2>
                    <div class="mt-0.5 flex flex-wrap items-center gap-1">
                      <AppBadge v-if="item.is_open" tone="accent">已打开</AppBadge>
                      <AppBadge v-if="!item.exists" tone="fail">目录不存在</AppBadge>
                      <span v-if="item.schema_version" class="text-fg-4 font-mono text-[10px]">
                        v{{ item.schema_version }}
                      </span>
                    </div>
                  </div>
                </div>
                <AppButton
                  v-if="session.can.host_paths"
                  size="sm"
                  variant="ghost"
                  class="opacity-65 hover:opacity-100"
                  title="只从最近列表移除，不动磁盘上的工程"
                  @click="proj.forget(item.dir)"
                >
                  <Trash2 :size="12" />
                </AppButton>
              </div>

              <p
                v-if="item.dir"
                class="text-fg-4 bg-base-0/50 border-line-1/60 mt-3 truncate rounded-xs border px-2 py-1 font-mono text-[11px]"
                :title="item.dir"
              >
                {{ item.dir }}
              </p>
            </div>

            <div
              class="border-line-1/70 mt-3.5 flex items-center justify-between gap-2 border-t pt-2.5"
            >
              <span v-if="item.opened_at" class="text-fg-4 truncate text-2xs">
                {{ fmtTime(item.opened_at) }}
              </span>
              <span v-else class="text-fg-4 text-2xs">准备就绪</span>
              <AppButton
                size="sm"
                :variant="item.is_open ? 'primary' : 'default'"
                :disabled="!connected || !item.exists"
                @click="openItem(item)"
              >
                <FolderOpen :size="12" />{{ item.is_open ? '继续编辑' : '打开项目' }}
              </AppButton>
            </div>
          </article>
        </div>
      </AppPanel>
    </div>

    <!-- 新建默认只填名称，画布和自定义路径按需展开。 -->
    <AppDialog
      v-model:open="creating"
      title="新建项目"
      subtitle="输入项目名称即可开始，项目会自动保存到默认位置"
    >
      <form id="create-project" class="space-y-3 p-4" @submit.prevent="create">
        <label class="block">
          <span class="text-fg-2 text-xs font-medium">项目名称</span>
          <input
            v-model="form.name"
            type="text"
            placeholder="例如：无名之城"
            class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 mt-1.5 h-row w-full rounded-sm border px-2.5 text-xs outline-none"
          />
        </label>
        <details class="border-line-1 bg-base-2/40 text-fg-3 rounded-sm border px-3 py-2 text-xs">
          <summary class="text-fg-2 cursor-pointer font-medium select-none">
            画布设置（{{ form.width }} × {{ form.height }} · {{ form.fps }} fps）
          </summary>
          <div class="mt-2.5 grid grid-cols-4 gap-2">
            <label class="block">
              <span class="text-fg-3 text-2xs">宽</span>
              <input
                v-model.number="form.width"
                type="number"
                min="64"
                max="8192"
                class="border-line-1 bg-base-2 text-fg-1 focus:border-accent/60 mt-1 h-row tnum w-full rounded-sm border px-2 text-xs outline-none"
              />
            </label>
            <label class="block">
              <span class="text-fg-3 text-2xs">高</span>
              <input
                v-model.number="form.height"
                type="number"
                min="64"
                max="8192"
                class="border-line-1 bg-base-2 text-fg-1 focus:border-accent/60 mt-1 h-row tnum w-full rounded-sm border px-2 text-xs outline-none"
              />
            </label>
            <label class="block">
              <span class="text-fg-3 text-2xs">帧率</span>
              <input
                v-model.number="form.fps"
                type="number"
                min="1"
                max="240"
                step="0.001"
                class="border-line-1 bg-base-2 text-fg-1 focus:border-accent/60 mt-1 h-row tnum w-full rounded-sm border px-2 text-xs outline-none"
              />
            </label>
            <label class="block">
              <span class="text-fg-3 text-2xs">时长单位</span>
              <select
                v-model="form.duration_unit"
                class="border-line-1 bg-base-2 text-fg-1 focus:border-accent/60 mt-1 h-row w-full rounded-sm border px-2 text-xs outline-none"
              >
                <option value="frames">帧</option>
                <option value="seconds">秒</option>
              </select>
            </label>
          </div>
        </details>
        <details
          :open="customLocation"
          class="border-line-1 bg-base-2/40 text-fg-4 rounded-sm border px-3 py-2 text-xs"
          @toggle="customLocation = ($event.target as HTMLDetailsElement).open"
        >
          <summary class="text-fg-2 cursor-pointer font-medium select-none">自定义存储位置</summary>
          <label class="mt-2.5 block">
            <span class="text-fg-3 text-2xs">项目文件夹（绝对路径）</span>
            <div class="mt-1 flex items-center gap-2">
              <input
                v-model="form.dir"
                type="text"
                placeholder="E:/aivs/我的片子"
                class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 h-row min-w-0 flex-1 rounded-sm border px-2.5 font-mono text-xs outline-none"
              />
              <AppButton type="button" title="浏览本机文件夹" @click="browse('create')">
                <FolderSearch :size="13" />选择文件夹
              </AppButton>
            </div>
          </label>
          <p class="mt-1.5 text-2xs">请选择本项目专用文件夹；收起此选项后使用默认存储位置。</p>
        </details>
      </form>

      <ErrorPanel
        v-if="proj.lastError"
        class="mx-4 mb-4"
        :error="proj.lastError"
        @dismiss="proj.clearError()"
      />

      <template #footer>
        <p class="text-fg-4 min-w-0 flex-1 text-2xs">建完直接进这个工程的概览页。</p>
        <AppButton variant="ghost" @click="creating = false">取消</AppButton>
        <AppButton type="submit" form="create-project" variant="primary" :disabled="!canCreate">
          <FolderPlus :size="13" />{{ proj.busy ? '创建中…' : '新建项目' }}
        </AppButton>
      </template>
    </AppDialog>

    <!-- 打开：只要一个目录 -->
    <AppDialog
      v-model:open="opening"
      title="打开已有工程"
      subtitle="目录里得有 project.aivs.json"
      size="sm"
    >
      <form id="open-project" class="space-y-2.5 p-4" @submit.prevent="open(openDir)">
        <label class="block">
          <span class="text-fg-2 text-xs font-medium">工程目录</span>
          <div class="mt-1.5 flex items-center gap-2">
            <input
              v-model="openDir"
              type="text"
              placeholder="E:/aivs/我的片子"
              class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 h-row min-w-0 flex-1 rounded-sm border px-2.5 font-mono text-xs outline-none"
            />
            <AppButton type="button" title="浏览本机文件夹" @click="browse('open')">
              <FolderSearch :size="13" />选择文件夹
            </AppButton>
          </div>
        </label>
        <p class="text-fg-4 text-2xs">选择已有项目所在的文件夹，也可以直接粘贴文件夹路径。</p>
      </form>

      <ErrorPanel
        v-if="proj.lastError"
        class="mx-3 mb-3"
        :error="proj.lastError"
        @dismiss="proj.clearError()"
      />

      <template #footer>
        <span class="flex-1" />
        <AppButton variant="ghost" @click="opening = false">取消</AppButton>
        <AppButton
          type="submit"
          form="open-project"
          variant="primary"
          :disabled="!connected || proj.busy || openDir.trim() === ''"
        >
          <FolderOpen :size="12" />打开项目
        </AppButton>
      </template>
    </AppDialog>

    <DirPicker
      :open="picking !== null"
      :start="pickerStart"
      :title="picking === 'create' ? '选择新工程要放在哪个文件夹' : '选择已有的工程目录'"
      :confirm-label="picking === 'create' ? '在这里新建' : '选择这个工程'"
      @update:open="picking = $event ? picking : null"
      @pick="picked"
    />

    <ImportProjectDialog v-model:open="importing" @done="imported" />
    <DemoProjectDialog v-if="session.can.settings" v-model:open="demoing" @done="demoed" />
  </div>
</template>
