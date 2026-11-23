import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type * as Client from '@/shared/api/client'

const get = vi.hoisted(() => vi.fn())

vi.mock('@/shared/api/endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: '' },
}))
vi.mock('@/shared/api/client', async (original) => ({
  ...(await original<typeof Client>()),
  api: { get },
}))

import { ApiError } from '@/shared/api/client'
import { useSessionStore } from '../session'
import { useSystemStore } from '../system'

const HEALTH = { status: 'ok', app: 'AI Video Studio', version: '0.1.0', schema_version: 27 }
const DEPS = [{ name: 'ffmpeg', ok: true, detail: '内置', hint: '' }]

beforeEach(() => {
  setActivePinia(createPinia())
  get.mockReset()
})

describe('系统状态', () => {
  it('本机：后端健康与依赖体检都读', async () => {
    get.mockImplementation(async (path: string) => (path === '/health' ? HEALTH : DEPS))
    const sys = useSystemStore()
    await sys.refresh()
    expect(sys.health).toEqual(HEALTH)
    expect(sys.deps).toEqual(DEPS)
  })

  it('线上的受限访问者不去问依赖体检（那是管理员的），后端照样算在线', async () => {
    const session = useSessionStore()
    session.profile = {
      ...session.profile,
      mode: 'server',
      admin: false,
      can: { ...session.profile.can, settings: false },
    }
    get.mockImplementation(async (path: string) => {
      if (path === '/health') return HEALTH
      throw new Error(`不该请求 ${path}`)
    })
    const sys = useSystemStore()
    await sys.refresh()
    expect(sys.health).toEqual(HEALTH)
    expect(sys.deps).toEqual([])
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('依赖体检失败不等于后端离线；后端真连不上才清掉 health', async () => {
    const denied = new ApiError(
      {
        code: 'FORBIDDEN',
        title: '没有权限',
        detail: '',
        suggestions: ['换一把 Key'],
        related_ids: {},
      },
      403,
    )
    get.mockImplementation(async (path: string) => {
      if (path === '/health') return HEALTH
      throw denied
    })
    const sys = useSystemStore()
    await sys.refresh()
    expect(sys.health).toEqual(HEALTH)
    expect(sys.deps).toEqual([])
    expect(sys.lastError?.code).toBe('FORBIDDEN')

    get.mockRejectedValue(denied)
    await sys.refresh()
    expect(sys.health).toBeNull()
  })
})
