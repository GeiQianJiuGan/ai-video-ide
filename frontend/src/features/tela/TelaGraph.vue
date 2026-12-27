<script setup lang="ts">
/**
 * 出片管线：把「用哪个主模型 → 叠哪几个 LoRA → 怎么采样 → 交给 tela」画成一张节点图。
 *
 * 样子照 ComfyUI 的节点来（标题栏、左右两侧的接口、节点之间的连线），但它**不是一张可以乱接的
 * 图**：tela 自己实现了整条管线，能定的就是这几样，所以节点与连线是固定的，只有节点里的
 * 控件可以动。这样既看得清「数据是怎么流过去的」，又不会接出一张 tela 跑不了的图。
 *
 *   主模型 ──▶ LoRA 栈（多选）──▶ 采样 · 普通镜头 ──▶ Tela 引擎
 *                              └─▶ 采样 · 衔接与转场 ─┘
 *
 * 主模型与 LoRA 是共用的一份（改完点「保存」）；两个采样节点各选一份配方（选了就存）。
 * LoRA 只能在启动 tela 时带上，所以改了 LoRA 之后引擎节点上会提示「用新命令重启」。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { PlugZap, Save, Search, Terminal, X } from '@lucide/vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import type { TelaModelRow, TelaRecipe, TelaRecipeListing } from '@/shared/api/tela'

const props = defineProps<{
  info: TelaRecipeListing | null
  /** tela 认得的主模型（连上之后才有）：有它就只列它，并带出量化格式与大小。 */
  known: TelaModelRow[]
  connection: { tone: 'ok' | 'warn' | 'fail'; text: string }
  address: string
  busy: boolean
}>()

const emit = defineEmits<{
  save: [{ model: string; loras: string[] }]
  select: [role: string, name: string]
  command: []
  probe: []
  recipes: []
}>()

interface LoraRow {
  file: string
  strength: number
  mode: string
}

const model = ref('')
const rows = ref<LoraRow[]>([])
const search = ref('')
/** 这次打开页面之后存过 LoRA 的改动：tela 还带着旧的那一套，要重启才生效。 */
const needRestart = ref(false)

function parse(line: string): LoraRow {
  const [file = '', strength = '1', mode = ''] = line.split(':')
  const value = Number(strength)
  return { file, strength: Number.isFinite(value) ? value : 1, mode }
}

function format(row: LoraRow): string {
  return [row.file, String(row.strength), row.mode].filter((part) => part !== '').join(':')
}

const savedLoras = computed(() =>
  (props.info?.defaults.loras ?? []).filter((x) => x.toLowerCase() !== 'none'),
)

// 只在「存下来的那一份」真的变了时才重置草稿：选配方也会重读 info，不该冲掉没保存的改动。
watch(
  () => JSON.stringify(props.info?.defaults ?? null),
  () => {
    model.value = props.info?.defaults.model ?? ''
    rows.value = savedLoras.value.map(parse)
  },
  { immediate: true },
)

const modelChoices = computed(() => {
  const base = props.known.length
    ? props.known.map((m) => m.id)
    : (props.info?.choices.models ?? [])
  return model.value && !base.includes(model.value) ? [model.value, ...base] : base
})

const modelMeta = computed(() => {
  const row = props.known.find((m) => m.id === model.value)
  if (!row) return ''
  return [row.family.toUpperCase(), row.format, `${(row.bytes / 1024 ** 3).toFixed(1)} GB`]
    .filter(Boolean)
    .join(' · ')
})

const loraChoices = computed(() => props.info?.choices.loras ?? [])
const visibleLoras = computed(() => {
  const key = search.value.trim().toLowerCase()
  return key ? loraChoices.value.filter((n) => n.toLowerCase().includes(key)) : loraChoices.value
})

function picked(name: string): boolean {
  return rows.value.some((r) => r.file === name)
}

function toggle(name: string): void {
  const at = rows.value.findIndex((r) => r.file === name)
  if (at >= 0) rows.value.splice(at, 1)
  else rows.value.push({ file: name, strength: 1, mode: '' })
}

const current = computed(() => rows.value.map(format))
const lorasChanged = computed(() => current.value.join('\n') !== savedLoras.value.join('\n'))
const dirty = computed(
  () => model.value !== (props.info?.defaults.model ?? '') || lorasChanged.value,
)

function save(): void {
  if (lorasChanged.value) needRestart.value = true
  emit('save', { model: model.value, loras: current.value })
}

function command(): void {
  needRestart.value = false
  emit('command')
}

// --- 采样节点 ---

const SAMPLERS = [
  { role: 'r2v', title: '采样 · 普通镜头' },
  { role: 'flf', title: '采样 · 衔接与转场' },
] as const

function selectedOf(role: string): string {
  return props.info?.selected[role as 'r2v' | 'flf'] ?? ''
}

function recipeOf(role: string): TelaRecipe | undefined {
  return props.info?.recipes.find((r) => r.name === selectedOf(role))
}

function optionsFor(role: string): TelaRecipe[] {
  return (props.info?.recipes ?? []).filter((r) => r.roles.includes(role))
}

// --- 连线：照接口的实际位置画，窗口变了 / 节点长高了都重算 ---

const canvas = ref<HTMLElement | null>(null)
const wires = ref<string[]>([])
const LINKS: [string, string][] = [
  ['model-out', 'lora-in'],
  ['lora-out', 'r2v-in'],
  ['lora-out', 'flf-in'],
  ['r2v-out', 'engine-in'],
  ['flf-out', 'engine-in'],
]

function redraw(): void {
  const box = canvas.value
  if (!box) return
  const base = box.getBoundingClientRect()
  const at = (name: string): { x: number; y: number } | null => {
    const el = box.querySelector(`[data-socket="${name}"]`)
    if (!el) return null
    const r = el.getBoundingClientRect()
    return { x: r.left + r.width / 2 - base.left, y: r.top + r.height / 2 - base.top }
  }
  wires.value = LINKS.flatMap(([from, to]) => {
    const p = at(from)
    const q = at(to)
    if (!p || !q) return []
    const dx = Math.max(28, Math.abs(q.x - p.x) / 2)
    return [`M ${p.x} ${p.y} C ${p.x + dx} ${p.y}, ${q.x - dx} ${q.y}, ${q.x} ${q.y}`]
  })
}

let observer: ResizeObserver | null = null
onMounted(() => {
  redraw()
  if (canvas.value && typeof ResizeObserver !== 'undefined') {
    // 画布本身和每个节点都盯着：一个节点长高了（多选了几个 LoRA、冒出一句提示），
    // 旁边垂直居中的节点会跟着挪位置，而画布的尺寸可能一点没变。
    observer = new ResizeObserver(() => redraw())
    observer.observe(canvas.value)
    canvas.value.querySelectorAll('.tela-node').forEach((node) => observer?.observe(node))
  }
})
onBeforeUnmount(() => observer?.disconnect())
watch(
  [rows, () => props.info, search, dirty, needRestart, () => props.connection, () => props.address],
  () => void nextTick(redraw),
  { deep: true },
)

const fieldClass =
  'border-line-1 bg-base-1 text-fg-1 focus:border-accent/60 h-6 w-full border px-1.5 text-2xs outline-none'
</script>

<template>
  <div class="text-2xs">
    <div class="border-line-1 flex flex-wrap items-center gap-2 border-b px-3 py-1.5">
      <span class="text-fg-4 min-w-0 flex-1">
        从左到右就是一个镜头的出片过程。主模型与 LoRA
        所有配方共用；节点和连线是固定的，改的是节点里的选项。
      </span>
      <span v-if="lorasChanged" class="text-st-review">LoRA 改了，保存后要重启 tela</span>
      <span v-else-if="dirty" class="text-st-review">有改动还没保存</span>
      <AppButton size="sm" variant="primary" :disabled="busy || !dirty" @click="save()">
        <Save :size="10" />保存
      </AppButton>
    </div>

    <div ref="canvas" class="tela-canvas relative overflow-x-auto p-4">
      <svg class="pointer-events-none absolute inset-0 h-full w-full">
        <path
          v-for="(d, i) in wires"
          :key="i"
          :d="d"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          class="text-accent/60"
        />
      </svg>

      <div
        class="relative grid min-w-[50rem] grid-cols-[minmax(11rem,1fr)_minmax(14rem,1.3fr)_minmax(12rem,1fr)_minmax(10rem,0.8fr)] items-start gap-5"
      >
        <!-- 主模型 -->
        <section class="tela-node">
          <header class="tela-node-title bg-[#4a3a78]">主模型</header>
          <span data-socket="model-out" class="tela-socket -right-1.5 bg-[#a78bfa]" title="MODEL" />
          <div class="space-y-1 p-2">
            <select v-model="model" :class="fieldClass" :disabled="busy">
              <option value="">不指定（用 tela 启动时加载的那个）</option>
              <option v-for="name in modelChoices" :key="name" :value="name">{{ name }}</option>
            </select>
            <p v-if="modelMeta" class="text-fg-3">{{ modelMeta }}</p>
            <p v-if="!modelChoices.length" class="text-st-review">
              还没有可选的主模型：先导入模型并同步模型视图。
            </p>
            <p v-else-if="!known.length" class="text-fg-4">
              连上 tela 后这里只列它认得的 H3 主模型。
            </p>
          </div>
        </section>

        <!-- LoRA 栈：多选 -->
        <section class="tela-node">
          <header class="tela-node-title bg-[#1f5f5b]">
            LoRA 栈
            <span class="text-fg-3 ml-1 font-normal">已选 {{ rows.length }}</span>
          </header>
          <span data-socket="lora-in" class="tela-socket -left-1.5 bg-[#a78bfa]" title="MODEL" />
          <span data-socket="lora-out" class="tela-socket -right-1.5 bg-[#a78bfa]" title="MODEL" />
          <div class="space-y-1.5 p-2">
            <div v-for="row in rows" :key="row.file" class="border-line-1 bg-base-1 border p-1">
              <div class="flex items-center gap-1">
                <span class="text-fg-1 min-w-0 flex-1 truncate" :title="row.file">{{
                  row.file
                }}</span>
                <button
                  class="text-fg-4 hover:text-st-failed"
                  title="移出"
                  @click="toggle(row.file)"
                >
                  <X :size="11" />
                </button>
              </div>
              <div class="mt-0.5 flex items-center gap-1">
                <input
                  v-model.number="row.strength"
                  type="range"
                  min="0"
                  max="1.5"
                  step="0.05"
                  class="accent-accent min-w-0 flex-1"
                  :disabled="busy"
                />
                <input
                  v-model.number="row.strength"
                  type="number"
                  step="0.05"
                  class="border-line-1 bg-base-2 text-fg-1 h-5 w-12 border px-1 outline-none"
                  :disabled="busy"
                />
                <select
                  v-model="row.mode"
                  class="border-line-1 bg-base-2 text-fg-1 h-5 border outline-none"
                  :disabled="busy"
                  title="fold：加载时并进权重（INT8 / BF16 主模型）；branch：运行时旁路（INT4 / NVFP4 主模型要用它）"
                >
                  <option value="">自动</option>
                  <option value="fold">fold</option>
                  <option value="branch">branch</option>
                </select>
              </div>
            </div>
            <p v-if="!rows.length" class="text-fg-4">没选 LoRA：主模型直接进采样。</p>

            <div class="border-line-1 border">
              <label class="border-line-1 flex items-center gap-1 border-b px-1.5">
                <Search :size="10" class="text-fg-4 shrink-0" />
                <input
                  v-model="search"
                  class="text-fg-1 placeholder:text-fg-4 h-6 min-w-0 flex-1 bg-transparent outline-none"
                  :placeholder="`在 ${loraChoices.length} 个 LoRA 里找`"
                />
              </label>
              <ul class="max-h-40 overflow-auto">
                <li v-for="name in visibleLoras" :key="name">
                  <label
                    class="hover:bg-base-1 flex cursor-pointer items-center gap-1.5 px-1.5 py-0.5"
                    :class="picked(name) ? 'text-fg-1' : 'text-fg-3'"
                  >
                    <input
                      type="checkbox"
                      :checked="picked(name)"
                      :disabled="busy"
                      @change="toggle(name)"
                    />
                    <span class="min-w-0 truncate" :title="name">{{ name }}</span>
                  </label>
                </li>
                <li v-if="!visibleLoras.length" class="text-fg-4 px-1.5 py-1">
                  {{ loraChoices.length ? '没有匹配的' : '模型视图里还没有 LoRA' }}
                </li>
              </ul>
            </div>
          </div>
        </section>

        <!-- 两个采样节点 -->
        <div class="space-y-6">
          <section v-for="s in SAMPLERS" :key="s.role" class="tela-node">
            <header class="tela-node-title bg-[#6b4a1e]">{{ s.title }}</header>
            <span
              :data-socket="`${s.role}-in`"
              class="tela-socket -left-1.5 bg-[#a78bfa]"
              title="MODEL"
            />
            <span
              :data-socket="`${s.role}-out`"
              class="tela-socket -right-1.5 bg-[#fbbf24]"
              title="VIDEO"
            />
            <div class="space-y-1 p-2">
              <select
                :value="selectedOf(s.role)"
                :class="fieldClass"
                :disabled="busy"
                @change="emit('select', s.role, ($event.target as HTMLSelectElement).value)"
              >
                <option value="">不用配方（照 tela 启动时的设置）</option>
                <option v-for="r in optionsFor(s.role)" :key="r.name" :value="r.name">
                  {{ r.label }} · {{ r.source_label }}
                </option>
                <option v-if="selectedOf(s.role) && !recipeOf(s.role)" :value="selectedOf(s.role)">
                  {{ selectedOf(s.role) }}（已经不在了）
                </option>
              </select>
              <div class="flex flex-wrap gap-1">
                <span
                  v-for="o in recipeOf(s.role)?.options ?? []"
                  :key="o"
                  class="border-line-2 text-fg-2 max-w-full truncate border px-1 font-mono"
                  :title="o"
                >
                  {{ o }}
                </span>
              </div>
              <p v-if="recipeOf(s.role)?.model" class="text-fg-4 break-all">
                这份配方单独指定了主模型：{{ recipeOf(s.role)?.model }}
              </p>
              <button class="text-accent" @click="emit('recipes')">管理配方…</button>
            </div>
          </section>
        </div>

        <!-- Tela 引擎 -->
        <section class="tela-node self-center">
          <header class="tela-node-title bg-[#1d5c3a]">Tela 引擎</header>
          <span data-socket="engine-in" class="tela-socket -left-1.5 bg-[#fbbf24]" title="VIDEO" />
          <div class="space-y-1 p-2">
            <AppBadge :tone="connection.tone">{{ connection.text }}</AppBadge>
            <p v-if="address" class="text-fg-3 break-all">{{ address }}</p>
            <p v-if="needRestart" class="text-st-review">
              LoRA 换过了：用新的启动命令重启 tela 后才生效。
            </p>
            <div class="flex flex-wrap gap-1">
              <AppButton size="sm" :disabled="busy || dirty" @click="command()">
                <Terminal :size="10" />启动命令
              </AppButton>
              <AppButton size="sm" variant="ghost" :disabled="busy" @click="emit('probe')">
                <PlugZap :size="10" />测试
              </AppButton>
            </div>
            <p v-if="dirty" class="text-fg-4">先保存，再生成启动命令。</p>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.tela-canvas {
  background-color: var(--color-base-0, #0e1116);
  background-image: radial-gradient(rgb(255 255 255 / 7%) 1px, transparent 1px);
  background-size: 16px 16px;
}

.tela-node {
  position: relative;
  border: 1px solid var(--color-line-2, #2d3540);
  border-radius: 6px;
  background-color: var(--color-base-2, #171c23);
  box-shadow: 0 4px 14px rgb(0 0 0 / 35%);
}

.tela-node-title {
  border-radius: 5px 5px 0 0;
  padding: 3px 8px;
  color: #f3f4f6;
  font-size: 11px;
  font-weight: 600;
}

.tela-socket {
  position: absolute;
  top: 5px;
  width: 11px;
  height: 11px;
  border: 2px solid var(--color-base-0, #0e1116);
  border-radius: 9999px;
}
</style>
