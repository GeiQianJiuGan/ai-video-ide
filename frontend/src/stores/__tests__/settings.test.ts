import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  get: vi.fn(),
  patch: vi.fn(),
  presets: vi.fn(),
  removePreset: vi.fn(),
}))

vi.mock('@/shared/api/endpoint', () => ({
  endpoint: { baseUrl: '/api/v1', wsUrl: 'ws://localhost/api/v1/ws', token: '' },
}))
vi.mock('@/shared/api/settings', async (original) => ({
  ...(await original<typeof SettingsApiModule>()),
  settingsApi: api,
}))

import type * as SettingsApiModule from '@/shared/api/settings'
import type { PresetPurpose, SettingField, SettingsSnapshot } from '@/shared/api/settings'
import { useSettingsStore } from '../settings'

function field(key: string, value: string, managed = ''): SettingField {
  return {
    key,
    group: key.split('.')[0],
    kind: 'str',
    value,
    managed,
    source: 'file',
  } as SettingField
}

function snapshot(fields: SettingField[]): SettingsSnapshot {
  return { path: '', groups: [{ id: 'video', title: '视频' }], fields } as SettingsSnapshot
}

const listing = { dir: '', items: [], how_to: [], purposes: { rows: [], notes: [] } }

/** 表上的一行。测试只关心它写哪个键、要一并清掉哪几个老格子。 */
function purpose(key: string, clears: string[] = []): PresetPurpose {
  return {
    id: key,
    label: key,
    key,
    clears,
    value: '',
    inherits: false,
    fallback: '',
    effective: '',
    options: [],
    ready: false,
    issue: '',
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  api.presets.mockResolvedValue(listing)
})

describe('默认预设那张表', () => {
  it('在一行里选一份：一次 PATCH 写上这一行的键，并清掉它声明的老格子', async () => {
    const store = useSettingsStore()
    api.patch.mockResolvedValue(snapshot([]))
    await store.setPurpose(purpose('video.preset', ['video.r2v_preset']), 'wan-r2v')
    expect(api.patch).toHaveBeenCalledWith({ 'video.preset': 'wan-r2v', 'video.r2v_preset': null })

    // 选回第一项（留空）= 清掉这一行
    await store.setPurpose(purpose('video.flf_preset'), '')
    expect(api.patch).toHaveBeenLastCalledWith({ 'video.flf_preset': null })
  })

  it('归那张表管的键不画成输入框；删一份图时把指着它的那几项一并清掉', async () => {
    const store = useSettingsStore()
    const fields = [
      field('video.provider', 'comfy_preset'),
      field('video.preset', '要删的', 'presets'),
      field('video.flf_preset', '别的', 'presets'),
      field('refine.preset', '要删的', 'presets'),
    ]
    api.get.mockResolvedValue(snapshot(fields))
    api.patch.mockResolvedValue(snapshot(fields))
    await store.load()
    expect(store.fieldsOf('video').map((f) => f.key)).toEqual(['video.provider'])

    await store.removePreset('要删的')
    expect(api.removePreset).toHaveBeenCalledWith('要删的')
    expect(api.patch).toHaveBeenCalledWith({ 'video.preset': null, 'refine.preset': null })
  })
})
