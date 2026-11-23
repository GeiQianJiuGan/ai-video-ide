import type { ProductionMode } from '@/app/productionNavigation'
/**
 * AI 导演协作栏 store（剧本页与幕流程图页共用这一份）。
 *
 * 与 stores/flow.ts 同构：pid 由页面传入、`busy` + `lastError`、动作后重拉。
 *
 * 六个刻意的取舍：
 *   1. **待审提案能活过刷新**——它不存在前端内存里，而是从历史里最后一条 `proposal`
 *      记录恢复出来的；后面若已经有 `applied` 记录，说明这一批审完了，不再恢复。
 *      审到一半刷新页面还得从头聊一遍，那一半功夫就白费了。
 *   2. **丢弃就是把 op 改成 'reject'**——照 story 的老规矩。本地直接把它从待审列表里拿掉，
 *      不发请求：没落库的东西不需要「取消落库」。
 *   3. **一条失败不影响其余**——`apply` 回来的 `failed` 留在 `lastApply` 里显示（含
 *      suggestions），成功的那几条正常消失。
 *   4. **LLM 没配置不是错误**——`llm.configured === false` 时页面显示去设置页的引导；
 *      这一栏关掉，流程图手动编排照旧能走完全程。
 *   5. **说话 = 起一轮后台协作，再订阅它的事件**（`send()` → `startRun` + `follow`）：
 *      文字进 `live`、工具调用进 `trace`、提案一条条进 `pending`——**提案产出即可审**，
 *      不用等这一轮说完。那一轮跑在后端的后台任务里，**不绑在这条连接上**：流里的 `error`
 *      已经被接口层抛成 `ApiError`，所以这里对「没起来」与「半路挂了」只有一套处理。
 *   6. **点「停」= 请后端停下那一轮**（`stop()`），不是掐断连接。停不是失败：已经收到的
 *      照旧有效，而且**后端会把它们落成记录**再收尾——以前这一轮什么都不落，界面只能挂
 *      一句「刷新会丢」。
 *   7. **附件只是输入法**（`attach()`）：一份 Word 剧本 / Excel 分镜表抽成文字**塞进
 *      `draft`**，没落库、没落盘、没出网，也不要求配好 LLM。抽出来什么用户先看得见、
 *      改得动，按下发送才跟着那句话一起走；`attached` 留着「按 gb18030 读的」
 *      「太长截断了」这些话，界面必须显示出来。
 *   8. **免确认模式改的只是「谁按下那一下」**（`auto.apply`，来自设置页）：开着时
 *      `send()` 收到的 `done` 里已经带着落库回执，所以这里**立刻把落成了的那几条移出
 *      `pending`**——留着它们等于给用户一颗会把同样的东西再落一遍的「采用」。
 *      失败的那几条照旧留下显示原因。口径只有后端一份，前端不猜开没开。
 *   9. **一键全流程（`autopilot()`）不是 chat 的一种**：它自己就是四步落库，回来的
 *      `stages` / `warnings` / `images.skipped` 必须原样显示（跳过不是失败，但必须说出来），
 *      半路断了也是 201 + `halted`——已经落的一条都不回滚，所以照样要重拉历史与流程图。
 *  10. **断线自动接回去**（`follow()`）：流没等到收尾事件就断了，不是这一轮的失败——
 *      它在后端照跑。带着最后收到的序号再订阅一次，一个字都不丢；实在连不上后端才报错。
 *  11. **刷新页面 / 换工程回来也接得上**（`load()`）：历史里的 `run` 块说有一轮在跑，
 *      就从头回放它已经发生的事，再跟着直播。长任务要跑几十分钟，不该要求这一页一直开着。
 *  12. **没做完不是失败**（`unfinished`）：转满轮数、连续空转、被停下、半路出错，记在那条
 *      assistant 记录的 `ended` 上——判据来自历史而不是内存，刷新之后「继续」还在。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { ApiError } from '@/shared/api/client'
import { useShellStore } from '@/stores/shell'
import {
  directorApi,
  type DirectorApply,
  type DirectorAttachment,
  type DirectorAutoApplied,
  type DirectorAutopilot,
  type DirectorDone,
  type DirectorEnded,
  type DirectorHistory,
  type DirectorOp,
  type DirectorRetry,
  type DirectorRun,
  type DirectorRunEvent,
  type DirectorScope,
  type DirectorStarted,
  type DirectorToolStep,
  type DirectorTurn,
} from '@/shared/api/director'

/** 从一条 proposal 记录里把 ops 取出来。坏数据退回空数组，不抛。 */
function opsOf(turn: DirectorTurn): DirectorOp[] {
  const raw = (turn.content as { ops?: unknown }).ops
  return Array.isArray(raw) ? (raw as DirectorOp[]) : []
}

/** 这一轮 AI 动过哪些工具。`running` 是「开始了还没回来」。 */
export interface ToolTrace {
  name: string
  running: boolean
  ok: boolean
  /** 失败时的一句话标题。 */
  error: string
}

/** 足迹只留最近这么多步。长任务一轮上百次工具调用，全留着这一栏就只剩这一列了。 */
const TRACE_KEEP = 8
/** 流断了之后最多接回去试几次。间隔逐次拉长（1 秒、2 秒…封顶 5 秒），总共二十秒出头。 */
const RECONNECT_TRIES = 6
/** 哪几种收尾算「没做完」（界面给一颗「继续」）。`done` 是说完了，不算。 */
const UNFINISHED = new Set<string>(['limit', 'stall', 'json', 'stopped', 'error'])

/**
 * 「继续」发出去的那句话。**它是一条普通的 user 消息**——用户回头看得见这一下到底跟 AI
 * 说了什么；后端没有「续跑」这个概念，接着做靠的是它自己用读工具看清现状。
 */
export const CONTINUE_PROMPT =
  '继续完成上一轮没做完的部分。先用读工具看清现在库里已经有什么，已经有的不要重复提。'

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export const useDirectorStore = defineStore('director', () => {
  const history = ref<DirectorHistory | null>(null)
  /** 待审的提案。空数组 = 没有要审的东西。 */
  const pending = ref<DirectorOp[]>([])
  /** 最近一次落库的结果，含失败的每一条与四要素错误。 */
  const lastApply = ref<DirectorApply | null>(null)
  /** 最近一次「一键全流程」的回执。四步都真落库了，所以它一直显示到下一次开口说话。 */
  const lastAutopilot = ref<DirectorAutopilot | null>(null)
  /** true = 一键全流程正在跑。与 `busy` 分开：那一趟要好几分钟，界面得说清在跑哪一步。 */
  const autopiloting = ref(false)
  /** true = 这一轮走的是不支持工具调用的退化路径（提案形状一样，只是提示一句）。 */
  const degraded = ref(false)

  /** 正在写的那段话（流式）。收尾后清空——那时候它已经落成一条 assistant 记录了。 */
  const live = ref('')
  /** 这一轮的工具足迹，**只留最近 `TRACE_KEEP` 步**。下一轮开始时清掉。 */
  const trace = ref<ToolTrace[]>([])
  /** 这一轮一共走完了几步工具调用、其中几步没成（足迹被截短之后靠它交代全貌）。 */
  const steps = ref({ total: 0, failed: 0 })
  /** true = 正订阅着一轮在跑的协作。用来画光标、进度与「停」按钮。 */
  const streaming = ref(false)
  /**
   * 正订阅着的那一轮（没有就是 null）。`rounds` / `limit` / `ops` 跟着事件走——
   * 长任务得说清「走到第几轮了、攒了几条」，而不是只有一个转圈。
   */
  const run = ref<DirectorRun | null>(null)
  /** true = 起那一轮的请求还没回来。很短，但这一下也不该能连点两次。 */
  const starting = ref(false)
  /** true = 已经请后端停下那一轮，正等它把记录落完。 */
  const stopping = ref(false)
  /** 问模型那一下瞬时失败、后端正在等着重试时是那条说明，否则 null。**这不是错误。** */
  const retrying = ref<DirectorRetry | null>(null)
  /** true = 和后端的事件流断了，正在接回去（那一轮在后端照跑）。 */
  const reconnecting = ref(false)

  /**
   * 待随下一条消息发送的附件。**它是真正会跟着消息走的东西**（不再灌进输入框）：
   * 发送时一并交给 `startRun`，那一轮起来之后清空（没起来就原样留着）。每条还带着「按什么读的 / 有没有截断」
   * 这些必须显示出来的话。
   */
  const attached = ref<DirectorAttachment[]>([])
  /** true = 正在抽某一份附件。与 `busy` 分开：抽文字不该把整栏锁住。 */
  const attaching = ref(false)

  const busy = ref(false)
  const lastError = ref<ApiError | null>(null)

  /** 当前那条订阅流的 abort 句柄。刻意不放进 ref：它不参与渲染。 */
  let running: AbortController | null = null
  /**
   * 第几次订阅。每次 `follow()` / `detach()` 都 +1；旧的那次循环醒来发现对不上就自己退出，
   * 一个字都不再往状态里写——换工程之后，上一个工程那一轮的提案不该冒到这一个工程的栏里。
   */
  let session = 0
  /** 正订阅着的是哪个工程的。 */
  let followingPid = ''

  const turns = computed<DirectorTurn[]>(() => history.value?.turns ?? [])
  /** 只把人与 AI 说的话画成气泡；提案那几条走右边的 Diff 列表。 */
  const messages = computed(() =>
    turns.value.filter((t) => t.role === 'user' || t.role === 'assistant'),
  )
  /**
   * 还在等审的那条 `proposal` 记录的 id（没有就是空串）。判据与 `restorePending()` 完全一致
   * ——**最后一条 `proposal`/`applied` 记录是 `proposal`**，说明它后面还没落库、正摆在右栏
   * 等采用。协作栏据此把它**从历史 Diff 里跳过**：它作为可操作的分组卡在底部显示，历史区再
   * 画一遍就成了两份。除它之外的每条 `proposal` 都是「这一轮 AI 改了什么」的只读留存
   * （免确认 / 一键全流程落完的那几条正是这一种——待审列表已归零，但改动前后照样看得见）。
   */
  const livePendingTurnId = computed(() => {
    const last = [...turns.value]
      .reverse()
      .find((t) => t.role === 'proposal' || t.role === 'applied')
    return last && last.role === 'proposal' ? last.id : ''
  })
  /**
   * 上一轮**没做完**时是那条 assistant 记录的 id 与收尾方式，否则 null。
   *
   * 判据：对话里最后一句是 AI 说的，且它的 `content.ended` 是「没做完」那几种（转满轮数 /
   * 空转 / 参数损坏 / 被停下 / 出错）。**它来自历史而不是内存**——后台那一轮可能在没人看的
   * 时候结束，刷新页面之后那颗「继续」也得还在。
   */
  const unfinished = computed<{ id: string; ended: DirectorEnded } | null>(() => {
    const last = [...turns.value].reverse().find((t) => t.role === 'user' || t.role === 'assistant')
    if (!last || last.role !== 'assistant') return null
    const ended = String((last.content as { ended?: unknown }).ended ?? '')
    return UNFINISHED.has(ended) ? { id: last.id, ended: ended as DirectorEnded } : null
  })
  const llm = computed(() => history.value?.llm ?? null)
  const configured = computed(() => Boolean(history.value?.llm.configured))
  const note = computed(() => history.value?.note ?? '')
  const hasPending = computed(() => pending.value.length > 0)
  /**
   * 免确认与一键全流程的当前口径（设置页那一组）。**唯一真源在后端**——前端既不猜
   * 开没开，也不记 `max_scenes` 的默认值。历史还没拉回来时是 null，此时那颗按钮 disabled。
   */
  const auto = computed(() => history.value?.auto ?? null)
  /** true = 提案会在产出的同一个请求里落库。这一栏的措辞与按钮都得跟着改。 */
  const autoApply = computed(() => Boolean(history.value?.auto.apply))
  /**
   * 附件能收什么。**后端那一份是唯一口径**（`core/doctext.py::KINDS`）——
   * 界面上的 `accept` 与「最大 N MB」都读它，前端不写死第二张后缀清单。
   * 历史还没拉回来时是 null，此时那颗按钮 disabled。
   */
  const attachInfo = computed(() => history.value?.attach ?? null)

  function clearError(): void {
    lastError.value = null
  }

  async function guarded<T>(run: () => Promise<T>): Promise<T> {
    busy.value = true
    try {
      const out = await run()
      lastError.value = null
      return out
    } catch (err) {
      lastError.value = err instanceof ApiError ? err : null
      throw err
    } finally {
      busy.value = false
    }
  }

  /** 从历史里恢复待审提案：最后一条 proposal 之后没有 applied，才算还没审完。 */
  function restorePending(): void {
    const rows = turns.value
    const last = [...rows].reverse().find((t) => t.role === 'proposal' || t.role === 'applied')
    pending.value = last && last.role === 'proposal' ? opsOf(last) : []
  }

  /** 把正在写的那段话、足迹与那几条状态说明清掉。新的一轮开始 / 放手时用。 */
  function resetLive(): void {
    live.value = ''
    trace.value = []
    steps.value = { total: 0, failed: 0 }
    retrying.value = null
    reconnecting.value = false
  }

  /**
   * 放手：不再订阅（**那一轮在后端照跑**）。换工程时用——回到那个工程时 `load()` 会看见
   * 它还在跑，再接回去。
   */
  function detach(): void {
    session += 1
    running?.abort()
    running = null
    followingPid = ''
    streaming.value = false
    stopping.value = false
    run.value = null
    resetLive()
  }

  /**
   * 拉历史。**顺带把在后台跑着的那一轮接回来**：刷新了页面、换了工程又回来，
   * `run` 块说它还在跑，就从头回放它已经发生的事再跟着直播（`follow`，不等它）。
   *
   * 正订阅着这个工程的那一轮时只换历史、不动待审列表——那几条是事件流一条条送来的，
   * 拿「最后一条 proposal 记录」去盖只会盖成上一轮的。
   */
  async function load(pid: string): Promise<void> {
    if (followingPid && followingPid !== pid) detach()
    await guarded(async () => {
      const state = await directorApi.history(pid)
      history.value = state
      if (streaming.value && followingPid === pid) return
      restorePending()
      if (state.run?.status === 'running') {
        pending.value = []
        resetLive()
        void follow(pid, state.run, 0)
      }
    })
  }

  /** 一次工具调用的开始 / 结束落到足迹上。`done` 认最近那条同名的未完成项。 */
  function noteTool(step: DirectorToolStep): void {
    if (step.phase === 'start') {
      const row = { name: step.name, running: true, ok: true, error: '' }
      trace.value = [...trace.value, row].slice(-TRACE_KEEP)
      return
    }
    steps.value = {
      total: steps.value.total + 1,
      failed: steps.value.failed + (step.ok === false ? 1 : 0),
    }
    const rows = [...trace.value]
    for (let i = rows.length - 1; i >= 0; i -= 1) {
      const row = rows[i]
      if (row && row.name === step.name && row.running) {
        rows[i] = {
          name: step.name,
          running: false,
          ok: step.ok !== false,
          error: step.error ?? '',
        }
        break
      }
    }
    trace.value = rows
  }

  /**
   * 免确认模式的落库回执（`chat` / `done` 都可能带它）。
   *
   * **`auto_applied === false` 不是失败**，只是「没落库不是因为出错」，此时什么都不用做。
   * 开着时这几条**这一刻已经在库里了**，所以必须立刻把它们从 `pending` 里拿掉——留着
   * 等于给用户一颗会把同样的东西再落一遍的「采用」。失败的那几条留下继续显示原因，
   * 和手动按「采用」之后的口径完全一样（`apply()`）。
   */
  function noteAutoApplied(done: DirectorAutoApplied): void {
    if (!done.auto_applied) return
    const failed = done.failed ?? []
    lastApply.value = { applied: done.applied ?? [], failed, count: done.count ?? 0 }
    // 库真的变了：招呼开着的那一页重拉（`shell.appliedTick`，流程图 / 剧本页都盯着它）。
    // **由 store 来喊而不是协作栏组件**：那一轮跑在后台，收尾时这一栏很可能是收起来的
    // （组件已经卸载），可幕与镜头已经落进库了，页面上不该还是旧的。
    if ((done.count ?? 0) > 0) useShellStore().bumpApplied()
    const keep = new Set(failed.map((f) => f.temp_id ?? ''))
    pending.value = pending.value.filter((op) => keep.has(op.temp_id))
  }

  /**
   * 说一句话：起一轮后台协作，然后订阅它（不等它讲完）。**不落业务库**——回来的只是提案。
   *
   * 回 `true` = 那一轮**起来了**（之后的进展看 `streaming` / `run`）；`false` = 没起来，
   * 原因在 `lastError`。**没起来时附件与手上的待审提案原样留着**：消息是空的 / LLM 没配 /
   * 已经有一轮在跑，都不该让用户把挂好的那份剧本再传一遍。
   *
   * **免确认模式开着时是唯一的例外**：收尾那条 `done` 里带着落库回执，那几条这一刻已经在
   * 库里了，交给 `noteAutoApplied()` 把它们移出待审列表。口径只有后端一份，这里不猜开没开。
   *
   * `scope` 只透传给后端拼系统提示词（剧本页 / 流程图页），不落库：两页共用同一个会话。
   */
  async function send(
    pid: string,
    message: string,
    scope: DirectorScope = 'flow',
    productionMode?: ProductionMode,
  ): Promise<boolean> {
    if (streaming.value || starting.value || autopiloting.value) return false
    lastError.value = null
    starting.value = true
    let started: DirectorStarted
    try {
      started = await directorApi.startRun(pid, message, scope, [...attached.value], productionMode)
    } catch (err) {
      lastError.value = err instanceof ApiError ? err : null
      return false
    } finally {
      starting.value = false
    }
    // 起来了：这几份附件归这条消息了，手上那几条陈旧的待审提案让位给这一轮。
    attached.value = []
    lastApply.value = null
    lastAutopilot.value = null
    degraded.value = false
    pending.value = []
    resetLive()
    // 自己那句话直接接在历史后面（后端把刚落的那条 user 记录带回来了），不用再拉一遍。
    if (history.value) {
      history.value = {
        ...history.value,
        turns: [...history.value.turns, started.turn],
        run: started.run,
      }
    }
    void follow(pid, started.run, 0)
    return true
  }

  /** 一条事件落到状态上。收尾事件（`done`）原样回给调用方，别的回 null。 */
  function onEvent(event: DirectorRunEvent): DirectorDone | null {
    const now = run.value
    if (event.event === 'round') {
      if (now) run.value = { ...now, rounds: event.data.n, limit: event.data.limit }
      retrying.value = null
    } else if (event.event === 'delta') {
      live.value += event.data.text
      retrying.value = null
    } else if (event.event === 'tool') {
      noteTool(event.data)
      retrying.value = null
    } else if (event.event === 'op') {
      pending.value = [...pending.value, event.data]
      // 条数以手上这份为准，不在快照的数上累加：接回去从头回放时，快照里的 `ops` 已经
      // 把这几条数过一遍了，再加就成了两倍。
      if (now) run.value = { ...now, ops: pending.value.length }
    } else if (event.event === 'retry') {
      // 失败那次已经写出来的字不算数：重试会把这一轮重写一遍，不拿掉就是两份。
      // 后端数的是字符（码点），所以这里也按码点切，别把一个表情切成两半。
      const chars = Array.from(live.value)
      live.value = chars.slice(0, Math.max(0, chars.length - event.data.discard)).join('')
      retrying.value = event.data
    } else if (event.event === 'done') {
      return event.data
    }
    return null
  }

  /**
   * 订阅一轮在后端跑着的协作，直到它收尾。**从不抛**——结局都落在状态上。
   *
   * 四种结局，后端都已经把记录落好了，所以收尾一律重拉历史：
   *   · 收到 `done`：正常说完 / 转满轮数 / 被停下（看 `ended`）。待审列表以 `done.ops`
   *     为准——中途断线漏收的 `op` 事件也都在里面；
   *   · 流里来了 `error`（接口层抛成 `ApiError`）：后端已经把它记在那条 assistant 记录上，
   *     对话里照历史画出来（记录没拉到时才进 `lastError` 兜底）；已经攒出的提案照历史恢复；
   *   · **流断了但那一轮还在跑**：带着最后收到的序号接回去（`RECONNECT_TRIES` 次，间隔
   *     逐次拉长）。这不是那一轮的失败，所以期间只亮「正在接回去」，不报错；
   *   · 它在我们断线期间自己讲完了，或者后端重启过（`NOT_FOUND` + `run_id`）：照历史对齐。
   *
   * `session` 对不上就立刻退出、什么都不写：用户已经换了工程（`detach`）或开了新的一轮。
   */
  async function follow(pid: string, target: DirectorRun, after = 0): Promise<void> {
    const mine = ++session
    followingPid = pid
    // 从头回放时进度也从头数（`round` / `op` 事件会把它们重新走到位）；快照里的数只在
    // 第一条事件到来之前当个占位，免得界面闪一下「第 0 轮」。
    run.value = { ...target }
    streaming.value = true
    let cursor = after
    let done: DirectorDone | null = null
    let failure: ApiError | null = null
    let settled = false
    let misses = 0
    try {
      while (!settled) {
        const ctl = new AbortController()
        running = ctl
        try {
          for await (const event of directorApi.followRun(pid, target.id, cursor, ctl.signal)) {
            if (mine !== session) return
            cursor = event.seq || cursor
            misses = 0
            reconnecting.value = false
            done = onEvent(event) ?? done
          }
          settled = done !== null
        } catch (err) {
          if (mine !== session) return
          const gone =
            err instanceof ApiError && err.code === 'NOT_FOUND' && 'run_id' in err.relatedIds
          if (gone) settled = true
          else if (err instanceof ApiError && err.code !== 'NETWORK_ERROR') {
            failure = err
            settled = true
          }
        }
        // 流是被 `detach()` 掐断的（换了工程 / 清空了记录）：它会照常结束而不是抛，
        // 所以这里得再对一次——不然下面就替一个已经放手的工程亮起「正在接回去」了。
        if (mine !== session) return
        if (settled) break
        // 流没等到收尾就断了。那一轮在后端照跑：看看它还在不在，在就接回去。
        misses += 1
        reconnecting.value = true
        await sleep(Math.min(1000 * misses, 5000))
        if (mine !== session) return
        try {
          const state = await directorApi.history(pid)
          if (mine !== session) return
          settled = state.run?.id !== target.id
        } catch (err) {
          if (mine !== session) return
          const offline = err instanceof ApiError && err.code === 'NETWORK_ERROR'
          if (!offline || misses >= RECONNECT_TRIES) {
            failure = err instanceof ApiError ? err : null
            settled = true
          }
        }
      }
      const fresh = await directorApi.history(pid).catch(() => null)
      if (mine !== session) return
      if (fresh) history.value = fresh
      // 那一轮出错时后端把四要素记在了那条 assistant 记录上，对话里已经画出来了——
      // 底下的错误面板就不再报第二遍（同一件事两块红色，看着像出了两个错）。
      // 记录没拉到 / 没记上（后端根本连不上）时才用面板兜底，绝不让它悄悄消失。
      if (failure && unfinished.value?.ended !== 'error') lastError.value = failure
      // 那段正在写的话交给刚落下的那条 assistant 气泡——历史只有一份真源。
      live.value = ''
      if (done) {
        degraded.value = done.degraded
        pending.value = [...done.ops]
        noteAutoApplied(done)
      } else if (fresh) {
        restorePending()
      }
    } finally {
      if (mine === session) {
        running = null
        followingPid = ''
        streaming.value = false
        stopping.value = false
        retrying.value = null
        reconnecting.value = false
        run.value = null
      }
    }
  }

  /**
   * 点「停」：请后端停下那一轮。**停不是失败**——后端先把已经说过的话与攒出的提案落成
   * 记录，再用一条 `done`（`stopped`）收尾，订阅那边（`follow`）照常重拉历史。
   * 所以这里成功时什么都不用收拾；只有这一下请求本身没发成才报错。
   */
  async function stop(pid: string): Promise<void> {
    const target = run.value
    if (!target || stopping.value) return
    stopping.value = true
    try {
      await directorApi.stopRun(pid, target.id)
    } catch (err) {
      lastError.value = err instanceof ApiError ? err : null
      stopping.value = false
    }
  }

  /**
   * 一份附件 → 一段纯文本，挂进待发送列表（`attached`）。**一行库都不动，也不出网。**
   * 文字不再灌进输入框：它作为独立字段随下一条消息一起走（见 `send()`）。
   *
   * 抽不了（.pdf / .doc / 太大 / 整份都是图）时回 null，原因连 suggestions 一起进
   * `lastError`——和这一栏其它失败同一个显示位置。**刻意不走 `guarded()`**：
   * 抽文字不该把「停」和已经在手上的提案一起锁住。
   */
  async function attach(pid: string, file: File): Promise<DirectorAttachment | null> {
    attaching.value = true
    try {
      const out = await directorApi.attach(pid, file)
      lastError.value = null
      attached.value = [...attached.value, out]
      return out
    } catch (err) {
      lastError.value = err instanceof ApiError ? err : null
      return null
    } finally {
      attaching.value = false
    }
  }

  /** 把某一份附件从待发送列表里拿掉——拿掉之后它就不会跟着下一条消息走了。 */
  function forgetAttachment(filename: string): void {
    const at = attached.value.findIndex((row) => row.filename === filename)
    if (at >= 0) attached.value = attached.value.filter((_, i) => i !== at)
  }

  /** 丢弃一条：本地把 op 改成 'reject' 并移出待审列表，不发请求。 */
  function discard(tempId: string): void {
    pending.value = pending.value.filter((op) => op.temp_id !== tempId)
  }

  function discardAll(): void {
    pending.value = []
  }

  async function apply(pid: string, ops: DirectorOp[]): Promise<DirectorApply | null> {
    if (!ops.length) return null
    try {
      const out = await guarded(() => directorApi.apply(pid, ops))
      lastApply.value = out
      const failed = new Set(out.failed.map((f) => f.temp_id ?? ''))
      const asked = new Set(ops.map((op) => op.temp_id))
      // 成功的走掉、失败的留下继续显示错误；没提交的那几条不动。
      pending.value = pending.value.filter((op) => !asked.has(op.temp_id) || failed.has(op.temp_id))
      history.value = await directorApi.history(pid).catch(() => history.value)
      return out
    } catch {
      return null
    }
  }

  /** 采用一条。 */
  async function accept(pid: string, tempId: string): Promise<DirectorApply | null> {
    const op = pending.value.find((o) => o.temp_id === tempId)
    return op ? apply(pid, [op]) : null
  }

  /** 全部采用。已经被丢弃的不在 `pending` 里，所以这里天然只落用户认可的。 */
  async function acceptAll(pid: string): Promise<DirectorApply | null> {
    return apply(pid, [...pending.value])
  }

  /**
   * 一键全流程：核心剧本 → 人物 / 地点 / 道具 → 拆幕 → 按幕拆分镜，**四步都真落库**。
   *
   * 与 `send()` 的四处不同：
   *   1. **它不产提案**：回来的是落库回执（`lastAutopilot`），右栏不会多出待审的卡；
   *   2. **`autopiloting` 与 `busy` 分开**：那一趟要好几分钟，界面得说清在跑什么，
   *      而不是整栏灰掉却不说为什么；
   *   3. **半路断了也是成功的响应**（201 + `halted`）：已经落的一条都不回滚，所以
   *      `stages[].error` / `warnings` / `images.skipped` 必须原样显示，不能当成一次失败；
   *   4. **`auto_image` / `max_scenes` 不传**——跟随设置页那一组，前端不记第二份默认值。
   *
   * 无论成败都重拉历史并**照服务器那份重算 `pending`**：这一趟落了 `applied` 记录，
   * 手上那几张陈旧的待审卡于是正确地归零——界面绝不拿着一份对不上库的 Diff。
   * 干净的失败（免确认没开 / 与库里的原文冲突 / 一行都没落就断了）走 `lastError`，
   * 四要素连 suggestions 一起显示。
   */
  async function autopilot(
    pid: string,
    body: { text?: string; replace_script?: boolean } = {},
  ): Promise<DirectorAutopilot | null> {
    if (autopiloting.value || streaming.value) return null
    autopiloting.value = true
    lastError.value = null
    lastApply.value = null
    lastAutopilot.value = null
    degraded.value = false
    live.value = ''
    trace.value = []
    try {
      // 附件随这一趟的原文一起走：后端会把它们的文字拼进这一章的剧本原文。
      const out = await directorApi.autopilot(pid, { ...body, attachments: [...attached.value] })
      lastAutopilot.value = out
      // 那段原文已经跟着这一趟走了（也存进了工程）——附件也归它了，清空待发送列表。
      attached.value = []
      return out
    } catch (err) {
      lastError.value = err instanceof ApiError ? err : null
      return null
    } finally {
      autopiloting.value = false
      history.value = await directorApi.history(pid).catch(() => history.value)
      restorePending()
    }
  }

  /**
   * 清空协作记录。已经落库的改动不受影响——那是库里的数据，不是聊天记录。
   *
   * 有一轮在跑时后端会先停下它再清（不然它收尾时又往里写两条），所以这里先放手。
   */
  async function clear(pid: string): Promise<void> {
    detach()
    await guarded(async () => {
      await directorApi.clear(pid)
      history.value = await directorApi.history(pid)
      pending.value = []
      lastApply.value = null
      lastAutopilot.value = null
      attached.value = []
    })
  }

  return {
    history,
    turns,
    messages,
    livePendingTurnId,
    llm,
    configured,
    note,
    pending,
    hasPending,
    lastApply,
    auto,
    autoApply,
    lastAutopilot,
    autopiloting,
    degraded,
    live,
    trace,
    steps,
    streaming,
    run,
    starting,
    stopping,
    retrying,
    reconnecting,
    unfinished,
    attachInfo,
    attached,
    attaching,
    busy,
    lastError,
    load,
    send,
    stop,
    attach,
    forgetAttachment,
    discard,
    discardAll,
    apply,
    accept,
    acceptAll,
    autopilot,
    clear,
    clearError,
  }
})
