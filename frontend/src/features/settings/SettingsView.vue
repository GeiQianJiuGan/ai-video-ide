<script setup lang="ts">
/**
 * 设置页：可写配置 + 外部依赖状态。
 *
 * 四条约定写在这里，因为它们是「绝不静默失败」在配置页的具体样子：
 *
 *   1. 每一项都标出**值是从哪来的**（配置文件 / 环境变量 / 默认）——排查时唯一有用的信息；
 *   2. 「测试连接」失败显示后端给的四要素错误，**不是一个红叉**；
 *   3. API Key 输入框永远是空的（后端不回明文），敲了才提交；要清除有专门的按钮；
 *   4. **「自动获取」是按 `field.fetch` 画的**，不在这里硬编码「模型这一项特殊」；协议的
 *      默认地址 / 要不要密钥 / 支不支持工具也全部来自后端的协议表，前端不抄一份。
 *   5. **系统提示词（`kind === 'text'`）的内置文案只有后端一份**：灰字占位与「填入内置默认」
 *      都读 `field.builtin`，这一页绝不抄第二份文案。
 *
 * Workflow 绑定页是高级路径（工程的调用方式选了「ComfyUI 工作流绑定」才需要它），
 * 入口收在最后的折叠区里。
 *
 * 左栏那一级菜单见下面 `sections` 那段：设置面板已经十几块，靠滚轮找一组是在碰运气。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  Check,
  ChevronRight,
  Download,
  FileText,
  GraduationCap,
  PlugZap,
  RefreshCw,
  RotateCcw,
  Save,
} from '@lucide/vue'
import AppPanel from '@/shared/ui/AppPanel.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import StatusDot from '@/shared/ui/StatusDot.vue'
import PresetDefaults from '@/shared/ui/PresetDefaults.vue'
import EffectiveConfig from '@/shared/ui/EffectiveConfig.vue'
import { SOURCE_LABEL, type SettingField, type SettingGroup } from '@/shared/api/settings'
import { useSessionStore } from '@/stores/session'
import { useSettingsStore } from '@/stores/settings'
import { useSystemStore } from '@/stores/system'
import { useTourStore } from '@/stores/tour'

const cfg = useSettingsStore()
const session = useSessionStore()
const sys = useSystemStore()
const tour = useTourStore()

const DEP_TITLE: Record<string, string> = {
  ffmpeg: 'FFmpeg — 抽帧 / 代理转码 / 导出',
  comfyui: 'ComfyUI — 视频与图像生成',
  tela: 'Tela — MiniMax H3 本地引擎（只连外部地址）',
  llm: 'LLM — AI 协作（可选，非必需）',
}

const GROUP_HINT: Record<string, string> = {
  llm: '给「幕」页面的 AI 协作栏用。不配也行——手动编排能走完全程。',
  prompt:
    '「AI 拆出来的场景不够好」多半是这段话不够好，所以它可改。留空 = 用内置默认；JSON 输出形状由系统始终追加，改不坏。',
  video:
    'comfy_preset 直接连 ComfyUI 并按节点标题注参数，模型端的图由模型端维护；http_api 走通用合同。',
  image:
    '角色四视图 / 地点参考图 / 道具图 / 镜头首末帧候选走这一族。不配也行——素材图照旧可以手动上传，只是 AI 那条「顺带出一张图」会跳过并说明原因。',
  comfy: 'comfy_preset 方式下的目标地址，同时也是节点探测与状态栏用的那一个。',
  director:
    '前几项只改「谁按下那一下」：写工具照旧永不落库，落库照旧走同一份实现。免确认开着时协作栏产出的提案在同一个请求里直接落库（右栏不再有待审的卡），「一键全流程」也要它开着才能跑。后两项管长任务：一轮最多往返几次、发给模型的对话最多多长——超了会把早先几轮折成一份进度摘要，不会让任务断掉。',
  scene: '一幕里挂多少个人物 / 地点小节点的上限。prompt 是必填的那一个，不受它限制。',
  runtime: '并发数与 FFmpeg。FFmpeg 留空或裸名字表示用应用自带的那份。',
}

function groupHint(id: string): string {
  if (id === 'video' && session.can.tela) {
    return 'comfy_preset 直接连 ComfyUI 并按节点标题注参数，模型端的图由模型端维护；http_api 走通用合同；tela 交给外部运行的 tela serve，不需要工作流。'
  }
  return GROUP_HINT[id] ?? ''
}

/** 哪一组下面挂「测试连接」。 */
const PROBE_OF: Record<string, 'llm' | 'video' | 'image'> = {
  llm: 'llm',
  video: 'video',
  image: 'image',
}

/**
 * 一级菜单里那几块**不是设置字段**的面板：id → 标题，键的顺序就是它们在模板里的顺序。
 * 面板标题也读这张表——两处各写一份的话，改了标题菜单里指的还是旧名字。
 */
const EXTRA_TITLE = {
  presets: '默认预设（每种用途用哪一份图）',
  deps: '外部依赖',
  advanced: '高级路径',
  events: '实时事件（最近 200 条）',
} as const

/** 顶上那张「当前生效」表的标题（菜单与面板共用一份字）。 */
const EFFECTIVE_TITLE = '当前生效（现在到底用的是什么）'

const advanced = ref(false)
/** 保存之后那张表要重算：它说的就是「这些设置合起来会怎样」。 */
const effectiveTable = ref<{ load: () => Promise<void> } | null>(null)

/**
 * 左栏那一级菜单。设置已经十几块面板，靠滚轮找「出图那一族在哪」是在碰运气。
 *
 * 三个取舍：
 *
 *   1. **菜单项 = `cfg.groups` + `EXTRA_TITLE`**：分组与标题是后端给的，这里不抄第二份，
 *      后端加一组设置菜单里就自动多一项；
 *   2. **只滚动，不切换**：所有面板照旧全部渲染。做成 Tab 会把「保存」那一排也关进某一个
 *      分区里，而浏览器的 Ctrl+F 再也搜不到别的分区里那一项；
 *   3. **菜单上标出哪一组有没保存的改动**：这一页的保存是显式的，改完一项滚到别处，
 *      那个「未保存」徽标就跟着看不见了（硬约束 4：待办不藏起来）。
 *
 * 滚动只滚右栏那一层（`scrollIntoView` 会把外层一起滚），算法与分镜板的幕锚点同一套：
 * 滚动容器上加 `relative`，于是 `offsetTop` 就是相对它的偏移。
 */
const scroller = ref<HTMLElement | null>(null)
const sectionEls = ref<Record<string, HTMLElement | null>>({})
const active = ref('')

/** 还有字段可填的那几组。整组都归别处管的（二次处理只有一份预设）不画一块空面板。 */
const groups = computed<SettingGroup[]>(() => cfg.groups.filter((g) => cfg.fieldsOf(g.id).length))

const sections = computed<SettingGroup[]>(() => [
  { id: 'effective', title: EFFECTIVE_TITLE },
  ...groups.value,
  ...Object.entries(EXTRA_TITLE).map(([id, title]) => ({ id, title })),
])

/** 每一组里有几项改了还没保存。键从字段自己的 `group` 来，这里不猜「哪个键属于哪一组」。 */
const dirtyOf = computed<Record<string, number>>(() => {
  const out: Record<string, number> = {}
  for (const key of cfg.dirtyKeys) {
    const group = cfg.byKey[key]?.group
    if (group) out[group] = (out[group] ?? 0) + 1
  }
  return out
})

/** 面板是组件，函数式 ref 收到的是实例而不是 DOM 节点，所以要取它的根节点。 */
function setSection(id: string, el: unknown): void {
  const node = el instanceof HTMLElement ? el : ((el as { $el?: unknown } | null)?.$el ?? null)
  sectionEls.value[id] = node instanceof HTMLElement ? node : null
}

function topOf(el: HTMLElement, box: HTMLElement): number {
  return el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop
}

function jump(id: string): void {
  const box = scroller.value
  const el = sectionEls.value[id]
  if (!box || !el) return
  box.scrollTo({ top: Math.max(0, topOf(el, box) - 12), behavior: 'smooth' })
  active.value = id
}

/** 滚到哪一块了：菜单要跟着高亮，否则长页面里不知道自己在哪。 */
function onScroll(): void {
  const box = scroller.value
  if (!box) return
  const list = sections.value
  // 滚到底那一下要单独算：末尾那几块加起来还没一屏高（生成预设 / 外部依赖 / 高级路径 /
  // 实时事件），它们的顶边**永远滚不到视口顶上来**，按「顶边过没过」算的话点了「生成预设」
  // 会被随后的滚动事件弹到「运行」或「实时事件」上——看着就是点了 A 却选中 D。
  // 所以到底时先认已经选中的那一块：只要它还露在视口里就保持不动，都不露了才落到最后一块。
  // `scrollTop > 0` 那个条件是给「内容还不够一屏」兜底的（此时一开页就算「到底」），
  // 那种情况下第一块才是对的。
  if (box.scrollTop > 0 && box.scrollTop + box.clientHeight >= box.scrollHeight - 4) {
    const cur = sectionEls.value[active.value]
    if (cur && topOf(cur, box) + cur.offsetHeight > box.scrollTop) return
    active.value = list[list.length - 1]?.id ?? ''
    return
  }
  let current = ''
  for (const sec of list) {
    const el = sectionEls.value[sec.id]
    if (!el) continue
    if (topOf(el, box) - 36 <= box.scrollTop) current = sec.id
    else break
  }
  active.value = current || list[0]?.id || ''
}

watch(
  () => cfg.savedAt,
  () => void effectiveTable.value?.load(),
)

onMounted(async () => {
  await cfg.load().catch(() => {})
  await nextTick()
  onScroll()
})

function tone(field: SettingField): 'accent' | 'neutral' {
  return field.source === 'file' ? 'accent' : 'neutral'
}

/**
 * 「自动获取」按的是哪一族的协议。
 *
 * `field.fetch` 同时就是设置里的键前缀（`llm` / `image`），所以这里不写第二张
 * 「哪一项属于哪一族」的表——后端加一族只多一个 `fetch` 值，这一页一行不用改。
 * 两族的协议行形状不一样（LLM 有 `supports_tools`，出图有 `supports_refs`），
 * 只取这里真正要用的那三个字段。
 */
function protoOf(field: SettingField): { name: string; label: string; models_hint: string } | null {
  return field.fetch === 'image' ? cfg.draftImageProtocol : cfg.draftProtocol
}

/** 没选协议时按不动这个按钮——理由写进 tooltip，不画一个点了没反应的按钮。 */
function canFetch(field: SettingField): boolean {
  const proto = protoOf(field)
  return Boolean(proto && proto.name !== 'none')
}

function fetchTitle(field: SettingField): string {
  const proto = protoOf(field)
  if (!proto || proto.name === 'none') return '先在上面选一个协议，再来自动获取模型列表'
  return `列出 ${proto.label} 上可用的模型（${proto.models_hint}）`
}

/**
 * 把内置默认那一段填进输入框——给「我想在它基础上改」用。
 *
 * 它和右边那个「恢复内置默认」**不是一回事**：填进来再保存会存成一份覆盖（来源变成配置文件），
 * 而「恢复内置默认」是清除覆盖、回到代码里那一份。文案只有后端一份（`field.builtin`）。
 */
function fillBuiltin(field: SettingField): void {
  cfg.draft[field.key] = field.builtin
}
</script>
<template>
  <div class="flex min-h-0 flex-1">
    <!--
      一级菜单：**只跳转，不切换视图**（面板照旧全部渲染，理由见 script 里 `sections` 那段）。
      项与标题全部来自 `sections`，这一栏里一个分组名都不写死。
    -->
    <!-- 这一页里的 `data-tour` 是新手引导圈按钮用的锚点（`features/tour/chapters.ts`） -->
    <nav
      class="border-line-1 bg-base-1 flex w-52 shrink-0 flex-col gap-0.5 overflow-y-auto border-r p-2.5"
      data-tour="settings-nav"
    >
      <span
        class="text-fg-4 mb-1.5 px-2.5 text-2xs font-medium tracking-wider uppercase select-none"
      >
        设置分区
      </span>
      <button
        v-for="sec in sections"
        :key="sec.id"
        type="button"
        class="flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors"
        :class="
          active === sec.id
            ? 'bg-accent-dim/75 text-accent font-medium'
            : 'text-fg-3 hover:text-fg-1 hover:bg-base-2'
        "
        :title="`滚动到「${sec.title}」`"
        @click="jump(sec.id)"
      >
        <span class="min-w-0 flex-1 truncate">{{ sec.title }}</span>
        <!-- 这一组有几项还没保存：改完滚到别处，那个「未保存」徽标就看不见了 -->
        <span
          v-if="dirtyOf[sec.id]"
          class="bg-st-review/15 text-st-review shrink-0 rounded-full px-1.5 py-0.5 text-[10px] leading-none font-medium"
        >
          <span class="tnum">{{ dirtyOf[sec.id] }}</span>
        </span>
      </button>
    </nav>

    <div ref="scroller" class="relative min-h-0 min-w-0 flex-1 overflow-auto" @scroll="onScroll()">
      <div class="mx-auto max-w-4xl space-y-3 px-5 pt-4 pb-3">
        <ErrorPanel :error="cfg.lastError" @dismiss="cfg.clearError()" />

        <!-- 引导的入口之一（另两个是标题栏与命令面板）：直接从讲这一页的那一节开始 -->
        <div
          class="border-accent/25 bg-accent-dim/25 flex items-center gap-3 rounded-md border px-4 py-2.5"
        >
          <span class="text-fg-2 min-w-0 flex-1 text-xs leading-relaxed">
            不确定先配哪几项？新手引导会把这一页上要动的地方一个个圈出来：视频生成 → LLM → 保存 →
            默认预设。
          </span>
          <AppButton size="sm" @click="tour.goChapter('service', 'settings-nav')">
            <GraduationCap :size="12" />圈给我看
          </AppButton>
        </div>

        <!-- 当前生效：把下面十几组设置合起来说一遍——走哪条路、连的是哪儿、绑了什么、缺什么 -->
        <AppPanel
          :ref="(el) => setSection('effective', el)"
          :title="EFFECTIVE_TITLE"
          :scroll="false"
        >
          <EffectiveConfig ref="effectiveTable" @jump="jump" />
        </AppPanel>

        <!-- 可写配置：一组一块 -->
        <AppPanel
          v-for="group in groups"
          :key="group.id"
          :ref="(el) => setSection(group.id, el)"
          :title="group.title"
          :data-tour="`settings-${group.id}`"
        >
          <template #actions>
            <AppButton
              v-if="PROBE_OF[group.id]"
              size="sm"
              :disabled="cfg.probes[PROBE_OF[group.id]!].busy"
              @click="cfg.probe(PROBE_OF[group.id]!)"
            >
              <PlugZap :size="12" />{{
                cfg.probes[PROBE_OF[group.id]!].busy ? '探测中…' : '测试连接'
              }}
            </AppButton>
          </template>

          <p
            v-if="groupHint(group.id)"
            class="text-fg-3 border-line-1 bg-base-2/35 border-b px-4 py-2 text-2xs leading-relaxed"
          >
            {{ groupHint(group.id) }}
            <!-- Tela 的地址、模型与视图全归「Tela 引擎」页（`managed="tela"`），这里只指个路 -->
            <RouterLink
              v-if="group.id === 'video' && session.can.tela"
              :to="{ name: 'tela' }"
              class="text-accent ml-1 font-medium whitespace-nowrap hover:underline"
            >
              去「Tela 引擎」页配 tela
            </RouterLink>
          </p>
          <!-- 协议的能力说明来自后端的协议表：加一个协议不用改这一页 -->
          <p
            v-if="group.id === 'llm' && cfg.draftProtocol && cfg.draftProtocol.name !== 'none'"
            class="text-fg-3 border-line-1 bg-base-2/25 border-b px-4 py-2 text-2xs leading-relaxed"
          >
            <strong class="text-fg-2 font-medium">{{ cfg.draftProtocol.label }}</strong> ·
            <span class="text-fg-2 font-mono">
              {{ cfg.draftProtocol.default_base_url || '无默认地址' }}
            </span>
            （地址留空即用它）·
            {{ cfg.draftProtocol.needs_key ? '需要 API Key' : '不需要 API Key（本机端）' }} ·
            {{
              cfg.draftProtocol.supports_tools
                ? '支持多轮工具调用'
                : '不支持工具调用 —— AI 协作会退化成一次性产出提案，提案形状完全一样'
            }}
          </p>
          <!--
          出图那一族的同一句话，读的是同一张协议表的另一半。
          `wants_preset` / `supports_refs` 是这一族才有的两件事：前者说「还得指一份 T2I 图」，
          后者说「这个端收不了参考图，带了只会降级并写进账单的 warnings」。
        -->
          <p
            v-if="
              group.id === 'image' &&
              cfg.draftImageProtocol &&
              cfg.draftImageProtocol.name !== 'none'
            "
            class="text-fg-3 border-line-1 bg-base-2/25 border-b px-4 py-2 text-2xs leading-relaxed"
          >
            <strong class="text-fg-2 font-medium">{{ cfg.draftImageProtocol.label }}</strong> ·
            <span class="text-fg-2 font-mono">
              {{ cfg.draftImageProtocol.default_base_url || '无默认地址' }}
            </span>
            （地址留空即用它）·
            {{ cfg.draftImageProtocol.needs_key ? '需要 API Key' : '不需要 API Key（本机端）' }} ·
            {{
              cfg.draftImageProtocol.supports_refs
                ? '能收参考图'
                : '收不了参考图 —— 带了也只会降级，账单里会把跳过哪几张写出来'
            }}
            {{
              cfg.draftImageProtocol.wants_preset
                ? ' · 还要在下面的预设列表里给出图指一份 T2I 图'
                : ''
            }}
          </p>

          <ul class="divide-line-1 divide-y">
            <li
              v-for="field in cfg.fieldsOf(group.id)"
              :key="field.key"
              class="hover:bg-base-2/25 px-4 py-2.5 transition-colors"
            >
              <!-- 长文本（系统提示词）：整行一个 textarea，标签与按钮摆在上面那一行 -->
              <template v-if="field.kind === 'text'">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-fg-1 text-xs font-medium">{{ field.label }}</span>
                  <AppBadge :tone="tone(field)">{{ SOURCE_LABEL[field.source] }}</AppBadge>
                  <AppBadge v-if="cfg.isDirty(field.key)" tone="warn">未保存</AppBadge>
                  <span class="flex-1"></span>
                  <AppButton
                    size="sm"
                    variant="ghost"
                    title="把内置那段文案填进下面的框，好在它基础上改（改完记得点保存）"
                    @click="fillBuiltin(field)"
                  >
                    <FileText :size="11" />填入内置默认
                  </AppButton>
                  <AppButton
                    size="sm"
                    variant="ghost"
                    :disabled="field.source !== 'file' || cfg.busy"
                    title="清除这项覆盖，回到代码里那段内置提示词"
                    @click="cfg.clear(field.key)"
                  >
                    <RotateCcw :size="11" />恢复内置默认
                  </AppButton>
                </div>
                <p v-if="field.impact" class="text-fg-4 mt-1 text-2xs leading-relaxed">
                  {{ field.impact }}
                </p>
                <textarea
                  :value="String(cfg.draft[field.key] ?? '')"
                  rows="10"
                  :placeholder="field.builtin"
                  class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 mt-2 w-full rounded-sm border px-2.5 py-2 text-xs leading-relaxed outline-none"
                  @input="cfg.draft[field.key] = ($event.target as HTMLTextAreaElement).value"
                ></textarea>
                <p class="text-fg-4 mt-1 text-2xs">
                  框里是空的就是在用内置默认（上面那段灰字就是它，一字不差）。清空并保存 =
                  恢复内置默认。
                </p>
              </template>

              <template v-else>
                <div class="flex items-center gap-2.5">
                  <span class="text-fg-2 w-28 shrink-0 text-xs font-medium">{{ field.label }}</span>

                  <select
                    v-if="field.kind === 'enum'"
                    :value="cfg.draft[field.key]"
                    class="border-line-1 bg-base-2 text-fg-1 focus:border-accent/60 h-row min-w-48 rounded-sm border px-2.5 text-xs outline-none"
                    @change="cfg.setOne(field.key, ($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="(c, i) in field.choices" :key="c" :value="c">
                      {{ field.choice_labels[i] || c }}
                    </option>
                  </select>

                  <!-- 开关：勾上就是开。不给「留空 = 默认」那套语义——bool 没有第三种状态 -->
                  <button
                    v-else-if="field.kind === 'bool'"
                    type="button"
                    role="switch"
                    :aria-checked="Boolean(cfg.draft[field.key])"
                    class="group flex min-w-0 flex-1 items-center gap-2.5 text-left"
                    @click="cfg.setOne(field.key, !Boolean(cfg.draft[field.key]))"
                  >
                    <span
                      class="relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border transition-colors"
                      :class="
                        Boolean(cfg.draft[field.key])
                          ? 'border-accent/60 bg-accent-dim'
                          : 'border-line-2 bg-base-2 group-hover:border-line-3'
                      "
                    >
                      <span
                        class="inline-block h-3.5 w-3.5 rounded-full transition-transform"
                        :class="
                          Boolean(cfg.draft[field.key])
                            ? 'bg-accent translate-x-4'
                            : 'bg-fg-4 translate-x-0.5'
                        "
                      />
                    </span>
                    <span
                      class="text-xs"
                      :class="Boolean(cfg.draft[field.key]) ? 'text-fg-1 font-medium' : 'text-fg-3'"
                    >
                      {{ Boolean(cfg.draft[field.key]) ? '开启' : '关闭' }}
                    </span>
                  </button>

                  <input
                    v-else
                    v-model="cfg.draft[field.key]"
                    :type="
                      field.kind === 'secret'
                        ? 'password'
                        : field.kind === 'int'
                          ? 'number'
                          : 'text'
                    "
                    :placeholder="
                      field.kind === 'secret'
                        ? field.has_value
                          ? `已保存 ${field.masked}（留空表示不改）`
                          : '未设置'
                        : '留空表示用环境变量 / 默认值'
                    "
                    class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 focus:border-accent/60 h-row min-w-0 flex-1 rounded-sm border px-2.5 text-xs outline-none"
                    @keyup.enter="cfg.save()"
                  />

                  <AppButton
                    v-if="field.fetch"
                    size="sm"
                    :disabled="!canFetch(field) || cfg.fetched.busy || cfg.busy"
                    :title="fetchTitle(field)"
                    @click="cfg.fetchOptions(field)"
                  >
                    <Download :size="11" />
                    {{ cfg.fetched.busy && cfg.fetched.key === field.key ? '获取中…' : '自动获取' }}
                  </AppButton>

                  <AppBadge :tone="tone(field)">{{ SOURCE_LABEL[field.source] }}</AppBadge>
                  <AppBadge v-if="cfg.isDirty(field.key)" tone="warn">未保存</AppBadge>
                  <AppButton
                    size="sm"
                    variant="ghost"
                    :disabled="field.source !== 'file' || cfg.busy"
                    title="清除这项覆盖，回到环境变量或默认值"
                    @click="cfg.clear(field.key)"
                  >
                    <RotateCcw :size="11" />
                  </AppButton>
                </div>
                <p
                  v-if="field.impact"
                  class="text-fg-4 mt-1 pl-[7.625rem] text-2xs leading-relaxed"
                >
                  {{ field.impact }}
                </p>

                <!-- 自动获取的结果：挑一个只是填进输入框，手打照旧可用 -->
                <div v-if="cfg.fetched.key === field.key" class="mt-2 pl-[7.625rem]">
                  <ErrorPanel :error="cfg.fetched.error" @dismiss="cfg.clearFetched()" />
                  <div
                    v-if="cfg.fetched.listing"
                    class="border-line-1 bg-base-2 overflow-hidden rounded-sm border"
                  >
                    <p
                      class="text-fg-4 border-line-1 bg-base-1/60 flex gap-2 border-b px-2.5 py-1.5 text-2xs"
                    >
                      <span class="text-fg-2 font-medium">
                        {{ cfg.fetched.listing.label }} · {{ cfg.fetched.listing.count }} 个模型
                      </span>
                      <span class="min-w-0 flex-1 truncate font-mono">
                        {{ cfg.fetched.listing.target }}
                      </span>
                    </p>
                    <p
                      v-if="cfg.fetched.listing.current_present === false"
                      class="text-st-failed border-line-1 bg-st-failed/5 border-b px-2.5 py-1.5 text-2xs"
                    >
                      连得上，但这个端上没有
                      <span class="font-mono">{{ cfg.fetched.listing.current }}</span>
                      —— 现在这样调用时才会失败，从下面挑一个。
                    </p>
                    <ul class="max-h-44 overflow-auto">
                      <li v-for="m in cfg.fetched.listing.items" :key="m.id">
                        <button
                          class="hover:bg-base-3 flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs transition-colors"
                          @click="cfg.pickOption(field.key, m.id)"
                        >
                          <Check
                            :size="12"
                            :class="
                              String(cfg.draft[field.key] ?? '') === m.id
                                ? 'text-accent'
                                : 'opacity-0'
                            "
                          />
                          <span class="text-fg-1">{{ m.label }}</span>
                          <span
                            v-if="m.label !== m.id"
                            class="text-fg-4 truncate font-mono text-2xs"
                          >
                            {{ m.id }}
                          </span>
                        </button>
                      </li>
                      <li
                        v-if="!cfg.fetched.listing.items.length"
                        class="text-fg-4 px-2.5 py-2 text-2xs"
                      >
                        这个端一个模型都没列出来。自建端有时不提供列表——直接把模型名填进上面的输入框。
                      </li>
                    </ul>
                    <p class="text-fg-4 border-line-1 bg-base-1/50 border-t px-2.5 py-1.5 text-2xs">
                      挑一个只是填进输入框，记得点下面的「保存」。列不出来的模型直接手打也一样能用。
                    </p>
                  </div>
                </div>
              </template>
            </li>
          </ul>

          <div
            v-if="PROBE_OF[group.id] && cfg.probes[PROBE_OF[group.id]!].result"
            class="border-line-1 bg-st-done/5 flex items-center gap-2 border-t px-4 py-2"
          >
            <StatusDot status="completed" />
            <span class="text-fg-2 text-xs">
              {{ cfg.probes[PROBE_OF[group.id]!].result?.detail }}
            </span>
            <span class="text-fg-4 font-mono text-2xs">
              {{ cfg.probes[PROBE_OF[group.id]!].result?.target }}
            </span>
          </div>
          <div v-if="PROBE_OF[group.id] && cfg.probes[PROBE_OF[group.id]!].error" class="p-3">
            <ErrorPanel
              :error="cfg.probes[PROBE_OF[group.id]!].error"
              @dismiss="cfg.probes[PROBE_OF[group.id]!].error = null"
            />
          </div>
        </AppPanel>
      </div>

      <div
        class="border-line-1 bg-base-1 sticky bottom-0 z-10 border-y px-5 py-2.5 shadow-[0_-10px_28px_rgb(0_0_0_/_0.65)]"
        :class="cfg.dirty ? 'border-t-accent/50' : ''"
        data-tour="settings-save"
      >
        <div class="mx-auto flex max-w-4xl items-center gap-2.5">
          <AppButton variant="primary" :disabled="!cfg.dirty || cfg.busy" @click="cfg.save()">
            <Save :size="13" />保存{{ cfg.dirty ? `（${cfg.dirtyKeys.length} 项）` : '' }}
          </AppButton>
          <AppButton variant="ghost" :disabled="!cfg.dirty" @click="cfg.resetDraft()">
            撤销未保存的改动
          </AppButton>
          <span class="text-fg-4 ml-auto truncate font-mono text-2xs">{{ cfg.path }}</span>
        </div>
      </div>

      <div class="mx-auto max-w-4xl space-y-3 px-5 pt-3 pb-10">
        <!--
          默认预设：每种用途用哪一份图。**与「预设 Workflow」页是同一个组件**——以前这里是
          六个手填预设名的文本框（散在视频 / 音源 / 图片 / 二次处理四组里）外加底部一份带
          「设为…默认」按钮的清单，同一件事在一页里出现两遍。上传与管理图在那一页。
        -->
        <AppPanel
          :ref="(el) => setSection('presets', el)"
          :title="EXTRA_TITLE.presets"
          data-tour="settings-presets"
        >
          <template #actions>
            <AppButton size="sm" variant="ghost" @click="cfg.loadPresets()">
              <RefreshCw :size="11" />刷新
            </AppButton>
          </template>
          <PresetDefaults link />
        </AppPanel>

        <AppPanel :ref="(el) => setSection('deps', el)" :title="EXTRA_TITLE.deps">
          <template #actions>
            <AppButton size="sm" variant="ghost" @click="sys.refresh()">
              <RefreshCw :size="11" />重新探测
            </AppButton>
          </template>
          <ul class="divide-line-1 divide-y">
            <li v-for="dep in sys.deps" :key="dep.name" class="px-4 py-2.5">
              <div class="flex items-center gap-2">
                <StatusDot :status="dep.ok ? 'completed' : 'failed'" />
                <span class="text-fg-1 text-xs font-medium">
                  {{ DEP_TITLE[dep.name] ?? dep.name }}
                </span>
              </div>
              <p class="text-fg-2 mt-1 pl-4 text-xs leading-relaxed">{{ dep.detail }}</p>
              <p v-if="dep.hint" class="text-fg-4 mt-0.5 pl-4 text-2xs leading-relaxed">
                {{ dep.hint }}
              </p>
            </li>
            <li v-if="!sys.deps.length" class="text-fg-4 px-4 py-3 text-xs">
              尚未获取到依赖状态。
            </li>
          </ul>
        </AppPanel>

        <!-- 高级：ComfyUI 工作流绑定那条路 -->
        <div
          :ref="(el) => setSection('advanced', el)"
          class="border-line-1 bg-base-1 studio-surface overflow-hidden rounded-md border"
        >
          <button
            class="text-fg-2 hover:text-fg-1 hover:bg-base-2/40 flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium transition-colors"
            @click="advanced = !advanced"
          >
            <ChevronRight
              :size="13"
              class="transition-transform"
              :class="advanced ? 'rotate-90' : ''"
            />{{ EXTRA_TITLE.advanced }}
          </button>
          <div v-if="advanced" class="border-line-1 border-t px-4 py-3">
            <p class="text-fg-3 text-xs leading-relaxed">
              「Workflow 管理」把 prompt / 参考图 / 时长逐个绑到 ComfyUI
              节点字段上。默认路径改成了按
              节点标题注参数——模型端的图由模型端维护，本工具不再跟着改。绑定那条路仍然是一条正经路：
              把这里的「调用方式」改成
              <span class="text-fg-2 font-mono">comfy_workflow</span> 就会走它，
              <strong class="text-fg-1 font-medium">单个工程也能在概览页自己选</strong
              >（那一处优先于这里）。
            </p>
            <p class="text-fg-4 mt-1.5 text-2xs leading-relaxed">
              绑定页在工程里：打开一个工程后按 Ctrl+K，搜「Workflow」就能进去。它不在左栏导航里——
              默认路径不需要它。
            </p>
          </div>
        </div>

        <AppPanel :ref="(el) => setSection('events', el)" :title="EXTRA_TITLE.events">
          <ul class="divide-line-1 divide-y font-mono text-2xs">
            <li
              v-for="(ev, i) in [...sys.events].reverse()"
              :key="i"
              class="hover:bg-base-2/40 flex gap-2.5 px-4 py-1.5 transition-colors"
            >
              <span class="text-fg-4 tnum shrink-0">{{ ev.ts.slice(11, 19) }}</span>
              <span class="text-accent shrink-0">{{ ev.channel }}</span>
              <span class="text-fg-2 shrink-0">{{ ev.event }}</span>
              <span class="text-fg-4 truncate">{{ JSON.stringify(ev.payload) }}</span>
            </li>
            <li v-if="!sys.events.length" class="text-fg-4 px-4 py-3 font-sans text-xs">
              暂无事件。生成任务开始后，进度与状态会实时出现在这里。
            </li>
          </ul>
        </AppPanel>
      </div>
    </div>
  </div>
</template>
