/** 系统状态 store：后端健康、外部依赖、WS 连接。底部状态条的数据源。 */

import { defineStore } from 'pinia'
import { ref, shallowRef } from 'vue'
import { ApiError, api } from '@/shared/api/client'
import { EventClient, type BusEvent, type ConnState } from '@/shared/api/ws'
import { useSessionStore } from './session'

export interface Health {
  status: string
  app: string
  version: string
  schema_version: number
}

export interface DepStatus {
  name: 'ffmpeg' | 'comfyui' | 'tela' | 'llm'
  ok: boolean
  detail: string
  hint: string
}

export const useSystemStore = defineStore('system', () => {
  const health = ref<Health | null>(null)
  const deps = ref<DepStatus[]>([])
  const connState = ref<ConnState>('closed')
  const lastError = ref<ApiError | null>(null)
  const events = shallowRef<BusEvent[]>([])

  let client: EventClient | null = null

  /**
   * 「后端在不在」与「这台机器装了什么」是两件事，分开问、分开判。
   *
   * 以前两个请求包在同一个 try 里：依赖体检在权限表里是管理员的，线上部署里的受限访问者
   * 一问就是 403，连带把刚拿到的 `health` 也清掉——于是整个界面以为后端离线，项目页上
   * 「打开」是灰的，他一个项目都进不去。现在体检失败只清体检，而且看不了的人干脆不去问
   * （`session.can.settings`，同一份权限口径）。
   */
  async function refresh(): Promise<void> {
    try {
      health.value = await api.get<Health>('/health')
      lastError.value = null
    } catch (err) {
      health.value = null
      lastError.value = err instanceof ApiError ? err : null
      return
    }
    if (!useSessionStore().can.settings) {
      deps.value = []
      return
    }
    try {
      deps.value = await api.get<DepStatus[]>('/system/deps')
    } catch (err) {
      deps.value = []
      lastError.value = err instanceof ApiError ? err : null
    }
  }

  function connect(): void {
    if (client) return
    client = new EventClient(null, [])
    client.onState((s) => (connState.value = s))
    client.on((ev) => {
      // 环形缓冲：日志面板只保留最近 200 条
      events.value = [...events.value.slice(-199), ev]
    })
    // 事件可丢失，重连后必须做一次全量对齐
    client.onReconnect(() => void refresh())
    client.connect()
  }

  function disconnect(): void {
    client?.close()
    client = null
    connState.value = 'closed'
  }

  /** 清空日志框。只丢前端这份环形缓冲，后端什么都不会被删。 */
  function clearEvents(): void {
    events.value = []
  }

  return { health, deps, connState, lastError, events, refresh, connect, disconnect, clearEvents }
})
