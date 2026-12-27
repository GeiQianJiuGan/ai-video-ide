<script setup lang="ts">
/**
 * 「Tela 引擎」页：连接本机运行的 tela（MiniMax H3 专用引擎）。
 *
 * **只连外部地址**：本工具不起停 tela。这一页把「怎么让 tela 跑起来、跑起来之后怎么连」
 * 摆成一条从上到下的路，顶上两块回答最常问的两个问题：
 *
 *   · 「接入进度」——还差哪一步（每一步照后端回的事实判，点一下跳到那一块）；
 *   · 「当前生效」——现在用的是哪个地址、哪份配方、从哪来的（每个值标着来源）。
 *
 * 下面七块照第一次接入的顺序排：本机安装 → 模型来源 → 模型视图 → 模型与 LoRA → 配方 →
 * 启动命令 → 连接。**主模型与 LoRA 只选一次**（下拉框），配方只管怎么采样。
 * 所有就绪判断、说明文字、建议都读后端给的，这里一条都不算。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  Copy,
  FolderOpen,
  Link2,
  PlugZap,
  Plus,
  RefreshCw,
  Save,
  Stethoscope,
  Terminal,
  Trash2,
} from '@lucide/vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppPanel from '@/shared/ui/AppPanel.vue'
import DirPicker from '@/shared/ui/DirPicker.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import FeatureHeader from '@/shared/ui/FeatureHeader.vue'
import StatusDot from '@/shared/ui/StatusDot.vue'
import IssueList from './IssueList.vue'
import TelaGraph from './TelaGraph.vue'
import TelaRecipes from './TelaRecipes.vue'
import { ApiError } from '@/shared/api/client'
import { SOURCE_LABEL, settingsApi, type SettingsPatch } from '@/shared/api/settings'
import {
  telaApi,
  type TelaCommand,
  type TelaDoctor,
  type TelaLibrary,
  type TelaLocal,
  type TelaProbe,
  type TelaRecipeListing,
  type TelaSource,
  type TelaState,
  type ViewApplied,
  type ViewPlan,
} from '@/shared/api/tela'
import { useSessionStore } from '@/stores/session'
import { useSettingsStore } from '@/stores/settings'
import { useSystemStore } from '@/stores/system'

const router = useRouter()
const cfg = useSettingsStore()
const session = useSessionStore()
const sys = useSystemStore()

const error = ref<ApiError | null>(null)
/** 正在跑的那个动作（按钮据此禁用并显示「…中」）。 */
const busy = ref('')

const state = ref<TelaState | null>(null)
const probe = ref<TelaProbe | null>(null)
const probeError = ref<ApiError | null>(null)
const localInfo = ref<TelaLocal | null>(null)
const doctor = ref<TelaDoctor | null>(null)
const library = ref<TelaLibrary | null>(null)
const bill = ref<ViewPlan | null>(null)
const applied = ref<ViewApplied | null>(null)
const command = ref<TelaCommand | null>(null)
const recipeInfo = ref<TelaRecipeListing | null>(null)

/** 这一页自己的草稿。API Key 永远从空开始（后端不回明文），敲了才提交。 */
const form = reactive({ base_url: '', api_key: '', home: '', view: '' })
const sources = ref<TelaSource[]>([])
const choices = ref<Record<string, string>>({})
const pruneOrphans = ref(false)
const cmdForm = reactive({ port: 8190, recipe: '', checkpoint: '', preset: '' })
const picker = reactive<{ open: boolean; target: 'home' | 'view' | number; start: string }>({
  open: false,
  target: 'home',
  start: '',
})

function valueOf(key: string): string {
  const field = cfg.byKey[key]
  return field && field.value !== null && field.value !== undefined ? String(field.value) : ''
}

function sourceOf(key: string): string {
  const field = cfg.byKey[key]
  return field ? SOURCE_LABEL[field.source] : ''
}

function fill(): void {
  form.base_url = valueOf('tela.base_url')
  form.api_key = ''
  form.home = valueOf('tela.home')
  form.view = valueOf('tela.models_view')
}

/** 跑一个动作：失败时把四要素错误摆到顶上，不吞掉。 */
async function run<T>(name: string, task: () => Promise<T>): Promise<T | null> {
  busy.value = name
  error.value = null
  try {
    return await task()
  } catch (err) {
    if (!(err instanceof ApiError)) throw err
    error.value = err
    return null
  } finally {
    busy.value = ''
  }
}

/** 开页时顺手读一遍的那几样：读不到不算错（还没配），不往顶上摆红框。 */
async function quiet<T>(task: () => Promise<T>): Promise<T | null> {
  try {
    return await task()
  } catch {
    return null
  }
}

/** 只写这几项（不碰设置页上别的草稿），写完重读一遍拿回来源标注。 */
async function save(patch: SettingsPatch): Promise<boolean> {
  const done = await run('save', async () => {
    await settingsApi.patch(patch)
    await cfg.load()
    return true
  })
  return Boolean(done)
}

async function loadRecipes(): Promise<void> {
  recipeInfo.value = await quiet(() => telaApi.recipes())
}

onMounted(async () => {
  if (!session.can.tela) {
    await router.replace({ name: 'projects' })
    return
  }
  await cfg.load().catch(() => {})
  fill()
  state.value = await quiet(() => telaApi.state())
  sources.value = state.value?.sources.map((s) => ({ ...s })) ?? []
  cmdForm.port = state.value?.default_port ?? 8190
  await loadRecipes()
  if (form.base_url) await testConnection()
  if (form.home) localInfo.value = await quiet(() => telaApi.local(form.home))
  if (sources.value.length) library.value = await quiet(() => telaApi.scan())
  if (form.view) bill.value = await quiet(() => telaApi.plan(form.view, choices.value))
})

// --- 当前生效 ---

const providerField = computed(() => cfg.byKey['video.provider'])
const providerLabel = computed(() => {
  const field = providerField.value
  if (!field) return ''
  const at = field.choices.indexOf(String(field.value))
  return field.choice_labels[at] ?? String(field.value)
})
const usingTela = computed(() => providerField.value?.value === 'tela')

const probeSummary = computed(() => {
  const s = probe.value?.summary
  if (!s) return ''
  return [`Tela ${s.version}`.trim(), s.gpu, s.ready ? '就绪' : '还在加载权重']
    .filter(Boolean)
    .join(' · ')
})

const connection = computed<{ tone: 'ok' | 'warn' | 'fail'; text: string }>(() => {
  if (!valueOf('tela.base_url')) return { tone: 'warn', text: '还没填地址' }
  if (probe.value) {
    return { tone: probe.value.summary.ready ? 'ok' : 'warn', text: probeSummary.value }
  }
  if (probeError.value) return { tone: 'fail', text: probeError.value.title }
  return { tone: 'warn', text: '还没测试' }
})

function recipeLabel(role: 'r2v' | 'flf'): string {
  const name = recipeInfo.value?.selected[role] ?? ''
  if (!name) return '不用配方（照 tela 启动时的设置出片）'
  const recipe = recipeInfo.value?.recipes.find((r) => r.name === name)
  if (!recipe) return `${name}（这份配方已经不在了）`
  const detail = [recipe.model, ...recipe.options].filter(Boolean).join('  ')
  return detail ? `${recipe.label} · ${detail}` : recipe.label
}

const linked = computed(() => bill.value?.counts.ok ?? 0)
const pending = computed(() => (bill.value?.counts.create ?? 0) + (bill.value?.counts.replace ?? 0))

// --- 接入进度 ---

interface Step {
  id: string
  title: string
  done: boolean
  hint: string
}

const steps = computed<Step[]>(() => [
  {
    id: 'tela-local',
    title: '选本地 tela',
    done: Boolean(localInfo.value?.exe),
    hint: localInfo.value?.version || '选 tela 的安装目录（可跳过：只影响读版本与拼命令）',
  },
  {
    id: 'tela-sources',
    title: '导入模型',
    done: Boolean(library.value?.models.length),
    hint: library.value
      ? `扫到 ${library.value.models.length} 个模型文件`
      : '按 StabilityMatrix / ComfyUI 模板读模型',
  },
  {
    id: 'tela-view',
    title: '建模型视图',
    done: linked.value > 0 && pending.value === 0,
    hint: bill.value
      ? `${linked.value} 个已链接${pending.value ? `，${pending.value} 个待同步` : ''}`
      : '给 tela 拼一个它认得的模型目录',
  },
  {
    id: 'tela-models',
    title: '搭出片管线',
    done: Boolean(recipeInfo.value?.defaults.model),
    hint: recipeInfo.value?.defaults.model
      ? modelSummary.value
      : '在节点图里选主模型、勾 LoRA、挑采样配方',
  },
  {
    id: 'tela-command',
    title: '启动 tela',
    done: Boolean(probe.value),
    hint: probe.value ? 'tela 在跑' : '照拼好的命令在终端里运行',
  },
  {
    id: 'tela-connect',
    title: '连上',
    done: Boolean(probe.value?.summary.ready),
    hint: connection.value.text,
  },
])

function goto(id: string): void {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// --- 连接 ---

async function testConnection(): Promise<void> {
  busy.value = 'probe'
  probeError.value = null
  try {
    probe.value = await telaApi.probe({
      base_url: form.base_url,
      ...(form.api_key ? { api_key: form.api_key } : {}),
    })
  } catch (err) {
    probe.value = null
    if (!(err instanceof ApiError)) throw err
    probeError.value = err
  } finally {
    busy.value = ''
    // 状态条上那个 Tela 点跟着刷新（它只在用着 tela 时出现）。
    void sys.refresh()
  }
}

async function saveConnection(): Promise<void> {
  const patch: SettingsPatch = { 'tela.base_url': form.base_url.trim() || null }
  if (form.api_key) patch['tela.api_key'] = form.api_key
  if (await save(patch)) {
    form.api_key = ''
    await testConnection()
  }
}

async function clearKey(): Promise<void> {
  if (await save({ 'tela.api_key': null })) await testConnection()
}

async function useTela(): Promise<void> {
  await save({ 'video.provider': 'tela' })
}

// --- 本机安装 ---

function openPicker(target: 'home' | 'view' | number, start: string): void {
  picker.target = target
  picker.start = start
  picker.open = true
}

async function onPick(path: string): Promise<void> {
  if (picker.target === 'home') {
    form.home = path
    await saveHome()
  } else if (picker.target === 'view') {
    form.view = path
    await planView()
  } else {
    const row = sources.value[picker.target]
    if (row) row.root = path
  }
}

async function saveHome(): Promise<void> {
  if (!(await save({ 'tela.home': form.home.trim() || null }))) return
  localInfo.value = await run('local', () => telaApi.local(form.home))
  // tela 自带的 preset 会变成只读配方：换了目录要重读。
  await loadRecipes()
  recipesPanel.value?.load()
}

async function runDoctor(): Promise<void> {
  doctor.value = await run('doctor', () =>
    telaApi.doctor({ home: form.home, models_view: form.view }),
  )
}

// --- 模型来源 ---

function kindLabel(kind: string): string {
  return state.value?.kinds.find((k) => k.id === kind)?.label ?? kind
}

async function saveSources(): Promise<void> {
  const rows = sources.value.filter((s) => s.root.trim())
  const out = await run('sources', () => telaApi.saveSources(rows))
  if (!out) return
  sources.value = out.sources.map((s) => ({ ...s }))
  if (state.value) {
    state.value.sources = out.sources
    state.value.suggested_view = out.suggested_view
  }
  library.value = await run('scan', () => telaApi.scan())
}

function typeLabel(id: string): string {
  return state.value?.types.find((t) => t.id === id)?.label ?? id
}

// --- 模型视图 ---

async function planView(): Promise<void> {
  if (!form.view.trim()) return
  if (form.view !== valueOf('tela.models_view')) {
    if (!(await save({ 'tela.models_view': form.view.trim() }))) return
  }
  const out = await run('plan', () => telaApi.plan(form.view, choices.value))
  bill.value = out
  applied.value = null
}

async function applyView(): Promise<void> {
  const out = await run('apply', () => telaApi.apply(form.view, choices.value, pruneOrphans.value))
  if (!out) return
  applied.value = out
  bill.value = out.plan
  // 配方「缺不缺文件」是照视图判的，视图变了要重算。
  await loadRecipes()
  recipesPanel.value?.load()
}

const STATUS_TEXT: Record<string, string> = {
  create: '待建',
  ok: '已链接',
  replace: '待更新',
  foreign: '同名文件不是本工具建的，原样保留',
  orphan: '原文件已不在，这份是最后一份数据',
  blocked: '—',
  remove: '待移除',
  gone: '已不在',
}

/** 账单里只把「要动的 / 有话说的」摆出来，已经链接好的几十行默认折起来。 */
const showLinked = ref(false)
const visibleEntries = computed(() =>
  (bill.value?.entries ?? []).filter((e) => showLinked.value || e.status !== 'ok' || e.conflict),
)

function namesOf(type: string): string[] {
  return (bill.value?.entries ?? [])
    .filter((e) => e.type === type && e.status !== 'foreign')
    .map((e) => e.name)
}

/** tela 真正认得的主模型优先（连上之后以它为准），没连上就退回视图里的全部主模型。 */
const modelNames = computed(() => {
  const known = probe.value?.models.map((m) => m.id) ?? []
  return known.length ? known : namesOf('diffusion_models')
})
const loraNames = computed(() => namesOf('loras'))

// --- 配方与启动命令 ---

const recipesPanel = ref<{ load: () => Promise<void> } | null>(null)

/** 「当前生效」里那一行：主模型 + 带了几个 LoRA。 */
const modelSummary = computed(() => {
  const d = recipeInfo.value?.defaults
  if (!d) return ''
  const loras = d.loras.filter((x) => x.toLowerCase() !== 'none')
  const head = d.model || '不指定（用 tela 启动时加载的那个）'
  return loras.length ? `${head} + ${loras.length} 个 LoRA` : `${head} · 不带 LoRA`
})

async function saveModels(picked: { model: string; loras: string[] }): Promise<void> {
  const ok = await save({
    'tela.model': picked.model || null,
    'tela.loras': picked.loras.join('\n'),
  })
  if (!ok) return
  await loadRecipes()
  recipesPanel.value?.load()
}

/** 管线里的采样节点换了一份配方：选了就存（它不需要重启 tela）。 */
async function selectRecipe(role: string, name: string): Promise<void> {
  if (!(await save({ [`tela.${role}_recipe`]: name || null }))) return
  await loadRecipes()
  recipesPanel.value?.load()
}

async function onRecipesChanged(): Promise<void> {
  await cfg.load().catch(() => {})
  await loadRecipes()
}

async function makeCommand(): Promise<void> {
  command.value = await run('command', () =>
    telaApi.command({
      port: Number(cmdForm.port) || 8190,
      recipe: cmdForm.recipe,
      checkpoint: cmdForm.checkpoint,
      preset: cmdForm.preset,
    }),
  )
}

async function commandFor(recipe: string): Promise<void> {
  cmdForm.recipe = recipe
  cmdForm.preset = ''
  await makeCommand()
  goto('tela-command')
}

async function copy(text: string): Promise<void> {
  await navigator.clipboard?.writeText(text).catch(() => {})
}

async function useCommandAddress(): Promise<void> {
  if (!command.value) return
  form.base_url = command.value.base_url
  await saveConnection()
  goto('tela-connect')
}

function fmtBytes(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(0)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}

const inputClass =
  'border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 h-6 w-full border px-1.5 text-2xs outline-none'
</script>

<template>
  <div class="min-h-0 flex-1 overflow-auto">
    <FeatureHeader />
    <div v-if="!session.can.settings" class="text-fg-3 mx-auto max-w-4xl p-4 text-xs">
      这一页是这台机器的应用级配置，只有管理员能改。
    </div>
    <div v-else class="mx-auto max-w-6xl space-y-2 p-2">
      <ErrorPanel v-if="error" :error="error" @dismiss="error = null" />

      <!-- 接入进度：还差哪一步。每一步的完成与否照后端回的事实判，点一下跳到那一块。 -->
      <ol class="border-line-1 bg-base-1 grid grid-cols-3 border sm:grid-cols-6">
        <li
          v-for="(step, i) in steps"
          :key="step.id"
          class="border-line-1 border-r last:border-r-0"
        >
          <button
            class="hover:bg-base-2 flex h-full w-full flex-col gap-0.5 px-2 py-1.5 text-left"
            :title="step.hint"
            @click="goto(step.id)"
          >
            <span class="flex items-center gap-1 text-2xs">
              <span
                class="flex size-3.5 shrink-0 items-center justify-center rounded-full border text-[9px]"
                :class="
                  step.done
                    ? 'border-st-done bg-st-done/20 text-st-done'
                    : 'border-line-2 text-fg-4'
                "
              >
                <Check v-if="step.done" :size="9" /><template v-else>{{ i + 1 }}</template>
              </span>
              <span :class="step.done ? 'text-fg-1' : 'text-fg-2'">{{ step.title }}</span>
            </span>
            <span class="text-fg-4 line-clamp-2 text-2xs">{{ step.hint }}</span>
          </button>
        </li>
      </ol>

      <!-- 当前生效：用的是哪个配置、从哪来的。每一行的来源都标出来。 -->
      <AppPanel title="当前生效" :scroll="false">
        <dl class="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 px-3 py-2 text-2xs">
          <dt class="text-fg-3">视频调用方式</dt>
          <dd class="text-fg-1">
            {{ providerLabel || '—' }}
            <span class="text-fg-4">· {{ sourceOf('video.provider') }}</span>
            <template v-if="usingTela">
              <AppBadge tone="ok" class="ml-1">没单独选过的工程都走 Tela</AppBadge>
            </template>
            <template v-else>
              <AppButton size="sm" class="ml-1" :disabled="!!busy" @click="useTela()">
                改成默认走 Tela
              </AppButton>
              <span class="text-fg-4 ml-1">也可以只在某个工程的概览页单独选 Tela</span>
            </template>
          </dd>
          <dt class="text-fg-3">Tela 地址</dt>
          <dd class="text-fg-1 break-all">
            {{ valueOf('tela.base_url') || '还没填' }}
            <span class="text-fg-4">· {{ sourceOf('tela.base_url') }}</span>
            <AppBadge :tone="connection.tone" class="ml-1">{{ connection.text }}</AppBadge>
          </dd>
          <dt class="text-fg-3">主模型与 LoRA</dt>
          <dd class="text-fg-1 break-all">
            {{ modelSummary || '—' }}
            <span
              v-for="l in recipeInfo?.defaults.loras ?? []"
              :key="l"
              class="text-fg-4 block font-mono"
            >
              lora = {{ l }}
            </span>
          </dd>
          <dt class="text-fg-3">普通镜头</dt>
          <dd class="text-fg-1 break-all">{{ recipeLabel('r2v') }}</dd>
          <dt class="text-fg-3">衔接与转场</dt>
          <dd class="text-fg-1 break-all">{{ recipeLabel('flf') }}</dd>
          <dt class="text-fg-3">模型视图</dt>
          <dd class="text-fg-1 break-all">
            {{ valueOf('tela.models_view') || '还没建' }}
            <span v-if="bill" class="text-fg-4">· {{ linked }} 个已链接</span>
          </dd>
        </dl>
      </AppPanel>

      <!-- 本机安装 -->
      <AppPanel id="tela-local" title="本机安装" :scroll="false">
        <div class="space-y-1.5 px-3 py-2">
          <p class="text-fg-4 text-2xs">
            选 tela 的安装目录（里面有 bin/tela.exe 与 presets/）。只用来读版本、读它自带的
            preset、跑体检、拼启动命令——出片只认「连接」里那个地址。
          </p>
          <div class="flex gap-1">
            <input
              v-model="form.home"
              :class="inputClass"
              placeholder="例如 E:\tela-windows-x86_64-cu134"
            />
            <AppButton
              size="sm"
              :disabled="!!busy || !session.can.host_paths"
              @click="openPicker('home', form.home)"
            >
              <FolderOpen :size="10" />选择
            </AppButton>
            <AppButton size="sm" :disabled="!!busy || !form.home" @click="saveHome()">
              <Save :size="10" />保存并读取
            </AppButton>
          </div>
          <template v-if="localInfo">
            <p class="text-fg-2 text-2xs break-all">
              <StatusDot :status="localInfo.exe ? 'completed' : 'failed'" />
              {{ localInfo.exe || '没找到 tela 可执行文件' }}
              <span v-if="localInfo.version" class="text-fg-4">· {{ localInfo.version }}</span>
              <span v-if="localInfo.presets.length" class="text-fg-4">
                · 自带 {{ localInfo.presets.length }} 份 preset（已读成只读配方）
              </span>
            </p>
            <IssueList :issues="localInfo.issues" tone="fail" />
            <AppButton size="sm" :disabled="!!busy || !localInfo.exe" @click="runDoctor()">
              <Stethoscope :size="10" />{{ busy === 'doctor' ? '体检中…' : '体检（tela doctor）' }}
            </AppButton>
          </template>
          <div v-if="doctor" class="border-line-1 space-y-1 border p-2 text-2xs">
            <p>
              <AppBadge :tone="doctor.ok ? 'ok' : 'warn'">
                {{ doctor.ok ? '体检通过' : '有缺项' }}
              </AppBadge>
              <span class="text-fg-2 ml-1">
                {{ doctor.gpu.name }} · 可用显存 {{ doctor.gpu.vram_free_mb ?? '?' }} /
                {{ doctor.gpu.vram_total_mb ?? '?' }} MB
              </span>
            </p>
            <p class="text-fg-4 break-all">模型目录：{{ doctor.models_dir || '—' }}</p>
            <p v-if="doctor.missing.length" class="text-st-review">
              缺：{{ doctor.missing.join('、') }}（tela 起不来，先把这几类放进模型视图）
            </p>
            <p class="text-fg-3">tela 认得的主模型（{{ doctor.checkpoints.length }}）：</p>
            <ul class="text-fg-3 space-y-px">
              <li v-for="c in doctor.checkpoints" :key="c.name" class="break-all">
                · {{ c.name }}
                <span class="text-fg-4"
                  >{{ c.family }} · {{ c.format }} · {{ fmtBytes(c.bytes) }}</span
                >
              </li>
              <li v-if="!doctor.checkpoints.length" class="text-st-review">
                · 一个都没有：模型视图里还没有 MiniMax H3 的主模型
              </li>
            </ul>
            <p class="text-fg-4">
              文本编码器 {{ doctor.text_encoders.length }} · VAE {{ doctor.vaes.length }} · LoRA
              {{ doctor.loras.length }}。视图里别的模型（Wan、Krea…）tela 不认，放着不碍事。
            </p>
          </div>
        </div>
      </AppPanel>

      <!-- 模型来源 -->
      <AppPanel id="tela-sources" title="模型来源" :scroll="false">
        <div class="space-y-1.5 px-3 py-2">
          <p class="text-fg-4 text-2xs">
            按模板读你机器上的模型：StabilityMatrix 选安装目录（读 Data/Models，含子目录），ComfyUI
            选根目录（读 models/ 与 extra_model_paths.yaml），也可以加一个已经按 tela
            目录名摆好的目录。只读文件名与大小，一个文件都不动。
          </p>
          <div v-for="(row, i) in sources" :key="i" class="flex gap-1">
            <AppBadge class="shrink-0">{{ kindLabel(row.kind) }}</AppBadge>
            <input v-model="row.root" :class="inputClass" placeholder="选一个目录" />
            <AppButton
              size="sm"
              :disabled="!!busy || !session.can.host_paths"
              @click="openPicker(i, row.root)"
            >
              <FolderOpen :size="10" />
            </AppButton>
            <AppButton size="sm" variant="danger" :disabled="!!busy" @click="sources.splice(i, 1)">
              <Trash2 :size="10" />
            </AppButton>
          </div>
          <div class="flex flex-wrap gap-1">
            <AppButton
              v-for="k in state?.kinds ?? []"
              :key="k.id"
              size="sm"
              variant="ghost"
              :disabled="!!busy"
              @click="sources.push({ kind: k.id, root: '' })"
            >
              <Plus :size="10" />{{ k.label }}
            </AppButton>
            <AppButton size="sm" variant="primary" :disabled="!!busy" @click="saveSources()">
              <Save :size="10" />{{
                busy === 'scan' || busy === 'sources' ? '扫描中…' : '保存并扫描'
              }}
            </AppButton>
          </div>
          <template v-if="library">
            <p class="text-fg-2 text-2xs">
              <span v-for="t in library.types" :key="t.id" class="mr-2">
                {{ t.label }} {{ library.counts[t.id] ?? 0 }}
              </span>
            </p>
            <details class="text-2xs">
              <summary class="text-fg-3 hover:text-fg-1 cursor-pointer">
                读了哪些目录（{{ library.roots.length }}）
              </summary>
              <ul class="text-fg-4 mt-1 space-y-px">
                <li
                  v-for="r in library.roots"
                  :key="`${r.source}-${r.type}-${r.path}`"
                  class="break-all"
                >
                  · {{ typeLabel(r.type) }} ← {{ r.path }}
                  <span :class="r.exists ? '' : 'text-st-review'">
                    {{ r.exists ? `${r.count} 个` : '目录不存在' }}
                  </span>
                  （{{ r.origin }}）
                </li>
              </ul>
            </details>
            <IssueList :issues="library.issues" />
          </template>
        </div>
      </AppPanel>

      <!-- 模型视图 -->
      <AppPanel id="tela-view" title="模型视图" :scroll="false">
        <div class="space-y-1.5 px-3 py-2">
          <details class="text-2xs" :open="!bill">
            <summary class="text-fg-3 hover:text-fg-1 cursor-pointer">
              模型视图是什么、为什么需要它
            </summary>
            <ul class="text-fg-3 mt-1 space-y-0.5 leading-relaxed">
              <li v-for="line in state?.view_explain ?? []" :key="line">· {{ line }}</li>
            </ul>
          </details>
          <div class="flex gap-1">
            <input
              v-model="form.view"
              :class="inputClass"
              placeholder="视图目录（和模型同一个盘）"
            />
            <AppButton
              size="sm"
              :disabled="!!busy || !session.can.host_paths"
              @click="openPicker('view', form.view || state?.suggested_view || '')"
            >
              <FolderOpen :size="10" />选择
            </AppButton>
            <AppButton
              v-if="state?.suggested_view && state.suggested_view !== form.view"
              size="sm"
              variant="ghost"
              :title="state.suggested_view"
              @click="form.view = state.suggested_view"
            >
              用建议位置
            </AppButton>
            <AppButton size="sm" :disabled="!!busy || !form.view" @click="planView()">
              <RefreshCw :size="10" />{{ busy === 'plan' ? '核对中…' : '生成账单' }}
            </AppButton>
          </div>
          <template v-if="bill">
            <IssueList :issues="bill.blocking" tone="fail" />
            <p class="text-fg-2 text-2xs">
              待建 {{ bill.counts.create ?? 0 }} · 已链接 {{ bill.counts.ok ?? 0 }} · 待更新
              {{ bill.counts.replace ?? 0 }} · 待移除 {{ bill.counts.remove ?? 0 }}
              <span v-if="bill.counts.conflict" class="text-st-review">
                · 重名要二选一 {{ bill.counts.conflict }}
              </span>
              <span v-if="bill.counts.symlink" class="text-st-review">
                · 跨盘只能建符号链接 {{ bill.counts.symlink }}
              </span>
              <span class="text-fg-4">
                · 这些文件共 {{ fmtBytes(bill.bytes) }}，硬链接不额外占空间
              </span>
            </p>
            <div
              v-if="bill.unsupported.length"
              class="border-st-review/40 bg-base-2 border p-1.5 text-2xs"
            >
              <p class="text-fg-1">{{ bill.unsupported.length }} 个文件进不了视图</p>
              <p class="text-fg-3">{{ bill.unsupported[0]?.why }}：</p>
              <ul class="text-fg-4 space-y-px">
                <li v-for="u in bill.unsupported" :key="u.source" class="break-all">
                  · {{ u.type_label }}：{{ u.name }}
                </li>
              </ul>
            </div>
            <div
              v-if="visibleEntries.length || bill.removals.length"
              class="border-line-1 max-h-72 overflow-auto border"
            >
              <table class="w-full text-2xs">
                <tbody class="divide-line-1 divide-y">
                  <tr v-for="e in visibleEntries" :key="e.rel">
                    <td class="text-fg-3 px-1.5 py-0.5 whitespace-nowrap">{{ e.type_label }}</td>
                    <td class="text-fg-1 px-1.5 py-0.5 break-all">
                      {{ e.name }}
                      <select
                        v-if="e.conflict"
                        v-model="choices[e.rel]"
                        class="border-line-1 bg-base-2 text-fg-1 ml-1 border text-2xs"
                        title="同名但大小不同：tela 按文件名认，只能二选一"
                        @change="planView()"
                      >
                        <option :value="undefined">{{ e.source }}</option>
                        <option v-for="c in e.candidates" :key="c.path" :value="c.path">
                          {{ c.rel }}（{{ fmtBytes(c.size) }}）
                        </option>
                      </select>
                    </td>
                    <td class="text-fg-4 px-1.5 py-0.5 whitespace-nowrap">
                      {{ fmtBytes(e.size) }}
                    </td>
                    <td class="px-1.5 py-0.5 whitespace-nowrap">
                      <AppBadge
                        :tone="e.status === 'ok' ? 'ok' : e.status === 'create' ? 'accent' : 'warn'"
                      >
                        {{
                          e.status === 'create' && e.method === 'symlink'
                            ? '待建（符号链接）'
                            : STATUS_TEXT[e.status]
                        }}
                      </AppBadge>
                    </td>
                  </tr>
                  <tr v-for="r in bill.removals" :key="`rm-${r.rel}`">
                    <td class="text-fg-3 px-1.5 py-0.5">—</td>
                    <td class="text-fg-3 px-1.5 py-0.5 break-all">{{ r.rel }}</td>
                    <td />
                    <td class="px-1.5 py-0.5">
                      <AppBadge tone="warn">{{ STATUS_TEXT[r.status] }}</AppBadge>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <label v-if="bill.counts.ok" class="text-fg-4 flex items-center gap-1 text-2xs">
              <input v-model="showLinked" type="checkbox" />
              也列出已经链接好的 {{ bill.counts.ok }} 个
            </label>
            <label
              v-if="bill.counts.orphan"
              class="text-st-review flex items-center gap-1 text-2xs"
            >
              <input v-model="pruneOrphans" type="checkbox" />
              也处理「最后一份数据」那几项（原文件已不在，删掉它们就真的没了）
            </label>
            <div class="flex items-center gap-2">
              <AppButton
                size="sm"
                variant="primary"
                :disabled="!!busy || !bill.ready || (!pending && !bill.removals.length)"
                :title="
                  !pending && !bill.removals.length ? '视图已经和模型来源一致，没有要同步的' : ''
                "
                @click="applyView()"
              >
                <Link2 :size="10" />{{ busy === 'apply' ? '同步中…' : '照账单同步视图' }}
              </AppButton>
              <span v-if="!pending && !bill.removals.length && linked" class="text-fg-4 text-2xs">
                视图已经是最新的。
              </span>
            </div>
            <div v-if="applied" class="text-2xs">
              <p class="text-fg-2">
                新建 {{ applied.done.length }} 个，移除 {{ applied.removed.length }} 个，跳过
                {{ applied.skipped.length }} 个，失败 {{ applied.failed.length }} 个。
              </p>
              <ul class="text-fg-4 space-y-px">
                <li v-for="s in applied.skipped" :key="`s-${s.rel}`">· {{ s.rel }}：{{ s.why }}</li>
                <li v-for="f in applied.failed" :key="`f-${f.rel}`" class="text-st-review">
                  · {{ f.rel }}：{{ f.why }}
                </li>
              </ul>
            </div>
          </template>
        </div>
      </AppPanel>

      <!-- 出片管线：主模型 → LoRA 栈 → 采样 → Tela 引擎，画成一张节点图 -->
      <AppPanel id="tela-models" title="出片管线" :scroll="false">
        <TelaGraph
          :info="recipeInfo"
          :known="probe?.models ?? []"
          :connection="connection"
          :address="valueOf('tela.base_url')"
          :busy="!!busy"
          @save="saveModels"
          @select="selectRecipe"
          @command="commandFor('')"
          @probe="testConnection()"
          @recipes="goto('tela-recipes')"
        />
      </AppPanel>

      <!-- 配方库：管线里两个采样节点选的就是这里的配方 -->
      <AppPanel id="tela-recipes" title="配方库" :scroll="false">
        <TelaRecipes
          ref="recipesPanel"
          :models="modelNames"
          :loras="loraNames"
          @changed="onRecipesChanged()"
          @command="commandFor"
        />
      </AppPanel>

      <!-- 启动命令 -->
      <AppPanel id="tela-command" title="启动命令" :scroll="false">
        <div class="space-y-1.5 px-3 py-2">
          <p class="text-fg-4 text-2xs">
            本工具不负责启动 tela：照下面拼好的命令在终端里运行，窗口开着它就在。LoRA
            只能在这一步带上，所以命令是照配方拼的。
          </p>
          <div class="grid grid-cols-[6rem_1fr] items-center gap-1 text-2xs">
            <label class="text-fg-3">照哪份配方</label>
            <select v-model="cmdForm.recipe" :class="inputClass">
              <option value="">不照配方</option>
              <option v-for="r in recipeInfo?.recipes ?? []" :key="r.name" :value="r.name">
                {{ r.label }} · {{ r.source_label }}
              </option>
            </select>
            <label class="text-fg-3">主模型</label>
            <select v-model="cmdForm.checkpoint" :class="inputClass">
              <option value="">照「模型与 LoRA」里选的（推荐）</option>
              <option v-for="name in modelNames" :key="name" :value="name">{{ name }}</option>
            </select>
            <label class="text-fg-3">端口</label>
            <input v-model.number="cmdForm.port" type="number" :class="inputClass" />
          </div>
          <AppButton size="sm" :disabled="!!busy" @click="makeCommand()">
            <Terminal :size="10" />生成命令
          </AppButton>
          <template v-if="command">
            <div v-for="shell in ['powershell', 'cmd'] as const" :key="shell" class="space-y-0.5">
              <div class="flex items-center gap-1">
                <span class="text-fg-3 text-2xs">
                  {{ shell === 'powershell' ? 'PowerShell' : 'cmd' }}
                </span>
                <AppButton size="sm" variant="ghost" @click="copy(command[shell])">
                  <Copy :size="10" />复制
                </AppButton>
              </div>
              <pre
                class="border-line-1 bg-base-2 text-fg-1 overflow-x-auto border p-1.5 font-mono text-2xs break-all whitespace-pre-wrap"
                >{{ command[shell] }}</pre>
            </div>
            <ul class="text-fg-4 space-y-px text-2xs">
              <li v-for="n in command.notes" :key="n">· {{ n }}</li>
            </ul>
            <AppButton
              v-if="command.base_url !== valueOf('tela.base_url')"
              size="sm"
              variant="primary"
              :disabled="!!busy"
              @click="useCommandAddress()"
            >
              tela 起来之后：把地址 {{ command.base_url }} 存进「连接」并测试
            </AppButton>
          </template>
        </div>
      </AppPanel>

      <!-- 连接 -->
      <AppPanel id="tela-connect" title="连接" :scroll="false">
        <div class="space-y-1.5 px-3 py-2">
          <label class="text-fg-3 block text-2xs">tela serve 的地址</label>
          <input v-model="form.base_url" :class="inputClass" placeholder="http://127.0.0.1:8190" />
          <label class="text-fg-3 block text-2xs">
            API Key（对应 tela 的 TELA_API_KEY；没开鉴权就留空）
          </label>
          <div class="flex gap-1">
            <input
              v-model="form.api_key"
              type="password"
              :class="inputClass"
              :placeholder="
                cfg.byKey['tela.api_key']?.has_value
                  ? `已保存 ${cfg.byKey['tela.api_key']?.masked}，留空就沿用`
                  : '没有 Key'
              "
            />
            <AppButton
              v-if="cfg.byKey['tela.api_key']?.has_value"
              size="sm"
              variant="ghost"
              :disabled="!!busy"
              @click="clearKey()"
            >
              清除 Key
            </AppButton>
          </div>
          <div class="flex flex-wrap items-center gap-1">
            <AppButton size="sm" :disabled="!!busy || !form.base_url" @click="testConnection()">
              <PlugZap :size="10" />{{ busy === 'probe' ? '测试中…' : '测试连接' }}
            </AppButton>
            <AppButton size="sm" variant="primary" :disabled="!!busy" @click="saveConnection()">
              <Save :size="10" />保存
            </AppButton>
            <span v-if="probe" class="text-fg-3 text-2xs">
              <StatusDot :status="probe.summary.ready ? 'completed' : 'running'" />
              {{ probeSummary }}
              <template v-if="probe.summary.vram_free_mb !== null">
                · 空闲显存 {{ probe.summary.vram_free_mb }} / {{ probe.summary.vram_total_mb }} MB
              </template>
              · 队列 {{ probe.summary.jobs_queued + probe.summary.jobs_in_progress }}
            </span>
          </div>
          <ErrorPanel v-if="probeError" :error="probeError" @dismiss="probeError = null" />
          <IssueList v-if="probe?.models_error" :issues="[probe.models_error]" />
          <details v-if="probe?.models.length" class="text-2xs">
            <summary class="text-fg-3 hover:text-fg-1 cursor-pointer">
              它认得的主模型（{{ probe.models.length }}）
            </summary>
            <ul class="text-fg-3 mt-1 space-y-px">
              <li v-for="m in probe.models" :key="m.id" class="break-all">
                · {{ m.id }}
                <span class="text-fg-4"
                  >{{ m.family }} · {{ m.format }} · {{ fmtBytes(m.bytes) }}</span
                >
              </li>
            </ul>
          </details>
        </div>
      </AppPanel>
    </div>

    <DirPicker
      v-model:open="picker.open"
      :start="picker.start"
      title="选择文件夹"
      confirm-label="选这个文件夹"
      @pick="onPick"
    />
  </div>
</template>
