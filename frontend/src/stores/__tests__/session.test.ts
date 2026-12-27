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

import { useSessionStore } from '../session'

beforeEach(() => {
  setActivePinia(createPinia())
  get.mockReset()
})

describe('会话能力画像', () => {
  it('云端管理员关闭 Tela 时，can.settings 为真但 can.tela 为假', async () => {
    get.mockResolvedValue({
      profile: {
        mode: 'server',
        name: '管理员',
        admin: true,
        project_ids: null,
        can: {
          host_paths: true,
          settings: true,
          tela: false,
          create_project: true,
          write: true,
          generate: true,
          delete: true,
          library: true,
        },
      },
    })
    const session = useSessionStore()
    await session.load()
    expect(session.loaded).toBe(true)
    expect(session.can.settings).toBe(true)
    expect(session.can.tela).toBe(false)
  })

  it('兼容未返回 can.tela 的旧后端：回退跟随 can.settings', async () => {
    get.mockResolvedValue({
      profile: {
        mode: 'server',
        name: '管理员',
        admin: true,
        project_ids: null,
        can: {
          host_paths: true,
          settings: true,
          create_project: true,
          write: true,
          generate: true,
          delete: true,
          library: true,
        },
      },
    })
    const session = useSessionStore()
    await session.load()
    expect(session.can.tela).toBe(true)
  })
})
