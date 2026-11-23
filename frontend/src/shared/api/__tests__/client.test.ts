import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('../endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: 'test-token' },
}))

import { ApiError, api, isProjectNotOpen, type ErrorPayload } from '../client'

afterEach(() => vi.unstubAllGlobals())

describe('API 错误契约', () => {
  it('超限文件在发送上传请求前被拦截', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ upload_limit_mb: 1 })))
    vi.stubGlobal('fetch', fetcher)
    const file = new File([new Uint8Array(1024 * 1024 + 1)], 'large.mp4')
    await expect(api.upload('/projects/prj_test/assets/upload', file)).rejects.toMatchObject({
      code: 'VALIDATION_ERROR',
      status: 413,
      relatedIds: { upload_limit_mb: 1 },
    })
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(fetcher.mock.calls[0]?.[0]).toBe('/api/v1/integration/capabilities')
  })

  it('允许超过旧 500 MB 限制的文件并保持表单字段', async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ upload_limit_mb: 10240 })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: 'ast_test' }), { status: 201 }))
    vi.stubGlobal('fetch', fetcher)
    const file = new File(['video'], 'long.mp4')
    Object.defineProperty(file, 'size', { value: 600 * 1024 * 1024 })
    await expect(
      api.upload('/projects/prj_test/assets/upload', file, { kind: 'upload' }),
    ).resolves.toEqual({ id: 'ast_test' })
    const form = fetcher.mock.calls[1]?.[1]?.body as FormData
    expect(form.get('kind')).toBe('upload')
    expect((form.get('file') as File).name).toBe('long.mp4')
  })

  it('保留后端的四要素与工程标识', async () => {
    const payload: ErrorPayload = {
      code: 'NOT_FOUND',
      title: '项目未打开',
      detail: '后端已经重启',
      suggestions: ['回到起始页重新打开'],
      related_ids: { project_id: 'prj_test' },
    }
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ error: payload }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetcher)

    await expect(api.get('/projects/prj_test')).rejects.toMatchObject({
      title: payload.title,
      detail: payload.detail,
      suggestions: payload.suggestions,
    })
    expect(fetcher).toHaveBeenCalledWith(
      '/api/v1/projects/prj_test',
      expect.objectContaining({
        headers: expect.objectContaining({ 'X-AIVS-Token': 'test-token' }),
      }),
    )
    expect(isProjectNotOpen(new ApiError(payload, 404))).toBe(true)
  })

  it('代理返回 HTML 时给出可执行的连接错误', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('<html>Bad Gateway</html>', { status: 502 })),
    )
    await expect(api.get('/projects')).rejects.toMatchObject({
      code: 'NETWORK_ERROR',
      status: 502,
      suggestions: expect.arrayContaining([expect.stringContaining('后端')]),
    })
  })
})

/** 把几段文字当成一条分片到达的响应体。 */
function chunked(parts: string[], init: ResponseInit = {}): Response {
  const encoder = new TextEncoder()
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const part of parts) controller.enqueue(encoder.encode(part))
      controller.close()
    },
  })
  return new Response(body, { status: 200, ...init })
}

describe('SSE 事件流', () => {
  it('GET 订阅不带 body，帧上的 id 原样带回，心跳注释不算事件', async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(
        chunked([
          'id: 3\nevent: delta\ndata: {"text":"先看',
          '现状"}\n\n: ping\n\n',
          'id: 4\nevent: done\ndata: {"ops":[]}\n\n',
        ]),
      )
    vi.stubGlobal('fetch', fetcher)

    const seen = []
    for await (const frame of api.stream(
      '/projects/p/director/runs/r/events?after=2',
      undefined,
      undefined,
      'GET',
    ))
      seen.push(frame)

    expect(seen).toEqual([
      { event: 'delta', data: { text: '先看现状' }, id: '3' },
      { event: 'done', data: { ops: [] }, id: '4' },
    ])
    const init = fetcher.mock.calls[0]?.[1] as RequestInit
    expect(init.method).toBe('GET')
    expect(init.body).toBeUndefined()
    expect(init.headers).toMatchObject({
      Accept: 'text/event-stream',
      'X-AIVS-Token': 'test-token',
    })
    expect(init.headers).not.toHaveProperty('Content-Type')
  })

  it('POST 流照旧带 JSON body；没有 id 的帧 id 是空串', async () => {
    const fetcher = vi.fn().mockResolvedValue(chunked(['event: op\ndata: {"op":"add_scene"}\n\n']))
    vi.stubGlobal('fetch', fetcher)

    const seen = []
    for await (const frame of api.stream('/projects/p/director/chat/stream', { message: '加一幕' }))
      seen.push(frame)

    expect(seen).toEqual([{ event: 'op', data: { op: 'add_scene' }, id: '' }])
    const init = fetcher.mock.calls[0]?.[1] as RequestInit
    expect(init.method).toBe('POST')
    expect(init.body).toBe(JSON.stringify({ message: '加一幕' }))
  })

  it('开流之前的失败仍是四要素 ApiError', async () => {
    const payload: ErrorPayload = {
      code: 'NOT_FOUND',
      title: '这一轮协作已经不在了',
      detail: 'run_id = drn_x',
      suggestions: ['刷新协作栏'],
      related_ids: { run_id: 'drn_x' },
    }
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: payload }), { status: 404 })),
    )
    const stream = api.stream('/projects/p/director/runs/drn_x/events', undefined, undefined, 'GET')
    await expect(stream.next()).rejects.toMatchObject({
      code: 'NOT_FOUND',
      relatedIds: { run_id: 'drn_x' },
    })
  })
})
