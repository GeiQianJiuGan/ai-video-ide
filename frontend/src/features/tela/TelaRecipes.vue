<script setup lang="ts">
/**
 * 配方：Tela 这条路上的「内置工作流」。
 *
 * tela 没有图，要定的只有三样：用哪个主模型、带哪几个 LoRA、怎么采样。一份配方把这三样
 * 起个名字存下来，两种镜头（普通镜头 / 衔接与转场）各选一份。
 *
 * **一份配方分两半**，界面上也分开摆——这是 tela 的接口决定的，不是我们的偏好：
 *   · 启动时带的（LoRA、启动参数）：HTTP 上不能按请求换，只会出现在启动命令里；
 *   · 每次请求带的（主模型、采样选项）：随每个镜头发过去。
 *
 * 校验全在后端（写错了它会说该写到哪一栏），这里只把四要素错误摆出来。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { Copy, Pencil, Save, Terminal, Trash2, X } from '@lucide/vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import { ApiError } from '@/shared/api/client'
import { settingsApi } from '@/shared/api/settings'
import { telaApi, type TelaRecipe, type TelaRecipeListing } from '@/shared/api/tela'

const props = defineProps<{
  /** 主模型的候选（模型视图里的 + tela 认得的）。 */
  models: string[]
  /** LoRA 的候选（模型视图里的）。 */
  loras: string[]
}>()

const emit = defineEmits<{
  /** 选的配方变了 / 配方内容变了：父组件要重读「当前生效」。 */
  changed: []
  /** 「照这份配方生成启动命令」。 */
  command: [string]
}>()

const listing = ref<TelaRecipeListing | null>(null)
const error = ref<ApiError | null>(null)
const busy = ref(false)

/** 正在编辑的那一份。`name` 为空 = 没在编辑。 */
const draft = reactive({
  open: false,
  isNew: true,
  name: '',
  label: '',
  description: '',
  roles: ['r2v', 'flf'] as string[],
  model: '',
  loras: '',
  startup: '',
  options: '',
})

async function run<T>(task: () => Promise<T>): Promise<T | null> {
  busy.value = true
  error.value = null
  try {
    return await task()
  } catch (err) {
    if (!(err instanceof ApiError)) throw err
    error.value = err
    return null
  } finally {
    busy.value = false
  }
}

async function load(): Promise<void> {
  const out = await run(() => telaApi.recipes())
  if (out) listing.value = out
}

onMounted(load)
defineExpose({ load })

const recipes = computed(() => listing.value?.recipes ?? [])

/** 主模型下拉的候选：正在编辑的那一份已经写了一个不在列表里的名字时，照实留着它。 */
const modelChoices = computed(() =>
  draft.model && !props.models.includes(draft.model)
    ? [draft.model, ...props.models]
    : props.models,
)

function byName(name: string): TelaRecipe | undefined {
  return recipes.value.find((r) => r.name === name)
}

function selectedOf(role: string): string {
  return listing.value?.selected[role as 'r2v' | 'flf'] ?? ''
}

/** 这份配方现在被哪几种镜头用着。 */
function usedBy(recipe: TelaRecipe): string[] {
  return (listing.value?.roles ?? [])
    .filter((role) => selectedOf(role.id) === recipe.name)
    .map((role) => role.label)
}

/**
 * 两种镜头选的配方要求启动时带的东西不一样：一个 tela 进程只带得了一套。
 * 这不是错误（主模型可以按请求换），但 LoRA 换不了，必须说出来。
 */
const loraClash = computed(() => {
  const a = byName(selectedOf('r2v'))
  const b = byName(selectedOf('flf'))
  if (!a || !b || a.name === b.name) return ''
  const same =
    a.loras.join('|') === b.loras.join('|') && a.startup.join('|') === b.startup.join('|')
  if (same) return ''
  return `「${a.label}」与「${b.label}」要求启动时带的 LoRA / 参数不一样。一个 tela 进程只带得了一套：按哪份配方启动，另一种镜头就用同一套 LoRA 出片（主模型与采样选项仍然各用各的）。`
})

function lines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
}

function edit(recipe: TelaRecipe, asCopy: boolean): void {
  draft.open = true
  draft.isNew = asCopy
  draft.name = asCopy ? `my-${recipe.name.replace(/^tela\./, '')}` : recipe.name
  draft.label = asCopy ? `${recipe.label}（我的）` : recipe.label
  draft.description = recipe.description
  draft.roles = [...recipe.roles]
  draft.model = recipe.model
  draft.loras = recipe.loras.join('\n')
  draft.startup = recipe.startup.join('\n')
  draft.options = recipe.options.join('\n')
}

function create(): void {
  draft.open = true
  draft.isNew = true
  draft.name = ''
  draft.label = ''
  draft.description = ''
  draft.roles = ['r2v', 'flf']
  draft.model = ''
  draft.loras = ''
  draft.startup = ''
  draft.options = 'steps=6\ncfg=1.0'
}

async function saveDraft(): Promise<void> {
  const out = await run(() =>
    telaApi.saveRecipe(draft.name.trim(), {
      label: draft.label,
      description: draft.description,
      roles: draft.roles,
      model: draft.model.trim(),
      loras: lines(draft.loras),
      startup: lines(draft.startup),
      options: lines(draft.options),
    }),
  )
  if (!out) return
  draft.open = false
  await load()
  emit('changed')
}

async function remove(recipe: TelaRecipe): Promise<void> {
  const used = usedBy(recipe)
  const done = await run(async () => {
    // 正在用着的先从那一格退下来：留着一个指向已删配方的名字，下次生成会被入队门槛挡住。
    for (const role of listing.value?.roles ?? []) {
      if (selectedOf(role.id) === recipe.name) {
        await settingsApi.patch({ [`tela.${role.id}_recipe`]: null })
      }
    }
    await telaApi.removeRecipe(recipe.name)
    return true
  })
  if (!done) return
  await load()
  if (used.length) emit('changed')
}

function missingText(recipe: TelaRecipe): string {
  const missing = recipe.missing
  if (!missing) return ''
  const parts: string[] = []
  if (missing.model) parts.push(`主模型 ${recipe.model}`)
  parts.push(...missing.loras.map((name) => `LoRA ${name}`))
  return parts.length ? `模型视图里没有：${parts.join('、')}` : ''
}

const inputClass =
  'border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 h-6 w-full border px-1.5 text-2xs outline-none'
const areaClass = `${inputClass} h-auto py-1 font-mono`
</script>

<template>
  <div class="space-y-1.5 px-3 py-2 text-2xs">
    <p class="text-fg-4">
      配方只管「怎么采样」（步数、采样器、cfg…），主模型与 LoRA
      跟随上面节点图里选的那一份，所以换配方不用重选模型。哪种镜头用哪一份，在节点图的两个采样节点里选；入队时冻结，之后改配方不影响重试。
    </p>
    <ErrorPanel v-if="error" :error="error" @dismiss="error = null" />

    <!-- 「哪种镜头用哪一份」在上面那张节点图的两个采样节点里选，这里只管配方本身。 -->
    <p v-if="loraClash" class="text-st-review">{{ loraClash }}</p>

    <ul class="divide-line-1 border-line-1 divide-y border">
      <li v-for="r in recipes" :key="r.name" class="px-2 py-1.5">
        <div class="flex flex-wrap items-center gap-1">
          <span class="text-fg-1 text-xs">{{ r.label }}</span>
          <AppBadge :tone="r.source === 'user' ? 'accent' : 'neutral'">{{
            r.source_label
          }}</AppBadge>
          <AppBadge v-if="usedBy(r).length" tone="ok">在用：{{ usedBy(r).join('、') }}</AppBadge>
          <AppBadge v-if="r.roles.length === 1" tone="neutral">
            只用于{{ listing?.roles.find((x) => x.id === r.roles[0])?.label }}
          </AppBadge>
          <span class="ml-auto flex gap-1">
            <AppButton
              size="sm"
              variant="ghost"
              title="照这份配方的主模型、LoRA 与启动参数拼启动命令"
              @click="emit('command', r.name)"
            >
              <Terminal :size="10" />启动命令
            </AppButton>
            <AppButton v-if="r.editable" size="sm" variant="ghost" @click="edit(r, false)">
              <Pencil :size="10" />编辑
            </AppButton>
            <AppButton v-else size="sm" variant="ghost" @click="edit(r, true)">
              <Copy :size="10" />复制为我的
            </AppButton>
            <AppButton
              v-if="r.editable"
              size="sm"
              variant="danger"
              :disabled="busy"
              :title="
                usedBy(r).length ? '删掉它；正在用它的那一格会改回「不用配方」' : '删掉这份配方'
              "
              @click="remove(r)"
            >
              <Trash2 :size="10" />
            </AppButton>
          </span>
        </div>
        <p v-if="r.description" class="text-fg-4 mt-0.5">{{ r.description }}</p>
        <dl class="mt-0.5 grid grid-cols-[5.5rem_1fr] gap-x-2 gap-y-px">
          <dt class="text-fg-4">每次请求带</dt>
          <dd class="text-fg-2 font-mono break-all">
            {{
              [r.model ? `model=${r.model}` : '', ...r.options].filter(Boolean).join('  ') || '—'
            }}
          </dd>
          <template v-if="r.loras.length || r.startup.length">
            <dt class="text-fg-4">启动时带</dt>
            <dd class="text-fg-2 font-mono break-all">
              {{ [...r.loras.map((x) => `lora=${x}`), ...r.startup].join('  ') }}
            </dd>
          </template>
        </dl>
        <p v-if="missingText(r)" class="text-st-review mt-0.5">{{ missingText(r) }}</p>
      </li>
    </ul>

    <AppButton v-if="!draft.open" size="sm" @click="create()">新建配方</AppButton>

    <div v-if="draft.open" class="border-accent/40 space-y-1 border p-2">
      <div class="flex items-center">
        <span class="text-fg-1 text-xs">{{ draft.isNew ? '新建配方' : `编辑 ${draft.name}` }}</span>
        <AppButton size="sm" variant="ghost" class="ml-auto" @click="draft.open = false">
          <X :size="10" />取消
        </AppButton>
      </div>
      <div class="grid grid-cols-[6.5rem_1fr] items-start gap-1">
        <label class="text-fg-3 pt-1">配方名</label>
        <input
          v-model="draft.name"
          :class="inputClass"
          :disabled="!draft.isNew"
          placeholder="小写字母 / 数字 / 短横线，例如 eros-8step"
        />
        <label class="text-fg-3 pt-1">显示名</label>
        <input v-model="draft.label" :class="inputClass" placeholder="例如 Eros 8 步" />
        <label class="text-fg-3 pt-1">说明</label>
        <input
          v-model="draft.description"
          :class="inputClass"
          placeholder="什么时候用它（可留空）"
        />
        <label class="text-fg-3 pt-1">适用</label>
        <div class="flex gap-3 pt-1">
          <label
            v-for="role in listing?.roles ?? []"
            :key="role.id"
            class="text-fg-2 flex items-center gap-1"
          >
            <input v-model="draft.roles" type="checkbox" :value="role.id" />{{ role.label }}
          </label>
        </div>
        <label class="text-fg-3 pt-1">主模型</label>
        <select v-model="draft.model" :class="inputClass">
          <option value="">跟随上面「模型与 LoRA」里选的（推荐）</option>
          <option v-for="name in modelChoices" :key="name" :value="name">{{ name }}</option>
        </select>
        <label class="text-fg-3 pt-1"
          >采样选项<span class="text-fg-4 block">每次请求带</span></label
        >
        <textarea
          v-model="draft.options"
          rows="4"
          :class="areaClass"
          placeholder="每行一个 key=value，例如&#10;steps=8&#10;sampler=euler&#10;cfg=1.0&#10;shift=12/3"
        />
      </div>
      <details :open="Boolean(draft.loras || draft.startup)">
        <summary class="text-fg-3 hover:text-fg-1 cursor-pointer">
          高级：这份配方单独指定 LoRA / 启动参数（一般不用填，留空就跟随「模型与 LoRA」）
        </summary>
        <div class="mt-1 grid grid-cols-[6.5rem_1fr] items-start gap-1">
          <label class="text-fg-3 pt-1">LoRA<span class="text-fg-4 block">启动时带</span></label>
          <textarea
            v-model="draft.loras"
            rows="2"
            :class="areaClass"
            placeholder="每行一个 文件名:强度；不带任何 LoRA 写 none"
          />
          <label class="text-fg-3 pt-1"
            >启动参数<span class="text-fg-4 block">启动时带</span></label
          >
          <textarea
            v-model="draft.startup"
            rows="2"
            :class="areaClass"
            placeholder="每行一个 key=value，例如&#10;quant=dit=w4a8&#10;vram-budget=12gb"
          />
        </div>
      </details>
      <AppButton size="sm" variant="primary" :disabled="busy" @click="saveDraft()">
        <Save :size="10" />保存配方
      </AppButton>
    </div>
  </div>
</template>
