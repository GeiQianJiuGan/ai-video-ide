import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  history: vi.fn(),
  chat: vi.fn(),
  startRun: vi.fn(),
  followRun: vi.fn(),
  stopRun: vi.fn(),
  apply: vi.fn(),
  autopilot: vi.fn(),
  attach: vi.fn(),
  clear: vi.fn(),
}))

vi.mock('@/shared/api/endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: '' },
}))
vi.mock('@/shared/api/director', async (original) => ({
  ...(await original<typeof DirectorApiModule>()),
  directorApi: api,
}))

import { ApiError, type ErrorCode } from '@/shared/api/client'
import type * as DirectorApiModule from '@/shared/api/director'
import type {
  DirectorDone,
  DirectorHistory,
  DirectorOp,
  DirectorRun,
  DirectorRunEvent,
  DirectorTurn,
} from '@/shared/api/director'
import { CONTINUE_PROMPT, useDirectorStore } from '../director'
import { useShellStore } from '../shell'

const PID = 'prj_test'

function runOf(over: Partial<DirectorRun> = {}): DirectorRun {
  return {
    id: 'drn_1',
    status: 'running',
    message: '加一幕',
    scope: 'flow',
    started_at: '2026-01-01T00:00:00+00:00',
    finished_at: null,
    rounds: 0,
    limit: 150,
    ops: 0,
    seq: 0,
    ...over,
  }
}

function turn(id: string, role: string, content: Record<string, unknown> = {}): DirectorTurn {
  return { id, role, content, created_at: '2026-01-01T00:00:00+00:00' }
}

function op(temp: string): DirectorOp {
  return {
    op: 'add_scene',
    target: 'scene',
    temp_id: temp,
    before: null,
    after: { title: temp },
    why: '缺一幕',
    warnings: [],
  }
}

function historyOf(turns: DirectorTurn[] = [], run: DirectorRun | null = null): DirectorHistory {
  return {
    turns,
    run,
    llm: {
      configured: true,
      provider: 'openai_compatible',
      label: 'OpenAI 兼容',
      model: 'fake',
      supports_tools: true,
      supports_stream: true,
      hint: '',
    },
    attach: { kinds: [], accept: '', max_mb: 20, max_chars: 20000, note: '' },
    auto: {
      apply: false,
      image: true,
      max_scenes: 6,
      image_configured: false,
      stages: [],
      hint: '',
    },
    note: '',
  }
}

function doneOf(ops: DirectorOp[], over: Partial<DirectorDone> = {}): DirectorDone {
  return {
    turns: [],
    ops,
    degraded: false,
    rounds: 2,
    ended: 'done',
    auto_applied: false,
    ...over,
  }
}

function fail(code: ErrorCode, title: string, related: Record<string, unknown> = {}): ApiError {
  return new ApiError(
    { code, title, detail: title, suggestions: ['重试'], related_ids: related },
    200,
  )
}

/** 一段事件流的脚本：事件照给；遇到 Error 就抛（网络断了 / 流里的 error）。 */
function script(...steps: (DirectorRunEvent | Error)[]) {
  return async function* (): AsyncGenerator<DirectorRunEvent> {
    for (const step of steps) {
      if (step instanceof Error) throw step
      yield step
    }
  }
}

/** 等后台那次订阅收尾。 */
async function settled(store: ReturnType<typeof useDirectorStore>): Promise<void> {
  await vi.waitFor(() => expect(store.streaming).toBe(false))
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.useRealTimers()
})

describe('AI 导演 · 后台运行', () => {
  it('说一句话 = 起一轮再订阅它：起来了就返回，事件一条条落到状态上', async () => {
    const store = useDirectorStore()
    api.history.mockResolvedValueOnce(historyOf())
    await store.load(PID)

    const started = { run: runOf(), turn: turn('dtn_u', 'user', { text: '加一幕' }) }
    api.startRun.mockResolvedValue(started)
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 1, event: 'round', data: { n: 1, limit: 150 } }
      yield { seq: 2, event: 'delta', data: { text: '先加一幕。' } }
      yield { seq: 3, event: 'tool', data: { name: 'add_scene', phase: 'start' } }
      yield { seq: 4, event: 'op', data: op('op1') }
      yield { seq: 5, event: 'tool', data: { name: 'add_scene', phase: 'done', ok: true } }
      await gate
      yield { seq: 6, event: 'done', data: doneOf([op('op1')]) }
    })
    api.history.mockResolvedValue(
      historyOf([
        started.turn,
        turn('dtn_a', 'assistant', { text: '先加一幕。' }),
        turn('dtn_p', 'proposal', { ops: [op('op1')] }),
      ]),
    )

    expect(await store.send(PID, '加一幕')).toBe(true)
    // 立刻返回：自己那句话已经接在历史后面，那一轮在后台跑
    expect(store.turns.map((t) => t.role)).toEqual(['user'])
    await vi.waitFor(() => expect(store.pending).toHaveLength(1))
    expect(store.streaming).toBe(true)
    expect(store.live).toBe('先加一幕。')
    expect(store.run).toMatchObject({ id: 'drn_1', rounds: 1, limit: 150, ops: 1 })
    expect(store.steps).toEqual({ total: 1, failed: 0 })
    expect(api.followRun).toHaveBeenCalledWith(PID, 'drn_1', 0, expect.any(AbortSignal))

    release()
    await settled(store)
    expect(store.live).toBe('') // 交给刚落下的那条 assistant 气泡
    expect(store.run).toBeNull()
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op1'])
    expect(store.turns.map((t) => t.role)).toEqual(['user', 'assistant', 'proposal'])
    expect(store.lastError).toBeNull()
  })

  it('没起来时附件与待审提案原样留着，原因进 lastError', async () => {
    const store = useDirectorStore()
    store.pending = [op('old')]
    store.attached = [
      {
        filename: '剧本.docx',
        kind: 'docx',
        kind_label: 'Word',
        text: '…',
        chars: 1,
        truncated: false,
        notes: [],
      },
    ]
    api.startRun.mockRejectedValue(fail('CONFLICT', 'AI 导演还在处理上一句话'))

    expect(await store.send(PID, '再加一幕')).toBe(false)
    expect(store.lastError?.code).toBe('CONFLICT')
    expect(store.pending.map((o) => o.temp_id)).toEqual(['old'])
    expect(store.attached).toHaveLength(1)
    expect(store.streaming).toBe(false)
    expect(api.followRun).not.toHaveBeenCalled()
  })

  it('问模型那一下在重试：只是一句状态说明，失败那次写出来的字要拿掉', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 1, event: 'delta', data: { text: '先加一幕。' } }
      yield { seq: 2, event: 'delta', data: { text: '半句😀' } }
      yield {
        seq: 3,
        event: 'retry',
        data: { attempt: 1, of: 3, reason: '模型服务繁忙或被限流', wait: 2, discard: 3 },
      }
      await gate
      yield { seq: 4, event: 'delta', data: { text: '提了一条。' } }
      yield { seq: 5, event: 'done', data: doneOf([]) }
    })
    api.history.mockResolvedValue(historyOf())

    await store.send(PID, '加一幕')
    await vi.waitFor(() => expect(store.retrying).not.toBeNull())
    // 后端按字符数的 3 个字（「半句」+ 一个表情），表情不能被切成两半
    expect(store.live).toBe('先加一幕。')
    expect(store.retrying).toMatchObject({ attempt: 1, of: 3 })
    expect(store.lastError).toBeNull()

    release()
    await settled(store)
    expect(store.retrying).toBeNull()
    expect(store.lastError).toBeNull()
  })

  it('流断了不是那一轮的失败：带着最后收到的序号接回去，不报错', async () => {
    vi.useFakeTimers()
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    api.followRun
      .mockImplementationOnce(
        script(
          { seq: 1, event: 'round', data: { n: 1, limit: 150 } },
          { seq: 2, event: 'op', data: op('op1') },
          fail('NETWORK_ERROR', '无法连接后端服务'),
        ),
      )
      .mockImplementationOnce(
        script(
          { seq: 3, event: 'op', data: op('op2') },
          { seq: 4, event: 'done', data: doneOf([op('op1'), op('op2')]) },
        ),
      )
    // 断线后先问一句「它还在跑吗」：在。收尾时再拉一遍历史。
    api.history.mockResolvedValueOnce(historyOf([], runOf())).mockResolvedValue(historyOf())

    await store.send(PID, '加两幕')
    await vi.waitFor(() => expect(store.reconnecting).toBe(true))
    expect(store.streaming).toBe(true)
    expect(store.lastError).toBeNull()

    await vi.advanceTimersByTimeAsync(1000)
    await settled(store)
    expect(api.followRun).toHaveBeenCalledTimes(2)
    expect(api.followRun.mock.calls[1]?.[2]).toBe(2) // after = 最后收到的序号
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op1', 'op2'])
    expect(store.reconnecting).toBe(false)
    expect(store.lastError).toBeNull()
  })
})

describe('AI 导演 · 收尾与接回', () => {
  it('流里来了 error：记在那条 AI 消息上，不在底下再报第二遍；提案照历史恢复', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    api.followRun.mockImplementationOnce(
      script(
        { seq: 1, event: 'op', data: op('op1') },
        fail('LLM_UNAVAILABLE', 'LLM 服务拒绝了这次请求（HTTP 401）'),
      ),
    )
    api.history.mockResolvedValue(
      historyOf([
        turn('dtn_u', 'user'),
        turn('dtn_a', 'assistant', { text: '先加一幕。', ended: 'error' }),
        turn('dtn_p', 'proposal', { ops: [op('op1')] }),
      ]),
    )

    await store.send(PID, '加一幕')
    await settled(store)
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op1'])
    expect(api.followRun).toHaveBeenCalledTimes(1) // 这是那一轮真的出错了，不是断线，不重连
    // 后端把四要素记在了那条记录上，对话里已经画出来——同一件事不报两块红色
    expect(store.unfinished).toEqual({ id: 'dtn_a', ended: 'error' })
    expect(store.lastError).toBeNull()
  })

  it('出错了但记录没拉到：用错误面板兜底，绝不让它悄悄消失', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    api.followRun.mockImplementationOnce(
      script(fail('LLM_UNAVAILABLE', 'LLM 服务拒绝了这次请求（HTTP 401）')),
    )
    api.history.mockRejectedValue(fail('NETWORK_ERROR', '无法连接后端服务'))

    await store.send(PID, '加一幕')
    await settled(store)
    expect(store.lastError?.title).toContain('401')
  })

  it('那一轮已经不在了（后端重启过）：照历史对齐，不当成一条错误', async () => {
    const store = useDirectorStore()
    api.history.mockResolvedValueOnce(historyOf([turn('dtn_u', 'user')], runOf()))
    api.followRun.mockImplementationOnce(
      script(fail('NOT_FOUND', '这一轮协作已经不在了', { run_id: 'drn_1' })),
    )
    api.history.mockResolvedValue(historyOf([turn('dtn_u', 'user')]))

    await store.load(PID)
    await settled(store)
    expect(store.lastError).toBeNull()
    expect(store.run).toBeNull()
  })

  it('刷新页面：历史说有一轮在跑，就从头回放再跟着直播', async () => {
    const store = useDirectorStore()
    const live = runOf({ rounds: 12, ops: 2, seq: 40 })
    api.history.mockResolvedValueOnce(historyOf([turn('dtn_u', 'user')], live))
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 28, event: 'round', data: { n: 12, limit: 150 } }
      yield { seq: 30, event: 'delta', data: { text: '已经拆到第三幕。' } }
      yield { seq: 31, event: 'op', data: op('op1') }
      yield { seq: 32, event: 'op', data: op('op2') }
      await gate
      yield { seq: 41, event: 'done', data: doneOf([op('op1'), op('op2')]) }
    })
    api.history.mockResolvedValue(
      historyOf([
        turn('dtn_u', 'user'),
        turn('dtn_a', 'assistant', { text: '已经拆到第三幕。' }),
        turn('dtn_p', 'proposal', { ops: [op('op1')] }),
      ]),
    )

    await store.load(PID)
    expect(api.followRun).toHaveBeenCalledWith(PID, 'drn_1', 0, expect.any(AbortSignal))
    await vi.waitFor(() => expect(store.pending).toHaveLength(2))
    // 快照说已经攒了 2 条，回放又送来这 2 条：进度上是 2，不是 4
    expect(store.run).toMatchObject({ rounds: 12, ops: 2 })
    expect(store.live).toBe('已经拆到第三幕。')
    release()
    await settled(store)
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op1', 'op2'])
    expect(store.turns).toHaveLength(3)
  })

  it('点「停」是请后端停下那一轮：收尾仍是 done，停之前攒的提案留着', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 1, event: 'op', data: op('op1') }
      await gate
      yield {
        seq: 2,
        event: 'done',
        data: doneOf([op('op1')], { ended: 'stopped', stopped: true }),
      }
    })
    api.stopRun.mockImplementation(async () => {
      release()
      return { run: runOf({ status: 'stopped' }) }
    })
    api.history.mockResolvedValue(
      historyOf([
        turn('dtn_u', 'user'),
        turn('dtn_a', 'assistant', { text: '先加一幕。', ended: 'stopped' }),
        turn('dtn_p', 'proposal', { ops: [op('op1')] }),
      ]),
    )

    await store.send(PID, '加一幕')
    await vi.waitFor(() => expect(store.pending).toHaveLength(1))
    await store.stop(PID)
    expect(api.stopRun).toHaveBeenCalledWith(PID, 'drn_1')
    await settled(store)
    expect(store.stopping).toBe(false)
    expect(store.lastError).toBeNull()
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op1'])
    expect(store.unfinished).toEqual({ id: 'dtn_a', ended: 'stopped' })
  })

  it('免确认模式：done 里带着落库回执，落成了的立刻移出待审，失败的留下', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    const failed = {
      op: 'add_scene',
      temp_id: 'op2',
      error: {
        code: 'VALIDATION_ERROR',
        title: '标题是空的',
        detail: 'x',
        suggestions: ['填一个'],
      },
    }
    api.followRun.mockImplementationOnce(
      script({
        seq: 1,
        event: 'done',
        data: doneOf([op('op1'), op('op2')], {
          auto_applied: true,
          applied: [{ op: 'add_scene', temp_id: 'op1' }],
          failed: [failed],
          count: 1,
        }),
      }),
    )
    api.history.mockResolvedValue(historyOf())

    const shell = useShellStore()
    const before = shell.appliedTick
    await store.send(PID, '加两幕')
    await settled(store)
    expect(store.pending.map((o) => o.temp_id)).toEqual(['op2'])
    expect(store.lastApply).toMatchObject({ count: 1, failed: [failed] })
    // 库变了就招呼开着的那一页重拉——那一轮收尾时协作栏可能是收起来的，得由 store 来喊
    expect(shell.appliedTick).toBe(before + 1)
  })

  it('换了工程就放手：上一个工程那一轮的事件不再往这一栏里写', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 1, event: 'op', data: op('from_a') }
      await gate
      yield { seq: 2, event: 'op', data: op('late_from_a') }
      yield { seq: 3, event: 'done', data: doneOf([op('from_a'), op('late_from_a')]) }
    })
    api.history.mockResolvedValue(historyOf())

    await store.send(PID, '加一幕')
    await vi.waitFor(() => expect(store.pending).toHaveLength(1))
    await store.load('prj_other')
    expect(store.streaming).toBe(false)
    expect(store.run).toBeNull()
    expect(store.pending).toEqual([])

    release()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(store.pending).toEqual([])
    expect(store.streaming).toBe(false)
  })

  it('放手的那次订阅被掐断之后一个字都不再写：不会把「正在接回去」亮到别的工程上', async () => {
    vi.useFakeTimers()
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    // 一条会认 abort 的流：被掐断时照常结束（真的 fetch 流就是这样），不抛
    api.followRun.mockImplementationOnce(async function* (
      _pid: string,
      _rid: string,
      _after: number,
      signal: AbortSignal,
    ): AsyncGenerator<DirectorRunEvent> {
      yield { seq: 1, event: 'op', data: op('from_a') }
      await new Promise<void>((resolve) => signal.addEventListener('abort', () => resolve()))
    })
    api.history.mockResolvedValue(historyOf())

    await store.send(PID, '加一幕')
    await vi.waitFor(() => expect(store.pending).toHaveLength(1))
    await store.load('prj_other')
    await vi.advanceTimersByTimeAsync(10_000)
    expect(store.reconnecting).toBe(false)
    expect(store.streaming).toBe(false)
    expect(api.followRun).toHaveBeenCalledTimes(1) // 放手之后不会再替上一个工程去重连
  })

  it('后端一直连不上：试够了次数才报错，而且报的是四要素', async () => {
    vi.useFakeTimers()
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    const offline = fail('NETWORK_ERROR', '无法连接后端服务')
    api.followRun.mockImplementation(script(offline))
    api.history.mockRejectedValue(offline)

    await store.send(PID, '加一幕')
    await vi.waitFor(() => expect(store.reconnecting).toBe(true))
    expect(store.lastError).toBeNull()
    await vi.advanceTimersByTimeAsync(60_000)
    await settled(store)
    expect(store.lastError?.code).toBe('NETWORK_ERROR')
    expect(api.followRun.mock.calls.length).toBe(6)
  })
})

describe('AI 导演 · 没做完不是失败', () => {
  it('「继续」的判据来自历史：最后一句是 AI 说的、且它没做完', async () => {
    const store = useDirectorStore()
    api.history.mockResolvedValueOnce(
      historyOf([
        turn('dtn_u', 'user'),
        turn('dtn_a', 'assistant', { text: '先停在这里', ended: 'limit' }),
        turn('dtn_p', 'proposal', { ops: [op('op1')] }),
      ]),
    )
    await store.load(PID)
    expect(store.unfinished).toEqual({ id: 'dtn_a', ended: 'limit' })
    expect(CONTINUE_PROMPT).toContain('继续')

    // 正常说完的不算；后面又说了一句话的也不算
    api.history.mockResolvedValueOnce(
      historyOf([turn('dtn_u', 'user'), turn('dtn_a', 'assistant', { text: '提完了' })]),
    )
    await store.load(PID)
    expect(store.unfinished).toBeNull()
    api.history.mockResolvedValueOnce(
      historyOf([
        turn('dtn_a', 'assistant', { text: '先停在这里', ended: 'stall' }),
        turn('dtn_u2', 'user', { text: '继续' }),
      ]),
    )
    await store.load(PID)
    expect(store.unfinished).toBeNull()
  })

  it('足迹只留最近几步，总数与没成的步数另记', async () => {
    const store = useDirectorStore()
    api.startRun.mockResolvedValue({ run: runOf(), turn: turn('dtn_u', 'user') })
    const steps: DirectorRunEvent[] = []
    for (let i = 0; i < 20; i += 1) {
      const bad = i % 10 === 0
      steps.push({ seq: i * 2 + 1, event: 'tool', data: { name: `tool_${i}`, phase: 'start' } })
      steps.push({
        seq: i * 2 + 2,
        event: 'tool',
        data: { name: `tool_${i}`, phase: 'done', ok: !bad, error: bad ? '幕不存在' : '' },
      })
    }
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    api.followRun.mockImplementationOnce(async function* (): AsyncGenerator<DirectorRunEvent> {
      yield* steps
      await gate
      yield { seq: 99, event: 'done', data: doneOf([]) }
    })
    api.history.mockResolvedValue(historyOf())

    await store.send(PID, '查一遍')
    await vi.waitFor(() => expect(store.steps.total).toBe(20))
    expect(store.steps.failed).toBe(2)
    expect(store.trace).toHaveLength(8)
    expect(store.trace.at(-1)).toMatchObject({ name: 'tool_19', running: false, ok: true })
    release()
    await settled(store)
  })
})
