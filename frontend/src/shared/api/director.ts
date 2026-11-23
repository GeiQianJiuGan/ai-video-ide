import type { ProductionMode } from '@/app/productionNavigation'
/**
 * AI 导演接口（幕流程图右栏的协作栏）。
 *
 * 字段与后端 app/api/director.py + services/director.py 一一对应。
 *
 * 四个形状上的要点：
 *   0. **一轮协作跑在后端的后台任务里，不绑在哪一条连接上**——`startRun()` 立刻返回，
 *      `followRun()` 只是订阅它的事件（断了带着序号回来续看），`stopRun()` 才是停下它。
 *      刷新页面、断网、关掉这一栏，那一轮都照跑；`history().run` 说的是「现在有没有一轮在跑」。
 *   1. **提案不是改动**——`chat()` 回来的 `ops` 只是提案，数据库一行没变；
 *      只有 `apply()` 才落库，而且只落 `op !== 'reject'` 的条目。
 *      **唯一的例外是免确认模式**（`history().auto.apply`）：那时 `chat()` 在同一个请求里
 *      接着走了 `apply()`，所以回来的 `auto_applied` 是 true、`applied` / `failed` 一起给——
 *      右栏那几条这一刻已经在库里了，界面必须改口，不能再摆一颗「采用」。
 *   2. **`before` / `after` 成对给**，前端才能画出真正的 Diff：`before` 是库里现在的样子
 *      （新增时是 null），`after` 是提案要改成什么（删除时是 null）。
 *   3. **`llm.configured === false` 不是错误**——协作栏据此显示去设置页的引导，
 *      而不是一个红叉。手动编排本来就能走完全程。
 */

import { ApiError, api, type ErrorPayload } from './client'

/** 用户现在开着哪一页。只影响后端拼系统提示词的那一句，不落库。 */
export type DirectorScope = 'script' | 'flow' | 'frames' | 'frame-video'

/**
 * 提案里的字段名在界面上叫什么。**放在这里而不是组件里**：剧本页与流程图页共用同一个
 * 协作栏组件，这份口径也得只有一处。对不上的直接显示原名，不猜。
 */
export const OP_FIELD_LABEL: Record<string, string> = {
  refs: '图片参考图',
  reference_labels: '图片参考图',
  card_title: '画面',
  story: '画面剧情',
  role: '画面用途',
  title: '标题',
  summary: '概要',
  time_of_day: '时间',
  location_variant_id: '地点变体',
  /**
   * 这两个都是「这一幕在哪儿」，但状态不同，所以后端刻意分成两个键（互斥）：
   * `location_label` = 已经定到库里那个变体了（`城南旧宅 · 雨夜`）；
   * `location_name` = 库里还没有这个地点，等同一批里的 `add_location` 建好再接。
   * 界面上都叫「地点」——差别由那条 warning 说清楚，不靠字段名暗示。
   */
  location_label: '地点',
  location_name: '地点',
  prompt: '画面描述',
  cast: '出场角色',
  props: '道具',
  shots: '镜头',
  mode: '衔接方式',
  duration: '时长',
  order: '顺序',
  titles: '顺序（标题）',
  shot_count: '镜头数',
  from_title: '从',
  to_title: '到',
  from_scene_id: '上一幕',
  to_scene_id: '下一幕',
  // 镜头级
  description: '描述', // 镜头是「镜头描述」，素材是「设定」，两族共用一张表，取通用那个词
  camera: '景别',
  movement: '运镜',
  camera_motion: '机位与运镜',
  visual_prompt: '画面内容',
  audio_dialogue: '声音与对白',
  negative_prompt: '负向提示词',
  skill: '照的 SKILL',
  scene_title: '所属幕',
  index_no: '第几镜',
  position: '插在第几个',
  // 素材级（角色 / 地点 / 道具 + 顺带出一张参考图）
  name: '名字',
  variant: '地点变体',
  image_prompt: '图片提示词',
  target_kind: '素材类型',
  target_label: '出图对象',
  target_id: '素材',
  source_version_id: '来源视频版本',
  at: '取帧位置',
  use: '衔接方式',
  first_card_id: '开场画面',
  last_card_id: '预期收尾',
  /** 这一句落在哪一列（形象上是 traits，其余是 description）。 */
  field: '写进哪一列',
  generate_image: '顺带出一张图',
  // 剧本 MD（工作流第一步）
  screenplay_md: '剧本正文',
  chars: '字数',
  preview: '现有开头',
}

/** 写工具名 = 提案的 op。用户丢弃一条时，前端把它改成 'reject'。 */
export const DIRECTOR_OPS = [
  'extract_frame_continuity',
  'update_frame_video',
  'generate_frame_video',
  'update_frame_card',
  'update_screenplay',
  'add_scene',
  'update_scene',
  'set_scene_prompt',
  'set_scene_cast',
  'set_scene_props',
  'set_link',
  'reorder_scenes',
  'delete_scene',
  'add_shot',
  'update_shot',
  'delete_shot',
  'reorder_shots',
  'set_shot_link',
  'add_character',
  'add_location',
  'add_prop',
  'generate_reference',
  'set_description',
] as const
export type DirectorOpName = (typeof DIRECTOR_OPS)[number]

/** 每种提案在界面上叫什么。文案在这里写一遍，别在组件里散着写。 */
export const OP_LABEL: Record<string, string> = {
  extract_frame_continuity: '提取实际视频衔接画面',
  update_frame_video: '修改制帧视频草稿',
  generate_frame_video: '生成制帧视频',
  update_frame_card: '修改制作图片画面',
  update_screenplay: '维护剧本',
  add_scene: '加一幕',
  update_scene: '改这一幕',
  set_scene_prompt: '改整幕画面描述',
  set_scene_cast: '改整幕出场角色',
  set_scene_props: '改整幕道具',
  set_link: '改衔接方式',
  reorder_scenes: '重排幕顺序',
  delete_scene: '删掉一幕',
  add_shot: '加一个镜头',
  update_shot: '改这个镜头',
  delete_shot: '删掉一个镜头',
  reorder_shots: '重排镜头顺序',
  set_shot_link: '改镜头之间的衔接',
  add_character: '加一个角色',
  add_location: '加一个地点',
  add_prop: '加一个道具',
  generate_reference: '生成参考图',
  set_description: '补一句描述',
}

export interface DirectorOp {
  /** 写工具名；丢弃时被改成 'reject'。 */
  op: string
  target: 'scene' | 'link' | 'shot' | 'shot_link' | 'material' | 'story' | string
  temp_id: string
  scene_id?: string
  shot_id?: string
  /** 库里现在的样子；新增时是 null。 */
  before: Record<string, unknown> | null
  /** 提案要改成什么；删除时是 null。 */
  after: Record<string, unknown> | null
  why: string
  /** 「能落，但有点不对」——比如角色名对不上。绝不静默丢掉。 */
  warnings: string[]
}

export interface DirectorTurn {
  id: string
  /** user / assistant / proposal / applied */
  role: string
  /** user turn 可能带 `attachments`（随消息发送的附件），气泡里渲染成附件卡。 */
  content: Record<string, unknown>
  created_at: string
}

export interface DirectorLlm {
  configured: boolean
  provider: string
  label: string
  model: string | null
  /** false = 这个端不支持工具调用，走一次性产出提案的退化路径（提案形状一样）。 */
  supports_tools: boolean
  /** false = 这个端整段返回，不会有 delta；协作栏据此不画那个光标。 */
  supports_stream: boolean
  hint: string
}

/** 附件能收什么。**口径只有后端一处**（`core/doctext.py::KINDS`），前端不写死后缀清单。 */
export interface DirectorAttachInfo {
  kinds: { suffix: string; label: string }[]
  /** 直接塞给 `<input accept=…>`。 */
  accept: string
  max_mb: number
  max_chars: number
  note: string
}

/**
 * 一份附件抽出来的文字。**随消息作为独立字段一起发送**（不再灌进输入框）：没落库、
 * 没落盘、没出网，正文由后端 `compose_message()` 拼进给模型的提示词。
 */
export interface DirectorAttachment {
  filename: string
  kind: string
  kind_label: string
  text: string
  chars: number
  /** true = 太长被截断了，`notes` 里写着少了多少。 */
  truncated: boolean
  /** 「按 gb18030 读的」「日期是原始值」这类话，必须显示出来。 */
  notes: string[]
}

/**
 * 免确认与一键全流程的当前口径。**唯一真源是设置页那一组**（后端 `director.auto_status()`），
 * 前端不记第二份默认值——所以 `autopilot()` 的 `auto_image` / `max_scenes` 一律不传。
 */
export interface DirectorAuto {
  /** true = 这一栏产出的提案在同一个请求里就落库了，右栏不再有待审的卡。 */
  apply: boolean
  /** 一键全流程新建素材时顺带排一张参考图。 */
  image: boolean
  max_scenes: number
  /** 出图服务配没配。false = 素材照旧建，图那一项写进回执里的 `image_skipped`。 */
  image_configured: boolean
  /** 四步各自叫什么（回执里的 `stages[].stage` 对得上）。 */
  stages: { stage: string; label: string }[]
  hint: string
}

/**
 * 一轮后台协作的进度。**事件不在这里**（走 `followRun()`），这只是「它走到哪了」。
 *
 * `seq` 是事件日志现在有几条：续看时把它当 `after` 带上，就只收之后的。
 */
export interface DirectorRun {
  id: string
  /** running 在跑 / done 讲完了 / stopped 被停下 / error 出错了。 */
  status: 'running' | 'done' | 'stopped' | 'error'
  /** 用户那句话的开头。 */
  message: string
  scope: string
  started_at: string
  finished_at: string | null
  /** 走到第几轮往返、上限是几轮（设置页「协作栏单轮最多往返几次」）。 */
  rounds: number
  limit: number
  /** 已经攒了几条提案。 */
  ops: number
  seq: number
}

/**
 * 一轮是怎么收的尾。**只有 `error` 是失败**：
 * `done` 模型自己说完了 / `limit` 转满轮数 / `stall` 连续空转 / `json` 参数连续损坏 /
 * `stopped` 被用户停下——后四种都只是「没做完」，提案照旧保留，界面给一颗「继续」。
 *
 * 它也写在那条 assistant 记录上（`content.ended`，正常说完时没有这个键；出错时再带
 * `content.error` 四要素）：后台那一轮可能在没人看的时候结束，历史得自己说得清。
 */
export type DirectorEnded = 'done' | 'limit' | 'stall' | 'json' | 'stopped' | 'error'

export interface DirectorHistory {
  turns: DirectorTurn[]
  llm: DirectorLlm
  attach: DirectorAttachInfo
  auto: DirectorAuto
  /** 有一轮协作正在后台跑时是它的进度，没有就是 null。协作栏据此接回去续看。 */
  run: DirectorRun | null
  note: string
}

/** `startRun()` 的回执：那一轮 + 刚落下的那条 user 记录（直接接在历史后面，不用再拉一遍）。 */
export interface DirectorStarted {
  run: DirectorRun
  turn: DirectorTurn
}

/**
 * 免确认模式落库的那一份回执。**`chat` / `chat/stream` 两条路都可能带它**——
 * 关着时只有 `auto_applied: false`，那不是失败，只是「没落库不是因为出错」。
 */
export interface DirectorAutoApplied {
  auto_applied: boolean
  applied?: Record<string, unknown>[]
  failed?: DirectorApplyFail[]
  count?: number
}

export interface DirectorChat extends DirectorAutoApplied {
  turns: DirectorTurn[]
  ops: DirectorOp[]
  /** true = 这个端不支持工具调用，走的是一次性产出提案的退化路径。 */
  degraded: boolean
  /** 怎么收的尾。转满轮数不再是一条错误，而是 `limit`。 */
  ended: DirectorEnded
}

export interface DirectorApplyFail {
  op: string
  temp_id?: string
  error: { code: string; title: string; detail: string; suggestions: string[] }
}

export interface DirectorApply {
  applied: Record<string, unknown>[]
  /** 一条失败不回滚其余几条，失败的连四要素错误一起回来。 */
  failed: DirectorApplyFail[]
  count: number
}

/** 一次工具调用的开始 / 结束。`done` 那条带 `ok`，失败时 `error` 是一句话标题。 */
export interface DirectorToolStep {
  name: string
  phase: 'start' | 'done'
  ok?: boolean
  error?: string
}

/** 一轮的收尾。`turns` 是刚落下的记录（assistant + 有提案时的 proposal）。 */
export interface DirectorDone extends DirectorAutoApplied {
  turns: DirectorTurn[]
  /** 这一轮的全部提案——以它为准（中途断线漏收的 `op` 事件也都在这里）。 */
  ops: DirectorOp[]
  degraded: boolean
  /** 这一轮和模型往返了几次。 */
  rounds: number
  /** 怎么收的尾。**转满轮数 / 空转 / 被停下都走这里，不是 error**——提案都还在。 */
  ended: DirectorEnded
  /** true = 是被停下的（`ended === 'stopped'`）。停不是失败。 */
  stopped?: boolean
}

/**
 * 问模型那一下瞬时失败了（限流 / 网关 5xx / 断线），后端正在等一会儿重试。
 * **这不是错误**：界面说一句「在等什么」就够了，重试用尽才会真的收到 error。
 */
export interface DirectorRetry {
  /** 第几次重试 / 这一种失败最多重试几次。 */
  attempt: number
  of: number
  /** 一句人话：在等什么。 */
  reason: string
  /** 等几秒。 */
  wait: number
  /** 失败那次已经写出去的字数——要从正在写的那段话末尾拿掉（重试会把这一轮重写一遍）。 */
  discard: number
}

/** 一键全流程里的一步。`error` 只出现在被打断的那一步上（前面几步照旧落好了）。 */
export interface DirectorAutopilotStage {
  /** digest / materials / scenes / shots */
  stage: string
  label: string
  /** AI 这一步说的话。第一步只说话、不提提案，所以那一步 `ops` 是 0。 */
  reply: string
  ops: number
  applied: Record<string, unknown>[]
  failed: DirectorApplyFail[]
  count: number
  /** `auto_image=false` 时这一步被摘掉了几句 image_prompt。 */
  images_dropped: number
  degraded?: boolean
  /** 「转满轮数，这一步可能没做完」这类话。 */
  warning?: string
  error?: { code: string; title: string; detail: string; suggestions: string[] }
}

/**
 * 一键全流程的回执。**四步都真落库了**，所以它不是提案：`stages` / `warnings` /
 * `images.skipped` 必须原样显示出来（跳过不是失败，但必须说出来）。
 *
 * `halted: true` = 某一步断了，但前面几步已经落库、一条都不回滚——回执里写着走到哪一步。
 */
export interface DirectorAutopilot {
  auto_apply: boolean
  /** 这一趟读的是哪一份原文：多少字、有没有存进工程、有没有替换掉原来那份。 */
  script: { chars: number; saved: boolean; replaced: boolean }
  stages: DirectorAutopilotStage[]
  applied: Record<string, unknown>[]
  failed: DirectorApplyFail[]
  count: number
  /** 这一趟给哪几幕拆了分镜。 */
  scenes: { id: string; title: string | null }[]
  warnings: string[]
  images: {
    configured: boolean
    auto: boolean
    queued: number
    /** 每条都是一句完整的中文原因，前端不改写。 */
    skipped: string[]
    dropped: number
  }
  halted: boolean
  note: string
}

/**
 * 一轮后台协作的事件。`seq` 是它在那一轮里的序号（续看时带回去）。
 * **`error` 不在这里**——它被 `followRun()` 抛成 `ApiError`，于是调用方对「开流前失败」
 * 和「那一轮出错了」只有一套错误处理。
 */
export type DirectorRunEvent = { seq: number } & (
  | { event: 'round'; data: { n: number; limit: number } }
  | { event: 'delta'; data: { text: string } }
  | { event: 'tool'; data: DirectorToolStep }
  | { event: 'op'; data: DirectorOp }
  | { event: 'retry'; data: DirectorRetry }
  | { event: 'done'; data: DirectorDone }
)

export const directorApi = {
  history: (pid: string) => api.get<DirectorHistory>(`/projects/${pid}/director`),
  /**
   * 说一句话，拿回一份提案。**一行库都不动。**
   *
   * `scope` 是「用户现在开着哪一页」（`script` 剧本页 / `flow` 幕流程图页）。它只影响这一次
   * 请求拼出来的系统提示词，不落库——两页共用同一个会话，换页不该让历史对话变味。
   *
   * 这是不流式那条（兼容路径，绑在这条请求上）。界面走的是下面的 `startRun()` +
   * `followRun()`——那一轮跑在后台，断了能续。
   */
  chat: (
    pid: string,
    message: string,
    scope: DirectorScope = 'flow',
    attachments: DirectorAttachment[] = [],
    production_mode?: ProductionMode,
  ) =>
    api.post<DirectorChat>(`/projects/${pid}/director/chat`, {
      message,
      scope,
      attachments,
      production_mode,
    }),
  /**
   * 说一句话，起一轮**后台**协作，立刻返回。**照旧一行库都不动。**
   *
   * 那一轮不绑在这条请求上：之后用 `followRun()` 订阅它的事件。能先报的错都在这里报
   * （消息是空的 / LLM 没配 / 工程没打开 / 已经有一轮在跑），拿到的是正常的 `ApiError`。
   */
  startRun: (
    pid: string,
    message: string,
    scope: DirectorScope = 'flow',
    attachments: DirectorAttachment[] = [],
    production_mode?: ProductionMode,
  ) =>
    api.post<DirectorStarted>(`/projects/${pid}/director/runs`, {
      message,
      scope,
      attachments,
      production_mode,
    }),
  /**
   * 订阅一轮的事件：先回放 `after` 之后已经发生的，再跟着直播到收尾。
   *
   * 四条规矩：
   *   1. **`done` 与 `error` 互斥且必有其一**——`error` 在这里表现为抛 `ApiError`，
   *      所以正常收尾一定是最后那条 `done`（转满轮数、被停下也是 `done`，看 `ended`）；
   *   2. **断开这条流不会停下那一轮**——要停走 `stopRun()`。`signal` 只是「不看了」；
   *   3. **断了就带着最后收到的 `seq` 再订阅一次**：一个字都不丢。流没等到收尾事件就
   *      结束了（网络断了）时迭代照常结束或抛 `NETWORK_ERROR`，由调用方决定要不要续；
   *   4. **那一轮已经不在了**（后端重启过）是 `NOT_FOUND` + `related_ids.run_id`——
   *      照历史对齐即可，已经落成记录的都还在。
   */
  followRun: (
    pid: string,
    rid: string,
    after = 0,
    signal?: AbortSignal,
  ): AsyncGenerator<DirectorRunEvent> => follow(pid, rid, after, signal),
  /**
   * 停下一轮。**停不是失败**：已经说过的话与攒出的提案先落成记录再收尾，订阅者会收到
   * 一条 `done`（`stopped: true`）。幂等——它刚好自己跑完了也不报错。
   */
  stopRun: (pid: string, rid: string) =>
    api.post<{ run: DirectorRun | null }>(`/projects/${pid}/director/runs/${rid}/stop`),
  apply: (pid: string, ops: DirectorOp[]) =>
    api.post<DirectorApply>(`/projects/${pid}/director/apply`, { ops }),
  /**
   * 一键全流程：核心剧本 → 人物 / 地点 / 道具 → 拆幕 → 按幕拆分镜，**四步都直接落库**。
   *
   * 四条与 `chat()` 不同的规矩：
   *   1. **要免确认模式开着**（`history().auto.apply`）：关着时后端拒，`VALIDATION_ERROR`
   *      + 「去设置页打开」；界面上那颗按钮也该照它先禁用；
   *   2. **`text` 留空就用工程里那份原文**。带来的原文与库里那份不一样时后端**不覆盖**，
   *      报错并给两条出路（不带文字直接跑 / 勾 `replace_script`）；
   *   3. **`auto_image` / `max_scenes` 不传**——跟随设置页那一组，前端不记第二份默认值；
   *   4. **半路断了照样回 201**（`halted: true`），已经落的一条都不回滚。
   */
  autopilot: (
    pid: string,
    body: { text?: string; replace_script?: boolean; attachments?: DirectorAttachment[] },
  ) => api.post<DirectorAutopilot>(`/projects/${pid}/director/autopilot`, body),
  /**
   * 一份 .docx / .xlsx / … → 一段纯文本，前端挂成一张附件卡，**发送时随消息一起走**。
   *
   * 三条与 `chat()` 不同的规矩：
   *   1. **什么都不落**：没记录、没文件、没资产，所以它回 200 而不是 201；
   *   2. **不要求配好 LLM**：用户得先看见抽出来什么，才决定发不发（硬约束 2）；
   *   3. **`accept` 只认后端给的那一份**（`history().attach.accept`），
   *      别在界面上再写第二张后缀清单。
   */
  attach: (pid: string, file: File) =>
    api.upload<DirectorAttachment>(`/projects/${pid}/director/attach`, file),
  clear: (pid: string) => api.del<void>(`/projects/${pid}/director`),
}

async function* follow(
  pid: string,
  rid: string,
  after: number,
  signal?: AbortSignal,
): AsyncGenerator<DirectorRunEvent> {
  const path = `/projects/${pid}/director/runs/${rid}/events?after=${after}`
  for await (const frame of api.stream(path, undefined, signal, 'GET')) {
    if (frame.event === 'error') {
      // 状态码是 200——错误是在流里来的。但对调用方来说它和开流前失败没有区别。
      throw new ApiError((frame.data as { error: ErrorPayload }).error, 200)
    }
    const seq = Number(frame.id)
    yield { ...frame, seq: Number.isFinite(seq) ? seq : 0 } as DirectorRunEvent
  }
}
