import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const mocks = vi.hoisted(() => ({
  open: vi.fn(),
  recent: vi.fn(),
  list: vi.fn(),
  get: vi.fn(),
}))

vi.mock('@/shared/api/endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: '' },
}))
vi.mock('@/shared/api/projects', () => ({
  projectsApi: mocks,
}))

import { ApiError } from '@/shared/api/client'
import { useProjectStore } from '../project'
import { useSessionStore } from '../session'

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  mocks.recent.mockResolvedValue([])
})

describe('工程状态', () => {
  it('打开升级后的工程会显示迁移提示，重启后找不到工程会清除旧状态', async () => {
    mocks.open.mockResolvedValue({
      id: 'prj_test',
      name: '测试片',
      schema_version: 23,
      migrated_from: 22,
    })
    const store = useProjectStore()
    await store.open('D:/film')
    expect(store.migration).toEqual({ projectName: '测试片', from: 22, to: 23 })

    mocks.get.mockRejectedValue(
      new ApiError(
        {
          code: 'NOT_FOUND',
          title: '项目未打开',
          detail: '后端已重启',
          suggestions: ['重新打开工程'],
          related_ids: { project_id: 'prj_other' },
        },
        404,
      ),
    )
    await store.ensure('prj_other')
    expect(store.current).toBeNull()
    expect(store.lastError?.code).toBe('NOT_FOUND')
  })

  it('线上的受限访问者看到的是「有权访问的项目」，按 id 进，不碰主机路径', async () => {
    const session = useSessionStore()
    session.profile = {
      ...session.profile,
      mode: 'server',
      admin: false,
      project_ids: ['prj_mine'],
      can: { ...session.profile.can, host_paths: false, settings: false, create_project: false },
    }
    mocks.list.mockResolvedValue({
      items: [{ id: 'prj_mine', name: '我的片子', exists: true, is_open: false }],
    })
    const store = useProjectStore()

    await store.refreshRecent()
    // 「最近打开」那条接口要管理员权限：这位访问者一次都不该去调它（调了就是一条 403）
    expect(mocks.recent).not.toHaveBeenCalled()
    expect(store.recent).toEqual([
      expect.objectContaining({ id: 'prj_mine', name: '我的片子', dir: '', exists: true }),
    ])
    expect(store.lastError).toBeNull()

    mocks.get.mockResolvedValue({ id: 'prj_mine', name: '我的片子', migrated_from: null })
    const project = await store.openById('prj_mine')
    expect(project.id).toBe('prj_mine')
    expect(store.current?.id).toBe('prj_mine')
    expect(mocks.open).not.toHaveBeenCalled()
  })

  it('本机直连照旧读「最近打开」', async () => {
    const store = useProjectStore()
    await store.refreshRecent()
    expect(mocks.recent).toHaveBeenCalledTimes(1)
    expect(mocks.list).not.toHaveBeenCalled()
  })
})
