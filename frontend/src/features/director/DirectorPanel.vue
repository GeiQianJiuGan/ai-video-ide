<script setup lang="ts">
/**
 * AI 导演协作栏。**全应用只有这一个实例、一份会话**（同一份 `DirectorTurn`）——所以它放在
 * `features/director/` 而不是某一个 feature 下面，而挂它的地方是常驻外壳里的
 * `app/layout/DirectorDock.vue`（右侧停靠栏，换页不卸载）。
 *
 * 以前它内嵌在剧本页与幕流程图页上，一离开那两页就卸载，正在写的那段话与手上那几条待审提案
 * 跟着一起消失；现在那两页只负责把这一栏叫出来（`shell.showDirector()`）。
 *
 * 这一栏的全部意义是**把「加一幕雨夜追车」变成一份可逐条审阅的 Diff**。十二个刻意的设计：
 *
 *   1. **提案不是改动**。这里列出来的每一条，数据库里都还没有发生。只有按下「采用」
 *      才落库，所以每条都要给出 `before → after`——不是「AI 说它要改点东西」。
 *      **唯一的例外是免确认模式**（设置页那一组，口径只有后端一份 `auto.apply`）：那时提案在
 *      产出的同一个请求里就落了库，所以标题上要挂「免确认」徽标、底下那句话也跟着改口——
 *      让用户自己发现待审的卡都不见了是最糟的一种。
 *   2. **提案产出即可审**。流式那条路把 `op` 夹在过程里给（见 `stores/director.ts`），
 *      所以第一条提案出来时就能看，不用等这一轮说完；一轮拆解常常是 1 幕 + 8 镜，
 *      所以按对象分组，每组能一起采用。**只有正等审的那一条**（`director.livePendingTurnId`）
 *      走底部这份可操作的分组卡。
 *   2.5 **每一轮改了什么，跟着那条 AI 消息留一份只读 Diff**。对话按时间顺序摊开时，历史里
 *      每条 `proposal` 记录都画成一张可折叠的「AI 改动 · N 处」卡（复用 `rowsOf` / `visibleRows`
 *      那套 before → after），默认折起来。这样免确认模式 / 一键全流程落库、可操作的卡走掉之后，
 *      「这一轮到底动了哪里、改成什么样」照样翻得到，而不是只剩一句「已落库 N 条」（硬约束 4）。
 *      正等审的那条在这里跳过（它已经在底部那份可操作的卡里），`applied` 记录顺手画个落库收尾标。
 *   3. **正在写的那段话是一条临时气泡**（`live`）。它还没落库，所以不进 `turns`——
 *      历史只有一份真源；收尾时被落库的那条 assistant 记录顶掉。
 *   4. **工具足迹要看得见**。「它现在在查什么」是这一栏最容易变成黑盒的地方。没成的那一步
 *      **不是给用户看的报错**：后端把错误回喂给模型，它常常自己换个做法再来——所以用警示色
 *      而不是红色，红色只留给真要用户动手的失败。长任务一轮上百步，只列最近几步 + 一个总数。
 *   5. **丢弃是本地动作**。没落库的东西不需要「取消落库」：直接从待审列表里拿掉
 *      （照 story 的老规矩，等价于把 op 改成 reject）。
 *   6. **失败长在自己那张卡上**。`apply` 回来的 `failed` 按 temp_id 贴回对应的提案卡，
 *      而不是在底下另开一个列表——一条失败不影响其余几条已经落进去的。
 *   7. **LLM 没配置不是红叉**。这一栏改成一条去设置页的引导——手动加幕、改衔接、
 *      编排生成全都不依赖 LLM，这一栏关掉整条链路照旧能走完。
 *   8. **`scope` 只是一句提示**。它透传给后端拼系统提示词（用户现在在哪一页），
 *      不落库、不分会话——换页不该让历史对话变味。
 *   9. **附件随消息发送，看得见、删得掉**。一份 Word 剧本 / Excel 分镜表抽成文字后挂成
 *      一张附件卡（不再灌进输入框），用户在输入框上方看得见、能删掉；发送时作为独立字段
 *      随消息一起走，气泡里也显示成附件卡。「按 gb18030 读的」「太长截断了」这些话贴在卡上。
 *      正文由后端 `compose_message()` 拼进给模型的提示词——用户始终知道带了哪几份文档，
 *      不是「文件跟着请求偷偷走一遍」。
 *  10. **落库回执里那几句话必须显示出来**。落成了的那张提案卡会走掉，于是「同一批新建的
 *      角色接上了没有」「参考图排上没排上」「哪个名字对不上」只剩这里能说了。只给一行
 *      「已落库 N 条」等于把降级藏起来（硬约束 4）——少接一个人不该让用户等到成片才发现。
 *  11. 完整创作与讨论共用发送入口，按目标分派到持久化任务或对话服务。
 *  11.5 **一轮协作跑在后端的后台任务里，这一栏只是它的订阅者**（见 `stores/director.ts`）。
 *      长任务要跑几十分钟：进度条说清「第几轮 / 攒了几条 / 用了多久」，足迹只留最近几步；
 *      收起这一栏、刷新页面它都照跑，再打开接回去。**没做完不是失败**——转满轮数、被停下、
 *      半路出错都记在那条 AI 消息上（`ended`），底下给一颗「继续」；问模型那一下瞬时失败
 *      正在重试、事件流断了正在接回去，都只是一句状态说明，不是红色的错误面板。
 *  12. **那一趟的回执照原样摊开**。`stages` 每一步做了什么、被打断的那一步的四要素错误、
 *      参考图排了几张 / 为什么没排、超出上限的幕——跳过不是失败，但必须说出来。
 *      `halted` 也不是失败：前面几步落进库的数据一条都没回滚。
 *
 * 宽度由**调用方**给（停靠栏是拖出来的像素宽度，见 `DirectorDock.vue`）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  ChevronDown,
  ChevronRight,
  Eraser,
  PanelRightClose,
  Paperclip,
  Play,
  Send,
  Settings,
  Sparkles,
  Square,
  TriangleAlert,
  Wand,
  Wrench,
  X,
} from '@lucide/vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppPanel from '@/shared/ui/AppPanel.vue'
import EmptyState from '@/shared/ui/EmptyState.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import {
  OP_FIELD_LABEL,
  OP_LABEL,
  type DirectorApplyFail,
  type DirectorAttachment,
  type DirectorEnded,
  type DirectorOp,
  type DirectorScope,
  type DirectorTurn,
} from '@/shared/api/director'
import type { ProductionMode } from '@/app/productionNavigation'
import { CONTINUE_PROMPT, useDirectorStore } from '@/stores/director'
import CreationTaskCard from './CreationTaskCard.vue'
import { resolveComposerGoal, canSubmitComposer, type ComposerGoal } from '@/app/creationGoal'
const creationCard = ref<InstanceType<typeof CreationTaskCard> | null>(null)
const creationGoal = ref<ComposerGoal>('auto')
const submitting = ref(false)
const props = withDefaults(
  defineProps<{
    pid: string
    /** 用户现在开着哪一页。只影响后端拼的系统提示词。 */
    scope?: DirectorScope
    productionMode?: ProductionMode
    title?: string
    placeholder?: string
    emptyBody?: string
    /** 一排 chip，点一下把这句话填进输入框（不直接发送——发出去之前用户还能改）。 */
    quickActions?: string[]
    /** 停靠栏模式：多画一个「收起」。内嵌进页面时不需要。 */
    closable?: boolean
  }>(),
  {
    scope: 'flow',
    productionMode: undefined,
    title: 'AI 导演',
    placeholder: '要它做什么？Enter 发送，Shift+Enter 换行',
    emptyBody:
      '例如「在第 2 幕后面加一幕雨夜追车」「把第 1 幕的出场角色改成只有阿岚」。它会先看清现状，再提一份提案——按下采用之前，库里什么都不会变。',
    quickActions: () => [],
    closable: false,
  },
)
/** 落库成功后通知外面重拉——幕数、镜头数、衔接都可能变了。 */
const emit = defineEmits<{ applied: []; close: [] }>()

const router = useRouter()
const director = useDirectorStore()
const draft = ref('')
/** 只看变化的字段。整幕覆盖那种提案 before/after 大半是同值，全列出来反而看不清。 */
const onlyChanged = ref(true)
/** 展开了哪几处长文本，键是 `${temp_id}:${字段}`。 */
const opened = ref<Set<string>>(new Set())
/** 对话区的滚动容器：流式时要跟着往下走。 */
const feed = ref<HTMLElement | null>(null)
/** 输入框本体。抽完附件要把光标放到最后，否则用户得在两万字里自己找地方打字。 */
const composer = ref<HTMLTextAreaElement | null>(null)
/** 藏起来的那个 `<input type=file>`。`accept` 只认后端给的那一份。 */
const filePicker = ref<HTMLInputElement | null>(null)

/** 提案改的是什么对象。分组标题用它。 */
const TARGET_LABEL: Record<string, string> = {
  frame_card: '制作图片画面',
  story: '剧本',
  scene: '幕',
  shot: '镜头',
  link: '幕衔接',
  shot_link: '镜头衔接',
}

/** 一处值超过这么多字就先折起来。镜头 prompt 动辄几百字，全铺开就看不见别的了。 */
const LONG = 90
/** 把任意值压成一行能看的字。角色 / 道具那种数组显示 label，不显示 id。 */
function show(value: unknown): string {
  if (value === null || value === undefined || value === '') return '（空）'
  if (Array.isArray(value)) {
    if (!value.length) return '（空）'
    return value
      .map((item) =>
        item && typeof item === 'object'
          ? String(
              (item as Record<string, unknown>).label ??
                (item as Record<string, unknown>).title ??
                JSON.stringify(item),
            )
          : String(item),
      )
      .join('、')
  }
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

interface DiffRow {
  key: string
  label: string
  from: string
  to: string
  changed: boolean
}

/** before / after 并成几行。id 那种给人看没意义的字段不进 Diff。 */
const HIDDEN_KEYS = new Set([
  'refs',
  'from_scene_id',
  'to_scene_id',
  'from_shot_id',
  'to_shot_id',
  'scene_id',
  'location_variant_id',
  'order',
])

function rowsOf(op: DirectorOp): DiffRow[] {
  const before = op.before ?? {}
  const after = op.after ?? {}
  const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter(
    (k) => !HIDDEN_KEYS.has(k),
  )
  return keys.map((key) => {
    const from = show((before as Record<string, unknown>)[key])
    const to = op.after === null ? '（删掉）' : show((after as Record<string, unknown>)[key])
    return { key, label: OP_FIELD_LABEL[key] ?? key, from, to, changed: from !== to }
  })
}
/** 照「只看变化的」过滤。**一条都不剩时退回全部**——空白比几行同值更像坏了。 */
function visibleRows(op: DirectorOp): DiffRow[] {
  const rows = rowsOf(op)
  if (!onlyChanged.value) return rows
  const changed = rows.filter((r) => r.changed)
  return changed.length ? changed : rows
}

/** 这条提案被折起来了几行（给「展开全部字段」那个开关做提示）。 */
function hiddenCount(op: DirectorOp): number {
  return onlyChanged.value ? rowsOf(op).length - visibleRows(op).length : 0
}

function opLabel(op: DirectorOp): string {
  return OP_LABEL[op.op] ?? op.op
}

/** 一条对话记录说了什么。后端两种角色都写在 `content.text` 里。 */
function textOf(turn: DirectorTurn): string {
  return String((turn.content as { text?: unknown }).text ?? '')
}

function keyOf(op: DirectorOp, row: DiffRow): string {
  return `${op.temp_id}:${row.key}`
}

function isLong(text: string): boolean {
  return text.length > LONG
}

function clip(text: string): string {
  return `${text.slice(0, LONG)}…`
}

function isOpen(key: string): boolean {
  return opened.value.has(key)
}

function toggle(key: string): void {
  const next = new Set(opened.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  opened.value = next
}

/** 一批提案按对象分组。一轮拆解常常是「1 幕 + 8 镜」，混成一长条谁也审不动。 */
function groupOps(ops: DirectorOp[]): { target: string; label: string; ops: DirectorOp[] }[] {
  const out: { target: string; label: string; ops: DirectorOp[] }[] = []
  for (const op of ops) {
    const target = String(op.target || 'scene')
    const hit = out.find((g) => g.target === target)
    if (hit) hit.ops.push(op)
    else out.push({ target, label: TARGET_LABEL[target] ?? target, ops: [op] })
  }
  return out
}

/** 待审的那几条提案，分组显示（可操作：采用 / 丢弃）。 */
const groups = computed(() => groupOps(director.pending))

/** 一条 proposal 记录里的提案。坏数据退回空数组，不抛。 */
function opsOf(turn: DirectorTurn): DirectorOp[] {
  const raw = (turn.content as { ops?: unknown }).ops
  return Array.isArray(raw) ? (raw as DirectorOp[]) : []
}

/**
 * 一条 proposal 记录 = 这一轮 AI 改了什么。**历史区里它是只读的 Diff**（改动前后照样看得见），
 * 与右栏那份可操作的分组卡分工：正等审的那条走右栏（`director.livePendingTurnId` 跳过它），
 * 已经落库 / 免确认自动落 / 一键全流程落的那几条只在这里留个 before → after 的账。
 */
function proposalGroupsOf(
  turn: DirectorTurn,
): { target: string; label: string; ops: DirectorOp[] }[] {
  return groupOps(opsOf(turn))
}

/** 这一轮改了多少处，压成一行摘要（「加一幕 ×1、加镜头 ×8」）。历史 Diff 默认折起来看它。 */
function proposalSummary(turn: DirectorTurn): string {
  const counts = new Map<string, number>()
  for (const op of opsOf(turn)) {
    const label = OP_LABEL[op.op] ?? op.op
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  return [...counts.entries()].map(([label, n]) => `${label} ×${n}`).join('、')
}

/** 展开了哪几条历史 Diff，键是记录 id。默认折起来——一部长剧本几十轮，全铺开就没法看了。 */
const openedTurns = ref<Set<string>>(new Set())
function isTurnOpen(id: string): boolean {
  return openedTurns.value.has(id)
}
function toggleTurn(id: string): void {
  const next = new Set(openedTurns.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  openedTurns.value = next
}

/** 一条 applied 记录落了几条。历史区里给这一轮画一个「已落库」的收尾标。 */
function appliedCountOf(turn: DirectorTurn): number {
  const raw = (turn.content as { count?: unknown }).count
  return typeof raw === 'number' ? raw : 0
}
/** 落库失败按 temp_id 贴回对应那张卡。 */
const failByTemp = computed(() => {
  const map = new Map<string, DirectorApplyFail>()
  for (const f of director.lastApply?.failed ?? []) if (f.temp_id) map.set(f.temp_id, f)
  return map
})
/**
 * 认不回哪张卡的失败还是要显示——绝不静默丢掉。
 *
 * **一键全流程那一份全部走这里**：那一趟落完就写了 `applied` 记录，待审列表已经归零，
 * 没有卡可以贴，不显示在这里就等于没发生过（硬约束 4）。
 */
const orphanFails = computed(() => [
  ...(director.lastApply?.failed ?? []).filter((f) => !f.temp_id),
  ...(director.lastAutopilot?.failed ?? []),
])
/** 一键全流程跑动时那几步各自叫什么。**口径只有后端一份**，前端不写第二张阶段表。 */
const stageLine = computed(() => (director.auto?.stages ?? []).map((s) => s.label).join(' → '))
/** 统一点击与回车的互斥条件，附件解析时也不提交半份输入。 */
const locked = computed(
  () =>
    submitting.value ||
    director.attaching ||
    director.busy ||
    director.starting ||
    director.streaming ||
    director.autopiloting ||
    Boolean(creationCard.value?.working),
)
const resolvedGoal = computed(() => resolveComposerGoal(creationGoal.value, draft.value))
const sendHint = computed(() => {
  if (resolvedGoal.value === 'chat') return '讨论与局部修改 · 按当前审阅设置处理'
  const source = !draft.value.trim() && !director.attached.length ? '使用项目已有内容 · ' : ''
  return (
    source +
    (resolvedGoal.value === 'storyboard'
      ? '完整分镜任务 · 生成剧本与分镜计划，图片和视频另行制作'
      : '完整剧本任务 · 自动保存进度，可暂停与恢复')
  )
})
/**
 * 空态那段话。**免确认模式开着时默认那句是假话**（「按下采用之前，库里什么都不会变」），
 * 所以那时换成这个模式下真正会发生的事——空态往往是新用户唯一会读完的一段字。
 */
const emptyText = computed(() =>
  director.autoApply
    ? '免确认模式已开启，改动会自动保存并展示记录。输入需求后直接发送；发送目标可自动识别，也可指定完整剧本、完整分镜或局部修改。'
    : '描述创作目标，系统会持续完成完整剧本或分镜，并交付草稿审阅。讨论和局部修改仍可逐条采用。',
)

/**
 * 落库回执里**有话要说**的那几个键。`scene_id` / `shot_id` 那些给人看没有意义，
 * 而这一族是后端唯一会交代「顺带发生了什么」的地方：
 * 同一批新建的角色 / 道具 / 地点接上了没有，以及参考图为什么没排上。
 *
 * 键名照后端（`services/director.py::_wire_pending` 与 `_maybe_image`），前端不猜、不改写
 * 那几句话——它们本来就是给用户看的整句中文，改写只会变成第二份口径。
 */
const APPLIED_NOTES: { key: string; tone: 'done' | 'warn' }[] = [
  { key: 'cast_wired', tone: 'done' },
  { key: 'props_wired', tone: 'done' },
  { key: 'location_wired', tone: 'done' },
  { key: 'cast_skipped', tone: 'warn' },
  { key: 'props_skipped', tone: 'warn' },
  { key: 'location_skipped', tone: 'warn' },
  { key: 'image_skipped', tone: 'warn' },
]

interface AppliedRow {
  key: string
  label: string
  headline: string
  notes: { text: string; tone: 'done' | 'warn' }[]
}

/**
 * 这一次落库里有话要说的那几条。**没话说的不列**——一轮拆解常常是「1 幕 + 8 镜」，
 * 全列出来只会把真正该看的那两句埋掉，条数本身由下面那行「已落库 N 条」交代。
 *
 * **手动采用与一键全流程两份回执共用这一块**（`apply()` 与 `autopilot()` 落的是同一份实现，
 * 所以每一条的形状逐字相同）：免确认模式下右栏没有卡，这几句话只剩这里能说。
 */
const appliedRows = computed<AppliedRow[]>(() => {
  const out: AppliedRow[] = []
  const rows = [...(director.lastApply?.applied ?? []), ...(director.lastAutopilot?.applied ?? [])]
  rows.forEach((row, i) => {
    const label = String(row.target_label ?? '')
    const headline = String(row.title ?? row.name ?? '') || label
    const notes: { text: string; tone: 'done' | 'warn' }[] = []
    if (row.job_id) {
      // 出图对象那句话在标题上已经有了就不重复一遍（`generate_reference` 那一族）。
      const who = label && label !== headline ? `：${label}` : ''
      notes.push({ text: `参考图已排进队列${who}。进度在底部控制台的任务框里看。`, tone: 'done' })
    }
    for (const spec of APPLIED_NOTES) {
      const text = String(row[spec.key] ?? '')
      if (text) notes.push({ text, tone: spec.tone })
    }
    if (!notes.length) return
    const op = String(row.op ?? '')
    out.push({
      key: `${String(row.temp_id ?? '')}-${i}`,
      label: OP_LABEL[op] ?? op,
      headline,
      notes,
    })
  })
  return out
})

async function reload(): Promise<void> {
  if (!props.pid) return
  await director.load(props.pid).catch(() => {})
}

onMounted(reload)
watch(() => props.pid, reload)

/**
 * 流式时跟着往下滚。**只在本来就贴着底部时才滚**——用户往上翻着看前面几轮时,
 * 每来一个字就把他拽回底部是最烦人的那种「贴心」。
 */
function follow(): void {
  const el = feed.value
  if (!el) return
  const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  if (!near) return
  nextTick(() => {
    if (feed.value) feed.value.scrollTop = feed.value.scrollHeight
  })
}

watch(() => director.live, follow)
watch(() => director.trace.length, follow)
watch(() => director.pending.length, follow)
watch(() => director.messages.length, follow)
watch(() => director.autopiloting, follow)
watch(() => director.lastAutopilot, follow)
watch(() => director.retrying, follow)
watch(() => director.reconnecting, follow)

/**
 * 一轮跑了多久。**只在有一轮在跑时才走表**：长任务一跑几十分钟，没有一个在动的数字，
 * 用户分不清它是在干活还是卡死了。
 */
const now = ref(Date.now())
let clock = 0
watch(
  () => director.streaming,
  (on) => {
    window.clearInterval(clock)
    now.value = Date.now()
    if (on) clock = window.setInterval(() => (now.value = Date.now()), 1000)
  },
  { immediate: true },
)
onBeforeUnmount(() => window.clearInterval(clock))

/** 秒数 → `3 分 07 秒`。不到一分钟只写秒。 */
function span(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${String(s % 60).padStart(2, '0')} 秒`
}

/** 进度那一行：走到第几轮、攒了几条、用了多久。数都来自后端的事件，前端不估。 */
const progress = computed(() => {
  const run = director.run
  if (!run) return ''
  const parts: string[] = []
  if (run.rounds) parts.push(`第 ${run.rounds} 轮${run.limit ? ` / 上限 ${run.limit}` : ''}`)
  if (run.ops) parts.push(`已产出 ${run.ops} 条提案`)
  const started = Date.parse(run.started_at)
  if (Number.isFinite(started)) parts.push(`已用时 ${span((now.value - started) / 1000)}`)
  return parts.join(' · ')
})

/** 一条 AI 记录是怎么收的尾。正常说完时后端不写这个键，回空串。 */
function endedOf(turn: DirectorTurn): DirectorEnded | '' {
  const raw = String((turn.content as { ended?: unknown }).ended ?? '')
  return raw && raw !== 'done' ? (raw as DirectorEnded) : ''
}

/** 那一轮出错时记在记录上的四要素（`ended === 'error'` 才有）。坏数据回 null，不抛。 */
function errorOf(turn: DirectorTurn): DirectorApplyFail['error'] | null {
  const raw = (turn.content as { error?: unknown }).error
  if (!raw || typeof raw !== 'object') return null
  const err = raw as Partial<DirectorApplyFail['error']>
  return {
    code: String(err.code ?? ''),
    title: String(err.title ?? '这一轮中断了'),
    detail: String(err.detail ?? ''),
    suggestions: Array.isArray(err.suggestions) ? err.suggestions.map(String) : [],
  }
}

/**
 * 「没做完」的那几种收尾在界面上各说一句。**只有 `error` 是失败**，其余只是停在半路——
 * 所以它们是 AI 那条消息底下的一行小字，不是一块红色面板。
 */
const ENDED_NOTE: Record<string, string> = {
  limit: '这一趟转满了轮数，还没做完——已经产出的都保留着。',
  stall: '它连着几轮没推进，先停下了——已经产出的都保留着。',
  json: '它连着几次把参数写坏了，先停下了——已经产出的都保留着。',
  stopped: '这一轮是你停下的——停之前产出的都保留着。',
  error: '这一轮半路中断了——中断之前产出的都保留着。',
}

/**
 * 「继续」现在能不能点、为什么不能。空串 = 能点。
 *
 * 手上还有待审的提案时不让继续：没落库的东西下一轮的 AI 看不到（现状是它用读工具从库里
 * 查的），接着做只会把同样的幕再提一遍，而这几条会被新的一轮顶出待审列表。
 * 免确认模式下正常收尾的提案已经落库、不在这里；还留着的是**被停下 / 半路出错**那一轮
 * 没落的几条，或者落库失败的——同样得先由用户决定要不要。
 */
const continueBlock = computed(() => {
  if (locked.value) return '正忙着，等这一下做完'
  if (director.hasPending)
    return '先采用（或丢弃）下面这几条提案再继续：没落库的内容下一轮看不到，接着做会重复提一遍'
  return ''
})

/** 接着上一轮没做完的往下做。发出去的是一条看得见的 user 消息（`CONTINUE_PROMPT`）。 */
async function continueRun(): Promise<void> {
  if (continueBlock.value) return
  await director.send(props.pid, CONTINUE_PROMPT, props.scope, props.productionMode)
}

async function refreshCreationHistory() {
  await director.load(props.pid).catch(() => {})
}

function onComposerEnter(event: KeyboardEvent): void {
  if (event.isComposing) return
  event.preventDefault()
  void send()
}

/** 按钮和 Enter 共用此入口；完整创作仍保留任务进度和审阅流程。 */
async function send(): Promise<void> {
  if (locked.value || !canSend.value) return
  const text = draft.value.trim()
  const goal = resolvedGoal.value
  submitting.value = true
  try {
    if (goal !== 'chat') {
      const ok = await creationCard.value?.start(text, goal, [...director.attached])
      if (ok) {
        draft.value = ''
        director.attached = []
        creationGoal.value = 'auto'
        await refreshCreationHistory()
      }
      return
    }
    // 那一轮真的起来了才清空输入框：没起来（LLM 没配 / 已经有一轮在跑）时这句话得留着，
    // 不该让用户再打一遍。起来之后它在后台跑，这里不等它讲完。
    if (await director.send(props.pid, text, props.scope, props.productionMode)) draft.value = ''
  } finally {
    submitting.value = false
  }
}

const canSend = computed(() =>
  canSubmitComposer(creationGoal.value, draft.value, director.attached.length),
)

function pickFile(): void {
  filePicker.value?.click()
}

/**
 * 选了几份就一份份抽。**一份抽不了不影响其余几份**——原因（连 suggestions）显示在
 * 输入框上方那块错误里，抽成了的挂进待发送列表（`director.attached`），作为一张附件卡随
 * 下一条消息一起走。文字不再灌进输入框：用户只打自己的话。
 *
 * 收尾把 `value` 清空：不清的话同一个文件第二次选不出 change 事件。
 */
async function onPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const files = [...(input.files ?? [])]
  input.value = ''
  for (const file of files) {
    await director.attach(props.pid, file)
  }
}

/** 一条 user 记录带的附件（气泡里渲染成附件卡）。坏数据退回空数组，不抛。 */
function attachmentsOf(turn: DirectorTurn): DirectorAttachment[] {
  const raw = (turn.content as { attachments?: unknown }).attachments
  return Array.isArray(raw) ? (raw as DirectorAttachment[]) : []
}

async function accept(op: DirectorOp): Promise<void> {
  const out = await director.accept(props.pid, op.temp_id)
  if (out && out.count) emit('applied')
}
async function acceptAll(): Promise<void> {
  const out = await director.acceptAll(props.pid)
  if (out && out.count) emit('applied')
}

/** 一组一起采用（「这一幕的 8 个镜头都要」）。失败的照旧留在原位显示错误。 */
async function acceptGroup(ops: DirectorOp[]): Promise<void> {
  const out = await director.apply(props.pid, [...ops])
  if (out && out.count) emit('applied')
}

function discardGroup(ops: DirectorOp[]): void {
  for (const op of ops) director.discard(op.temp_id)
}
</script>

<template>
  <AppPanel :title="title" :scroll="false">
    <template #actions>
      <!--
        免确认模式开着 = 提案在产出的同一个请求里就落了库。**这一栏的第一条设计
        （提案不是改动）在这个模式下不成立**，所以必须在标题上说出来——让用户自己去发现
        待审的卡都不见了是最糟的一种。
      -->
      <AppBadge
        v-if="director.autoApply"
        tone="warn"
        title="设置页的「AI 导演」里开着免确认模式：这一栏产出的提案会在同一个请求里直接落库，右栏不再有待审的卡。要逐条审就去那里关掉它"
      >
        免确认
      </AppBadge>
      <AppBadge
        v-if="director.degraded"
        tone="warn"
        title="这个模型端不支持工具调用，走的是一次性产出提案的退化路径；提案形状完全一样"
      >
        退化模式
      </AppBadge>
      <!--
        那一轮跑在后端的后台任务里，不绑在这一页上：收起这一栏、换页、刷新，它都照跑。
        长任务一跑几十分钟，这句话得一直挂着——不然用户会守着这一页不敢动。
      -->
      <AppBadge
        v-if="director.streaming"
        tone="accent"
        title="这一轮在后台运行：收起这一栏、换页面、刷新浏览器都不会打断它，回来接着看。要停点底下的「停」"
      >
        后台运行中
      </AppBadge>
      <AppButton
        v-if="director.turns.length"
        size="sm"
        variant="ghost"
        :disabled="director.streaming || director.starting"
        :title="
          director.streaming
            ? '有一轮正在跑：先点底下的「停」，再清空'
            : '清空对话与提案记录。已经落库的改动不受影响——那是库里的数据，不是聊天记录'
        "
        @click="director.clear(pid).catch(() => {})"
      >
        <Eraser :size="10" />清空
      </AppButton>
      <!--
        收起不是清空：会话、待审提案都活在 store 里，正在跑的那一轮活在后端，
        再打开还是刚才那一栏（那一轮不会中断）。
      -->
      <AppButton
        v-if="closable"
        size="sm"
        variant="ghost"
        title="收起这一栏。对话与待审提案都留着，随时从标题栏再叫出来"
        @click="emit('close')"
      >
        <PanelRightClose :size="10" />
      </AppButton>
    </template>
    <div class="flex h-full min-h-0 flex-col">
      <CreationTaskCard
        ref="creationCard"
        :pid="pid"
        @applied="emit('applied')"
        @settled="refreshCreationHistory"
      />
      <!-- 没配 LLM：一条引导，不是红叉。手动编排本来就能走完全程 -->
      <div v-if="director.history && !director.configured" class="min-h-0 flex-1 overflow-auto p-2">
        <EmptyState
          title="还没有配置 LLM"
          :body="
            director.llm?.hint ||
            '去设置页填一个模型地址，这一栏就能帮你加幕、挂角色、定衔接。不配也行——手动加幕、改衔接、编排生成全都不依赖它。'
          "
        />
        <AppButton
          size="sm"
          variant="primary"
          class="mt-2"
          @click="router.push({ name: 'settings' })"
        >
          <Settings :size="10" />去设置页
        </AppButton>
      </div>
      <template v-else>
        <div ref="feed" class="min-h-0 flex-1 space-y-1.5 overflow-auto p-2">
          <EmptyState
            v-if="!director.messages.length && !director.live && !director.streaming"
            :title="
              director.autoApply
                ? '说一句话，它先看清现状再动手'
                : '说一句话，它先看清现状再提一份提案'
            "
            :body="emptyText"
          />

          <!--
            对话按时间顺序摊开。人 / AI 说的话是气泡；**每一轮 AI 改了什么就跟在那条 AI 消息
            后面画成一份只读的 before → after Diff**（`proposal` 记录）——这样免确认模式 /
            一键全流程落完之后，「这一轮到底动了哪里、改成什么样」照样翻得到，而不是只剩一句
            「已落库 N 条」。正等审的那条提案不在这里画（它走底下那份可操作的分组卡，
            `livePendingTurnId` 跳过它），落库的收尾标（`applied`）也顺手画一个。
          -->
          <template v-for="turn in director.turns" :key="turn.id">
            <!-- 人 / AI 说的话 -->
            <div
              v-if="turn.role === 'user' || turn.role === 'assistant'"
              class="text-2xs"
              :class="turn.role === 'user' ? 'pl-6' : ''"
            >
              <p class="text-fg-4 mb-0.5 flex items-center gap-1">
                <Sparkles v-if="turn.role === 'assistant'" :size="10" class="text-accent" />
                {{ turn.role === 'user' ? '我' : 'AI 导演' }}
              </p>
              <p
                v-if="textOf(turn)"
                class="border-line-1 border px-2 py-1.5 leading-relaxed whitespace-pre-wrap"
                :class="turn.role === 'user' ? 'bg-base-2 text-fg-2' : 'bg-base-1 text-fg-1'"
              >
                {{ textOf(turn) }}
              </p>
              <!--
                这条消息带的附件：气泡里只显示一张附件卡（文件名 + 类型 + 字数），**不铺开正文**
                ——正文在后端已经拼进给模型的提示词了，这里再摊开一遍只会把对话淹掉。
              -->
              <div
                v-for="att in attachmentsOf(turn)"
                :key="att.filename"
                class="border-line-1 bg-base-2 mt-0.5 flex items-center gap-1 border px-1.5 py-1"
              >
                <Paperclip :size="10" class="text-fg-4 shrink-0" />
                <span class="text-fg-2 min-w-0 flex-1 truncate" :title="att.filename">
                  {{ att.filename }}
                </span>
                <span class="text-fg-4 shrink-0">{{ att.kind_label }} · {{ att.chars }} 字</span>
                <AppBadge v-if="att.truncated" tone="warn">已截断</AppBadge>
              </div>
              <!--
                这一轮没做完（转满轮数 / 空转 / 被停下 / 半路出错）。**记在记录上而不是内存里**：
                后台那一轮可能在没人看的时候结束，刷新之后这句话与「继续」都得还在。
                只有 `error` 是失败，才用红色并把四要素摊开；其余只是停在半路，一行小字。
              -->
              <div v-if="endedOf(turn)" class="mt-0.5 space-y-1">
                <div
                  v-if="errorOf(turn)"
                  class="border-st-failed/40 bg-st-failed/5 border px-1.5 py-1 space-y-0.5"
                >
                  <p class="text-st-failed">{{ errorOf(turn)?.title }}</p>
                  <p class="text-fg-2 break-words">{{ errorOf(turn)?.detail }}</p>
                  <ul class="text-fg-3 space-y-px">
                    <li v-for="s in errorOf(turn)?.suggestions ?? []" :key="s">· {{ s }}</li>
                  </ul>
                  <p class="text-fg-4 font-mono">{{ errorOf(turn)?.code }}</p>
                </div>
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="text-st-review min-w-0 flex-1">
                    {{ ENDED_NOTE[endedOf(turn)] ?? '这一轮没做完。' }}
                  </span>
                  <AppButton
                    v-if="director.unfinished?.id === turn.id && !director.streaming"
                    size="sm"
                    variant="primary"
                    :disabled="Boolean(continueBlock)"
                    :title="
                      continueBlock ||
                      '接着上一轮没做完的往下做：它会先用读工具看清库里已经有什么，已经有的不重复提'
                    "
                    @click="continueRun()"
                  >
                    <Play :size="10" />继续
                  </AppButton>
                </div>
              </div>
            </div>

            <!--
              这一轮 AI 改了什么（只读留存）。正等审的那条跳过——它在底下那份可操作的分组卡里。
              默认折起来（一部长剧本几十轮），点标题展开看每一处 before → after。
            -->
            <div
              v-else-if="turn.role === 'proposal' && turn.id !== director.livePendingTurnId"
              class="border-line-1 bg-base-2/50 border"
            >
              <button
                class="hover:bg-base-3/40 flex w-full items-center gap-1 px-2 py-1 text-left"
                @click="toggleTurn(turn.id)"
              >
                <component
                  :is="isTurnOpen(turn.id) ? ChevronDown : ChevronRight"
                  :size="10"
                  class="text-fg-4 shrink-0"
                />
                <Wand :size="10" class="text-accent shrink-0" />
                <span
                  class="text-fg-3 min-w-0 flex-1 truncate text-2xs"
                  :title="proposalSummary(turn)"
                >
                  AI 改动 · {{ opsOf(turn).length }} 处
                  <span class="text-fg-4">{{ proposalSummary(turn) }}</span>
                </span>
              </button>
              <!-- 展开：按对象分组，每条画 before → after（只读，没有采用 / 丢弃） -->
              <div
                v-if="isTurnOpen(turn.id)"
                class="space-y-1.5 border-t border-line-1 px-2 py-1.5"
              >
                <div v-for="g in proposalGroupsOf(turn)" :key="g.target" class="space-y-1">
                  <AppBadge tone="accent">{{ g.label }} · {{ g.ops.length }} 条</AppBadge>
                  <div
                    v-for="op in g.ops"
                    :key="op.temp_id"
                    class="border-line-1 bg-base-2 border px-2 py-1.5 space-y-1"
                  >
                    <p class="text-fg-3 text-2xs">{{ opLabel(op) }}</p>
                    <p v-if="op.why" class="text-fg-4 text-2xs leading-relaxed">{{ op.why }}</p>
                    <div
                      v-for="row in visibleRows(op)"
                      :key="row.key"
                      class="text-2xs flex items-baseline gap-1"
                    >
                      <span class="text-fg-4 w-14 shrink-0 truncate" :title="row.label">
                        {{ row.label }}
                      </span>
                      <div class="min-w-0 flex-1">
                        <p v-if="op.before" class="text-fg-4 break-words">
                          {{
                            isLong(row.from) && !isOpen(keyOf(op, row)) ? clip(row.from) : row.from
                          }}
                        </p>
                        <p
                          class="break-words"
                          :class="row.changed ? 'text-accent-hi' : 'text-fg-3'"
                        >
                          <span v-if="op.before" class="text-fg-4">→ </span
                          >{{ isLong(row.to) && !isOpen(keyOf(op, row)) ? clip(row.to) : row.to }}
                        </p>
                        <button
                          v-if="isLong(row.from) || isLong(row.to)"
                          class="text-fg-4 hover:text-fg-2 mt-px inline-flex items-center gap-0.5"
                          @click="toggle(keyOf(op, row))"
                        >
                          <component
                            :is="isOpen(keyOf(op, row)) ? ChevronDown : ChevronRight"
                            :size="10"
                          />
                          {{ isOpen(keyOf(op, row)) ? '收起' : '展开全文' }}
                        </button>
                      </div>
                    </div>
                    <ul v-if="op.warnings.length" class="space-y-px">
                      <li
                        v-for="w in op.warnings"
                        :key="w"
                        class="text-st-review text-2xs break-words"
                      >
                        · {{ w }}
                      </li>
                    </ul>
                  </div>
                </div>
              </div>
            </div>

            <!-- 落库的收尾标：这一轮真的写进了库 -->
            <p
              v-else-if="turn.role === 'applied' && appliedCountOf(turn)"
              class="text-st-done flex items-center gap-1 pl-1 text-2xs"
            >
              <Check :size="10" class="shrink-0" />已落库 {{ appliedCountOf(turn) }} 条
            </p>
          </template>

          <!--
            正在写的那段：**一条临时气泡，还没落库**，所以不进 `messages`——
            历史只有一份真源，收尾时它被落库的那条 assistant 记录顶掉。
          -->
          <div v-if="director.live || director.streaming" class="text-2xs">
            <p class="text-fg-4 mb-0.5 flex items-center gap-1">
              <Sparkles :size="10" class="text-accent animate-pulse" />
              AI 导演 · 正在写
            </p>
            <p
              class="border-accent/30 bg-base-1 text-fg-1 border px-2 py-1.5 leading-relaxed whitespace-pre-wrap"
            >
              {{ director.live
              }}<span class="bg-accent ml-px inline-block h-3 w-1.5 animate-pulse align-middle" />
            </p>
          </div>
          <!--
            这一轮走到哪了。长任务一跑几十分钟：没有一个在动的数字，分不清它是在干活还是
            卡死了。两句状态说明（正在重试 / 正在接回去）**都不是错误**——问模型那一下瞬时
            失败后端会自己重试，事件流断了那一轮也在后端照跑，所以用警示色的一行字，
            不占底下那块红色的错误面板。
          -->
          <div
            v-if="director.streaming"
            class="border-accent/30 bg-base-1 space-y-0.5 border px-2 py-1.5 text-2xs"
            role="status"
          >
            <p class="text-fg-2">{{ progress || '这一轮刚开始…' }}</p>
            <p v-if="director.retrying" class="text-st-review break-words">
              {{ director.retrying.reason
              }}<template v-if="director.retrying.wait"
                >，{{ Math.ceil(director.retrying.wait) }} 秒后自动重试</template
              >（第 {{ director.retrying.attempt }} / {{ director.retrying.of }} 次）。不用管它。
            </p>
            <p v-if="director.reconnecting" class="text-st-review">
              和后端的连接断了，正在接回去——这一轮在后台照跑，一个字都不会丢。
            </p>
            <p class="text-fg-4">
              它在后台运行：收起这一栏、换页面、刷新浏览器都不会打断，回来接着看。
            </p>
          </div>
          <!--
            工具足迹：「它现在在查什么」是这一栏最容易变成黑盒的地方。
            没成的那一步**不是给用户看的报错**——后端把错误回喂给模型，它常常自己换个做法再来，
            所以是警示色不是红色。只列最近几步（长任务一轮上百步），全貌由那行总数交代。
          -->
          <div v-if="director.trace.length" class="border-line-1 bg-base-2 border px-2 py-1.5">
            <p class="text-fg-4 mb-1 text-2xs">
              这一轮已经走了 {{ director.steps.total }} 步<template v-if="director.steps.failed"
                >，其中 {{ director.steps.failed }} 步没成、它自己换了做法</template
              ><template v-if="director.steps.total > director.trace.length"
                >（只列最近 {{ director.trace.length }} 步）</template
              >
            </p>
            <ul class="space-y-px">
              <li
                v-for="(t, i) in director.trace"
                :key="`${t.name}-${i}`"
                class="text-2xs flex items-start gap-1"
              >
                <Wrench
                  :size="10"
                  class="mt-px shrink-0"
                  :class="
                    t.running ? 'text-accent animate-pulse' : t.ok ? 'text-fg-4' : 'text-st-review'
                  "
                />
                <span class="font-mono" :class="t.ok ? 'text-fg-3' : 'text-st-review'">
                  {{ t.name }}
                </span>
                <span v-if="t.running" class="text-fg-4">…</span>
                <span v-else-if="!t.ok" class="text-st-review min-w-0 break-words">
                  {{ t.error || '这一步没成' }}
                </span>
              </li>
            </ul>
          </div>
          <!--
            一键全流程跑着。这一趟**不流式**（四步各自要先落库，后一步要用前一步真落进去的
            id），所以中间不会有字一个个出来——那更需要说清「在跑什么、大概多久」，
            静静灰掉几分钟是最糟的那种等待。
          -->
          <div
            v-if="director.autopiloting"
            class="border-accent/30 bg-base-1 border px-2 py-1.5 space-y-0.5"
          >
            <p class="text-fg-2 text-2xs flex items-center gap-1">
              <Wand :size="10" class="text-accent animate-pulse" />一键全流程正在跑
            </p>
            <p v-if="stageLine" class="text-fg-4 text-2xs break-words">{{ stageLine }}</p>
            <p class="text-fg-4 text-2xs">
              每一步都要落库，所以中间没有字一个个出来，通常要几分钟。跑完这里会列出每一步做了什么。
            </p>
          </div>
          <!--
            提案。**这里列出来的每一条，库里都还没有发生**——按下「采用」才落库。
            一轮拆解常常是「1 幕 + 8 镜」，所以按对象分组，每组能一起采用。
          -->
          <div v-for="g in groups" :key="g.target" class="space-y-1">
            <div class="flex items-center gap-1.5">
              <AppBadge tone="accent">{{ g.label }} · {{ g.ops.length }} 条</AppBadge>
              <template v-if="g.ops.length > 1">
                <AppButton
                  size="sm"
                  variant="primary"
                  :disabled="locked"
                  title="这一组一起落库。哪条失败了就留在原位显示原因，不影响其余几条"
                  @click="acceptGroup(g.ops)"
                >
                  <Check :size="10" />采用本组
                </AppButton>
                <AppButton
                  size="sm"
                  variant="ghost"
                  title="从待审列表里拿掉这一组。没落库的东西不需要「取消落库」"
                  @click="discardGroup(g.ops)"
                >
                  <X :size="10" />丢弃本组
                </AppButton>
              </template>
            </div>
            <div
              v-for="op in g.ops"
              :key="op.temp_id"
              class="border-line-1 bg-base-2 border"
              :class="failByTemp.get(op.temp_id) ? 'border-st-failed/40' : ''"
            >
              <div class="border-line-1 flex items-center gap-1.5 border-b px-2 py-1">
                <span class="text-fg-1 min-w-0 flex-1 truncate text-2xs">{{ opLabel(op) }}</span>
                <AppButton
                  size="sm"
                  variant="primary"
                  :disabled="locked"
                  title="落库这一条"
                  @click="accept(op)"
                >
                  <Check :size="10" />采用
                </AppButton>
                <AppButton
                  size="sm"
                  variant="ghost"
                  title="不要这一条。库里本来就没有它，所以只是从待审列表里拿掉"
                  @click="director.discard(op.temp_id)"
                >
                  <X :size="10" />
                </AppButton>
              </div>
              <div class="space-y-1 px-2 py-1.5">
                <p v-if="op.why" class="text-fg-3 text-2xs leading-relaxed">{{ op.why }}</p>
                <!-- before → after。**不是「它要改点东西」，而是改成什么样** -->
                <div
                  v-for="row in visibleRows(op)"
                  :key="row.key"
                  class="text-2xs flex items-baseline gap-1"
                >
                  <span class="text-fg-4 w-14 shrink-0 truncate" :title="row.label">
                    {{ row.label }}
                  </span>
                  <div class="min-w-0 flex-1">
                    <p v-if="op.before" class="text-fg-4 break-words">
                      {{ isLong(row.from) && !isOpen(keyOf(op, row)) ? clip(row.from) : row.from }}
                    </p>
                    <p class="break-words" :class="row.changed ? 'text-accent-hi' : 'text-fg-3'">
                      <span v-if="op.before" class="text-fg-4">→ </span
                      >{{ isLong(row.to) && !isOpen(keyOf(op, row)) ? clip(row.to) : row.to }}
                    </p>
                    <button
                      v-if="isLong(row.from) || isLong(row.to)"
                      class="text-fg-4 hover:text-fg-2 mt-px inline-flex items-center gap-0.5"
                      @click="toggle(keyOf(op, row))"
                    >
                      <component
                        :is="isOpen(keyOf(op, row)) ? ChevronDown : ChevronRight"
                        :size="10"
                      />
                      {{ isOpen(keyOf(op, row)) ? '收起' : '展开全文' }}
                    </button>
                  </div>
                </div>
                <p v-if="hiddenCount(op)" class="text-fg-4 text-2xs">
                  还有 {{ hiddenCount(op) }} 个字段没变；要全看关掉下面的「只看变化的」。
                </p>
                <!-- 「能落，但有点不对」——绝不静默丢掉 -->
                <ul v-if="op.warnings.length" class="space-y-px">
                  <li v-for="w in op.warnings" :key="w" class="text-st-review text-2xs break-words">
                    · {{ w }}
                  </li>
                </ul>

                <!-- 落库失败长在自己那张卡上，一条失败不影响其余几条已经落进去的 -->
                <div
                  v-if="failByTemp.get(op.temp_id)"
                  class="border-st-failed/40 bg-st-failed/5 border px-1.5 py-1"
                >
                  <p class="text-st-failed text-2xs">
                    {{ failByTemp.get(op.temp_id)?.error.title }}
                  </p>
                  <p class="text-fg-2 text-2xs mt-0.5 break-words">
                    {{ failByTemp.get(op.temp_id)?.error.detail }}
                  </p>
                  <ul class="text-fg-3 mt-0.5 space-y-px">
                    <li
                      v-for="s in failByTemp.get(op.temp_id)?.error.suggestions ?? []"
                      :key="s"
                      class="text-2xs"
                    >
                      · {{ s }}
                    </li>
                  </ul>
                  <p class="text-fg-4 mt-0.5 font-mono text-2xs">
                    {{ failByTemp.get(op.temp_id)?.error.code }}
                  </p>
                </div>
              </div>
            </div>
          </div>

          <!-- 认不回哪张卡的失败（没带 temp_id）也要显示——绝不静默丢掉 -->
          <div
            v-for="(f, i) in orphanFails"
            :key="`orphan-${i}`"
            class="border-st-failed/40 bg-st-failed/5 border px-2 py-1.5"
          >
            <p class="text-st-failed text-2xs">{{ f.error.title }}</p>
            <p class="text-fg-2 text-2xs mt-0.5 break-words">{{ f.error.detail }}</p>
            <ul class="text-fg-3 mt-0.5 space-y-px">
              <li v-for="s in f.error.suggestions" :key="s" class="text-2xs">· {{ s }}</li>
            </ul>
            <p class="text-fg-4 mt-0.5 font-mono text-2xs">{{ f.op }} · {{ f.error.code }}</p>
          </div>

          <!--
            这一次落了什么。落库是不可见的，不说一句就等于没发生——而**落成了的那张提案卡
            已经走掉了**，所以「同一批新建的角色接上了没有」「图排上没排上」只剩这里能说。
          -->
          <p v-if="director.lastApply && director.lastApply.count" class="text-st-done text-2xs">
            已落库 {{ director.lastApply.count }} 条{{
              director.lastApply.failed.length
                ? `，另有 ${director.lastApply.failed.length} 条没落成（原因贴在对应那张卡上）`
                : ''
            }}。
          </p>

          <!--
            一键全流程的回执。**四步都真落库了**，所以这不是提案：跳过、断掉、少排的图全部
            原样显示（硬约束 4）。`halted` 也不是失败——前面几步落进库的数据一条都没回滚。
          -->
          <div
            v-if="director.lastAutopilot"
            class="border-line-1 bg-base-2 space-y-1 border px-2 py-1.5"
          >
            <div class="flex flex-wrap items-center gap-1.5">
              <AppBadge :tone="director.lastAutopilot.halted ? 'warn' : 'ok'">
                <Wand :size="10" />一键全流程{{
                  director.lastAutopilot.halted ? ' · 断在半路' : ''
                }}
              </AppBadge>
              <span class="text-st-done text-2xs">
                已落库 {{ director.lastAutopilot.count }} 条
              </span>
              <span v-if="director.lastAutopilot.failed.length" class="text-st-failed text-2xs">
                · {{ director.lastAutopilot.failed.length }} 条没落成（原因单独列在上面）
              </span>
            </div>
            <p class="text-fg-4 text-2xs">
              读的是 {{ director.lastAutopilot.script.chars }} 字的剧本原文<template
                v-if="director.lastAutopilot.script.saved"
                >（已存进这个工程{{
                  director.lastAutopilot.script.replaced ? '，替换了原来那份' : ''
                }}）</template
              >。
            </p>
            <!-- 四步各自做了什么。被打断的那一步带四要素错误，前面几步照旧算落成了 -->
            <div
              v-for="(st, i) in director.lastAutopilot.stages"
              :key="`${st.stage}-${i}`"
              class="border-line-1 space-y-0.5 border-l pl-1.5"
            >
              <p class="text-fg-2 text-2xs break-words">
                {{ i + 1 }}. {{ st.label }}
                <span class="text-fg-4">· 提案 {{ st.ops }} 条 / 落库 {{ st.count }} 条</span>
              </p>
              <p v-if="st.reply" class="text-fg-3 text-2xs leading-relaxed break-words">
                {{ st.reply }}
              </p>
              <p v-if="st.images_dropped" class="text-fg-4 text-2xs">
                按设置摘掉了 {{ st.images_dropped }} 句「长什么样」：这一趟不出参考图。
              </p>
              <p v-if="st.warning" class="text-st-review text-2xs break-words">
                · {{ st.warning }}
              </p>
              <div
                v-if="st.error"
                class="border-st-failed/40 bg-st-failed/5 border px-1.5 py-1 space-y-0.5"
              >
                <p class="text-st-failed text-2xs">{{ st.error.title }}</p>
                <p class="text-fg-2 text-2xs break-words">{{ st.error.detail }}</p>
                <ul class="text-fg-3 space-y-px">
                  <li v-for="s in st.error.suggestions" :key="s" class="text-2xs">· {{ s }}</li>
                </ul>
                <p class="text-fg-4 font-mono text-2xs">{{ st.error.code }}</p>
              </div>
            </div>
            <!-- 参考图：排了几张，或者为什么没排。**跳过不是失败，但必须说出来** -->
            <p class="text-fg-4 text-2xs">
              参考图：<template v-if="director.lastAutopilot.images.queued"
                >已排
                {{ director.lastAutopilot.images.queued }}
                张进队列，进度在底部控制台的任务框里看</template
              >
              <template v-else-if="!director.lastAutopilot.images.auto"
                >这一趟按设置没让它出图</template
              >
              <template v-else-if="!director.lastAutopilot.images.configured"
                >还没配出图服务，素材照旧建好了</template
              >
              <template v-else>这一趟没有要出的图</template>。
            </p>
            <ul v-if="director.lastAutopilot.images.skipped.length" class="space-y-px">
              <li
                v-for="(s, i) in director.lastAutopilot.images.skipped"
                :key="`img-skip-${i}`"
                class="text-st-review text-2xs break-words"
              >
                · {{ s }}
              </li>
            </ul>
            <p v-if="director.lastAutopilot.scenes.length" class="text-fg-4 text-2xs break-words">
              这一趟拆了分镜的幕：{{
                director.lastAutopilot.scenes.map((s) => s.title || s.id).join('、')
              }}
            </p>
            <!-- 超出上限的幕、转满轮数的那一步、断掉的那一步都在这里 -->
            <ul v-if="director.lastAutopilot.warnings.length" class="space-y-px">
              <li
                v-for="w in director.lastAutopilot.warnings"
                :key="w"
                class="text-st-review text-2xs flex items-start gap-1"
              >
                <TriangleAlert :size="10" class="mt-px shrink-0" />
                <span class="min-w-0 break-words">{{ w }}</span>
              </li>
            </ul>
            <p class="text-fg-4 text-2xs leading-relaxed">{{ director.lastAutopilot.note }}</p>
          </div>

          <!-- 「顺带发生了什么」——手动采用与一键全流程两份回执共用这一块 -->
          <div v-if="appliedRows.length" class="space-y-1">
            <div
              v-for="row in appliedRows"
              :key="row.key"
              class="border-line-1 bg-base-2 border px-2 py-1"
            >
              <p class="text-fg-3 text-2xs">
                {{ row.label
                }}<span v-if="row.headline" class="text-fg-2"> · {{ row.headline }}</span>
              </p>
              <ul class="mt-0.5 space-y-px">
                <li
                  v-for="n in row.notes"
                  :key="n.text"
                  class="text-2xs break-words"
                  :class="n.tone === 'done' ? 'text-st-done' : 'text-st-review'"
                >
                  · {{ n.text }}
                </li>
              </ul>
            </div>
          </div>
        </div>

        <div class="border-line-1 shrink-0 space-y-1.5 border-t p-2">
          <!-- 四要素错误照原样显示。开流前失败与半路挂了走的是同一条 -->
          <ErrorPanel :error="director.lastError" @dismiss="director.clearError()" />

          <!-- chip 只把话填进输入框，不直接发送：发出去之前用户还能改 -->
          <div v-if="quickActions.length && !locked" class="flex flex-wrap gap-1">
            <button
              v-for="q in quickActions"
              :key="q"
              class="border-line-1 bg-base-2 text-fg-3 hover:text-fg-1 hover:bg-base-3 rounded-sm border px-1.5 py-px text-2xs"
              @click="draft = q"
            >
              {{ q }}
            </button>
          </div>
          <!--
            待随下一条消息发送的附件。**这几份会跟着消息一起走**（不再灌进输入框）：
            每条还带着「按什么读的 / 有没有截断」这些必须显示出来的话。
          -->
          <div v-if="director.attached.length" class="space-y-1">
            <div
              v-for="att in director.attached"
              :key="att.filename"
              class="border-line-1 bg-base-2 border px-1.5 py-1"
            >
              <div class="flex items-center gap-1">
                <Paperclip :size="10" class="text-fg-4 shrink-0" />
                <span class="text-fg-2 min-w-0 flex-1 truncate text-2xs" :title="att.filename">
                  {{ att.filename }}
                </span>
                <span class="text-fg-4 shrink-0 text-2xs">
                  {{ att.kind_label }} · {{ att.chars }} 字
                </span>
                <AppBadge v-if="att.truncated" tone="warn">已截断</AppBadge>
                <button
                  class="text-fg-4 hover:text-fg-2 shrink-0"
                  title="把这份附件从待发送列表里拿掉——它就不会跟着下一条消息走了"
                  :disabled="locked"
                  @click="director.forgetAttachment(att.filename)"
                >
                  <X :size="10" />
                </button>
              </div>
              <!-- 「按 gb18030 读的」「日期是原始值」这类话必须显示，否则用户不知道读到了什么 -->
              <ul v-if="att.notes.length" class="mt-0.5 space-y-px">
                <li v-for="n in att.notes" :key="n" class="text-fg-4 text-2xs break-words">
                  · {{ n }}
                </li>
              </ul>
            </div>
          </div>
          <label class="text-fg-3 my-1 flex shrink-0 items-center gap-2 text-xs"
            >{{
              productionMode === 'frames' ? '制帧' : productionMode === 'direct' ? '直出' : '发送'
            }}
            · 目标
            <select
              v-model="creationGoal"
              :disabled="locked"
              class="bg-base-2 border-line-1 text-fg-1 min-w-0 flex-1 rounded border px-2 py-1"
            >
              <option value="auto">自动识别</option>
              <option value="screenplay">编写完整剧本</option>
              <option value="storyboard">制作完整分镜</option>
              <option value="chat">讨论与局部修改</option>
            </select>
          </label>

          <p class="text-fg-4 text-2xs" aria-live="polite">{{ sendHint }}</p>
          <textarea
            ref="composer"
            v-model="draft"
            rows="3"
            :placeholder="placeholder"
            :disabled="locked"
            class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 w-full resize-none border px-1.5 py-1 text-2xs leading-relaxed outline-none focus:border-accent/50 disabled:opacity-50"
            @keydown.enter.exact="onComposerEnter"
          />

          <!-- 停靠栏能被拖窄，所以这一排允许换行——挤成一行会把「发送」推出去 -->
          <div class="flex flex-wrap items-center gap-1.5">
            <!--
              附件：抽成文字填进输入框，**不落库、不落盘、不出网**。
              `accept` 只认后端那一份（`core/doctext.py::KINDS`），前端不写死后缀清单。
            -->
            <input
              ref="filePicker"
              type="file"
              multiple
              class="hidden"
              :accept="director.attachInfo?.accept"
              @change="onPicked($event)"
            />
            <AppButton
              size="sm"
              variant="ghost"
              :disabled="!director.attachInfo || locked"
              :title="
                director.attachInfo
                  ? `一份 Word / Excel / PPT / 文本 → 一张附件卡，随消息一起发送（最大 ${director.attachInfo.max_mb} MB，最多 ${director.attachInfo.max_chars} 字）。${director.attachInfo.note}`
                  : '还在读这一栏的配置'
              "
              @click="pickFile()"
            >
              <Paperclip :size="10" />{{ director.attaching ? '抽文字…' : '附件' }}
            </AppButton>
            <label
              class="text-fg-4 flex items-center gap-1 text-2xs"
              title="整幕覆盖那种提案 before/after 大半是同值，全列出来反而看不清"
            >
              <input v-model="onlyChanged" type="checkbox" class="accent-accent h-3 w-3" />
              只看变化的
            </label>
            <AppButton
              v-if="director.hasPending"
              size="sm"
              variant="ghost"
              title="全部丢弃。库里本来就没有它们，所以只是清空待审列表"
              @click="director.discardAll()"
            >
              <X :size="10" />全丢
            </AppButton>
            <AppButton
              v-if="director.hasPending"
              size="sm"
              variant="primary"
              :disabled="locked"
              title="把待审的每一条都落库。失败的留在原位显示原因"
              @click="acceptAll()"
            >
              <Check :size="10" />全部采用
            </AppButton>
            <div class="ml-auto flex items-center gap-1.5">
              <AppButton
                v-if="director.streaming"
                size="sm"
                :disabled="director.stopping"
                title="停下这一轮。停不是失败：已经说过的话与攒出的提案会落成记录，刷新也不丢，之后还能点「继续」"
                @click="director.stop(pid)"
              >
                <Square :size="10" />{{ director.stopping ? '正在停…' : '停' }}
              </AppButton>
              <AppButton
                v-else
                size="sm"
                variant="primary"
                :disabled="!canSend || locked"
                :title="sendHint"
                @click="send()"
              >
                <Send :size="10" />发送
              </AppButton>
            </div>
          </div>
          <!-- 用的是哪个端。整段返回的端不会有 delta，那不是卡住了 -->
          <p v-if="director.llm" class="text-fg-4 text-2xs">
            {{ director.llm.label }}
            <span v-if="director.llm.model" class="font-mono">· {{ director.llm.model }}</span>
            <span v-if="!director.llm.supports_stream"> · 这个端整段返回，出字之前会静一会儿 </span>
            <span v-else-if="!director.llm.supports_tools">
              · 这个端不支持工具调用，走一次性产出提案的退化路径
            </span>
          </p>
          <p v-if="director.note" class="text-fg-4 text-2xs">{{ director.note }}</p>
        </div>
      </template>
    </div>
  </AppPanel>
</template>
