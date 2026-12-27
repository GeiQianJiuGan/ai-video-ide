/**
 * 「Tela 引擎」页的接口（`backend/app/api/tela.py`）。
 *
 * 地址 / 密钥 / 本地目录 / 视图目录 / 两种镜头的模型与选项存在应用级设置里（`tela.*`，
 * 走 `settingsApi.patch`），这里只有设置装不下的那几件事：测试连接、读本地 tela、
 * 模型来源清单、模型视图的账单与同步、拼启动命令。所有形状都照后端原样，不在前端加工。
 */
import { api, type ErrorPayload } from './client'

export interface TelaKind {
  id: string
  label: string
}

export interface TelaSource {
  kind: string
  root: string
}

export interface TelaState {
  sources: TelaSource[]
  kinds: TelaKind[]
  types: TelaKind[]
  default_port: number
  suggested_view: string
  /** 「模型视图是什么」那段说明，只有后端一份。 */
  view_explain: string[]
}

export interface TelaModelRow {
  id: string
  family: string
  /** 量化格式：INT8 / INT4 … */
  format: string
  bytes: number
  capabilities: string[]
  default_fps: number | null
}

/** `/health` 里形状稳定的那几项（后端 `client.summarize_health`）。 */
export interface TelaHealth {
  version: string
  gpu: string
  /** 假 = 已经连上，但还在加载权重。 */
  ready: boolean
  status: string
  vram_free_mb: number | null
  vram_total_mb: number | null
  jobs_queued: number
  jobs_in_progress: number
}

export interface TelaProbe {
  ok: boolean
  target: string
  summary: TelaHealth
  health: Record<string, unknown>
  models: TelaModelRow[]
  models_error: ErrorPayload | null
}

export interface TelaPreset {
  name: string
  path: string
  options: string[]
  checkpoint: string
  loras: string[]
}

export interface TelaLocal {
  home: string
  exe: string | null
  version: string
  presets: TelaPreset[]
  issues: ErrorPayload[]
}

export interface TelaDoctorCheckpoint {
  name: string
  family: string
  format: string
  bytes: number
  capabilities: string[]
}

export interface TelaDoctor {
  ok: boolean
  version: string
  command: string
  gpu: {
    name: string
    ok: boolean
    vram_free_mb: number | null
    vram_total_mb: number | null
    support: string
  }
  models_dir: string
  roots: { path: string; source: string; exists: boolean }[]
  checkpoints: TelaDoctorCheckpoint[]
  loras: string[]
  text_encoders: string[]
  vaes: string[]
  missing: string[]
}

export interface TelaLibraryModel {
  type: string
  name: string
  rel: string
  path: string
  size: number
  source: number
  origin: string
  title?: string
  base_model?: string
}

export interface TelaLibraryRoot {
  source: number
  type: string
  path: string
  origin: string
  exists: boolean
  count: number
}

export interface TelaLibrary {
  sources: TelaSource[]
  roots: TelaLibraryRoot[]
  models: TelaLibraryModel[]
  counts: Record<string, number>
  issues: (ErrorPayload & { source?: number })[]
  types: TelaKind[]
}

export type ViewStatus =
  'create' | 'ok' | 'replace' | 'foreign' | 'orphan' | 'blocked' | 'remove' | 'gone'

export interface ViewEntry {
  type: string
  type_label: string
  name: string
  rel: string
  source: string
  size: number
  status: ViewStatus
  method: 'hardlink' | 'symlink'
  conflict: boolean
  candidates: { path: string; rel: string; size: number }[]
}

export interface ViewPlan {
  view: string
  exists: boolean
  ready: boolean
  blocking: ErrorPayload[]
  entries: ViewEntry[]
  /** 进不了视图的文件（文件名含非英文字符，tela 读不了），逐个带原因。 */
  unsupported: { type: string; type_label: string; name: string; source: string; why: string }[]
  removals: { rel: string; source: string; status: ViewStatus }[]
  counts: Record<string, number>
  bytes: number
  dirs: string[]
}

export interface ViewApplied {
  view: string
  done: string[]
  removed: string[]
  skipped: { rel: string; why: string }[]
  failed: { rel: string; why: string }[]
  plan: ViewPlan
}

/** 一份配方：主模型 + 启动时带的 LoRA / 参数 + 每次请求带的采样选项。 */
export interface TelaRecipe {
  name: string
  label: string
  description: string
  roles: string[]
  /** 空串 = 用 tela 启动时加载的那个。 */
  model: string
  /** 启动 tela 时带（HTTP 上不能按请求换）。 */
  loras: string[]
  startup: string[]
  /** 每次请求都带的采样选项，key=value。 */
  options: string[]
  source: 'builtin' | 'tela' | 'user'
  source_label: string
  editable: boolean
  /** 点名的文件有哪些不在模型视图里；`null` = 还没建视图，没法判断。 */
  missing: { model: boolean; loras: string[] } | null
}

export interface TelaRecipeListing {
  recipes: TelaRecipe[]
  selected: { r2v: string; flf: string }
  roles: TelaKind[]
  /** 只能在启动 tela 时给的参数名：写进采样选项会被后端挡下来。 */
  startup_only: string[]
  /** 所有配方共用的主模型与 LoRA（在「模型与 LoRA」里选一次）。 */
  defaults: { model: string; loras: string[] }
  /** 下拉框的候选：模型视图里现成的文件名。 */
  choices: { models: string[]; loras: string[] }
}

export interface TelaRecipeInput {
  label: string
  description: string
  roles: string[]
  model: string
  loras: string[]
  startup: string[]
  options: string[]
}

export interface TelaCommand {
  /** 这条命令是照哪份配方拼的（空 = 没用配方）。 */
  recipe: string
  base_url: string
  powershell: string
  cmd: string
  args: string[]
  notes: string[]
}

export const telaApi = {
  state: () => api.get<TelaState>('/tela/state'),
  /** 地址 / 密钥可以是还没保存的那份；密钥留空 = 沿用已保存的那把（设置页不回明文）。 */
  probe: (over: { base_url?: string; api_key?: string } = {}) =>
    api.post<TelaProbe>('/tela/probe', over),
  local: (home?: string) => api.post<TelaLocal>('/tela/local', home === undefined ? {} : { home }),
  doctor: (over: { home?: string; models_view?: string } = {}) =>
    api.post<TelaDoctor>('/tela/doctor', over),
  saveSources: (sources: TelaSource[]) =>
    api.put<{ sources: TelaSource[]; suggested_view: string }>('/tela/sources', { sources }),
  scan: () => api.post<TelaLibrary>('/tela/library/scan'),
  plan: (view: string | undefined, choices: Record<string, string>) =>
    api.post<ViewPlan>('/tela/view/plan', { view, choices }),
  apply: (view: string | undefined, choices: Record<string, string>, pruneOrphans = false) =>
    api.post<ViewApplied>('/tela/view/apply', { view, choices, prune_orphans: pruneOrphans }),
  command: (body: {
    port: number
    recipe?: string
    checkpoint?: string
    loras?: string[]
    preset?: string
  }) => api.post<TelaCommand>('/tela/command', body),
  recipes: () => api.get<TelaRecipeListing>('/tela/recipes'),
  saveRecipe: (name: string, body: TelaRecipeInput) =>
    api.put<TelaRecipe>(`/tela/recipes/${encodeURIComponent(name)}`, body),
  removeRecipe: (name: string) => api.del<void>(`/tela/recipes/${encodeURIComponent(name)}`),
}
