<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { AlertCircle, ArrowRight, Film, KeyRound, RefreshCw, ShieldCheck } from '@lucide/vue'
import { api, ApiError } from '@/shared/api/client'
import { useSessionStore } from '@/stores/session'

const ready = ref(false)
const loading = ref(true)
const key = ref('')
const error = ref('')
const suggestions = ref<string[]>([])
const sessionRequired = ref(false)
const router = useRouter()
const session = useSessionStore()

function showError(cause: unknown) {
  error.value = cause instanceof ApiError ? `${cause.title}：${cause.detail}` : String(cause)
  suggestions.value = cause instanceof ApiError ? cause.suggestions : ['检查后端服务是否已经启动']
}

async function check() {
  loading.value = true
  error.value = ''
  try {
    const status = await api.get<{ authenticated: boolean; required: boolean }>('/auth/status')
    sessionRequired.value = status.required
    // 先弄清「这位访问者能做什么」再放页面进来：页面一挂载就会照它决定拉哪份项目列表、
    // 画不画主机路径那几个入口——晚一步，线上的受限 Key 就会先撞上一串 403。
    if (status.authenticated) await session.load()
    ready.value = status.authenticated
  } catch (cause) {
    showError(cause)
  } finally {
    loading.value = false
  }
}

async function login() {
  loading.value = true
  error.value = ''
  try {
    await api.post('/auth/session', { key: key.value.trim() })
    key.value = ''
    // 检查 Cookie 确实被浏览器保存，避免 HTTP 部署下出现登录成功却不能访问。
    const status = await api.get<{ authenticated: boolean }>('/auth/status')
    if (!status.authenticated)
      throw new Error('登录会话未保存。服务部署请使用 HTTPS，或由管理员配置本地 HTTP 会话。')
    await session.load()
    ready.value = true
  } catch (cause) {
    showError(cause)
  } finally {
    loading.value = false
  }
}

function expired() {
  if (!ready.value) return
  ready.value = false
  error.value = '访问凭证已过期或被撤销，请重新登录。'
}

async function logout() {
  if (router.currentRoute.value.name !== 'projects') {
    const stopped = await router.push({ name: 'projects' })
    if (stopped) return // 编辑器的离开守卫先保存草稿，失败则留在原处。
  }
  await api.del('/auth/session')
  ready.value = false
  error.value = ''
}

function onLogoutEvent() {
  if (!sessionRequired.value) return
  void logout().catch(showError)
}

onMounted(() => {
  void check()
  window.addEventListener('aivs:unauthorized', expired)
  window.addEventListener('aivs:logout', onLogoutEvent)
})
onUnmounted(() => {
  window.removeEventListener('aivs:unauthorized', expired)
  window.removeEventListener('aivs:logout', onLogoutEvent)
})
</script>

<template>
  <template v-if="ready">
    <slot />
    <div
      v-if="error"
      role="alert"
      class="border-st-failed/40 bg-base-1/95 text-st-failed studio-dialog fixed top-12 right-4 z-50 flex max-w-md items-start gap-2.5 rounded-md border px-3.5 py-2.5 text-xs backdrop-blur-xs"
    >
      <AlertCircle :size="15" class="mt-0.5 shrink-0" />
      <div class="min-w-0 flex-1">
        <p class="font-medium">{{ error }}</p>
        <p v-if="suggestions.length" class="text-fg-3 mt-0.5 text-2xs">
          {{ suggestions.join('；') }}
        </p>
      </div>
    </div>
  </template>

  <main
    v-else
    class="bg-base-0 relative flex min-h-screen items-center justify-center overflow-hidden p-6"
  >
    <!-- 柔和的顶部青绿氛围光晕，提升景深而非刺眼装饰 -->
    <div
      class="pointer-events-none absolute top-[-18%] left-1/2 h-[34rem] w-[46rem] -translate-x-1/2 rounded-full opacity-35 blur-3xl"
      style="background: radial-gradient(circle, rgba(45, 212, 191, 0.22), transparent 70%)"
    />

    <form
      class="border-line-2/70 bg-base-1/95 studio-surface relative w-full max-w-md rounded-lg border p-7 shadow-2xl backdrop-blur-xs"
      @submit.prevent="login"
    >
      <div class="mb-6 flex items-center gap-3">
        <div
          class="border-accent/35 bg-accent/12 text-accent flex size-10 shrink-0 items-center justify-center rounded-md border shadow-[inset_0_1px_0_rgba(94,234,212,0.2)]"
        >
          <Film :size="20" :stroke-width="1.75" />
        </div>
        <div>
          <p class="text-accent font-mono text-2xs font-medium tracking-[0.18em] uppercase">
            AI Video Studio
          </p>
          <h1 class="text-fg-1 text-lg font-semibold tracking-tight">连接你的创作工作台</h1>
        </div>
      </div>

      <p class="text-fg-3 mb-5 text-xs leading-relaxed">
        当前服务已开启访问鉴权。请输入部署管理员提供的访问 Key，连接后可管理分镜、素材与时间线工程。
      </p>

      <div class="space-y-4">
        <div>
          <label
            for="access-key"
            class="text-fg-2 mb-1.5 flex items-center gap-1.5 text-xs font-medium"
          >
            <KeyRound :size="12" class="text-fg-4" />访问 Key
          </label>
          <input
            id="access-key"
            v-model="key"
            type="password"
            autocomplete="off"
            placeholder="输入 aivs_ 开头的访问凭证"
            :disabled="loading"
            required
            class="border-line-2 bg-base-0/90 text-fg-1 placeholder:text-fg-4 h-10 w-full rounded-sm border px-3 font-mono text-xs"
          />
        </div>

        <div
          v-if="error"
          role="alert"
          class="border-st-failed/35 bg-st-failed/10 rounded-sm border px-3 py-2.5 text-xs"
        >
          <p class="text-st-failed font-medium">{{ error }}</p>
          <ul v-if="suggestions.length" class="text-fg-3 mt-1 space-y-0.5 text-2xs">
            <li v-for="item in suggestions" :key="item">· {{ item }}</li>
          </ul>
        </div>

        <button
          type="submit"
          :disabled="loading || !key.trim()"
          class="border-accent/50 bg-accent/20 text-accent-hi hover:border-accent/80 hover:bg-accent/28 flex h-10 w-full items-center justify-center gap-2 rounded-sm border text-xs font-semibold shadow-[inset_0_1px_0_rgba(94,234,212,0.2)] transition-all duration-150 active:translate-y-px disabled:pointer-events-none disabled:opacity-45"
        >
          <span>{{ loading ? '正在连接…' : '进入工作台' }}</span>
          <ArrowRight v-if="!loading" :size="14" />
        </button>

        <div class="border-line-1 flex items-center justify-between border-t pt-3.5">
          <span class="text-fg-4 flex items-center gap-1.5 text-2xs">
            <ShieldCheck :size="12" class="text-accent/70" />会话通过 HttpOnly Cookie 保护
          </span>
          <button
            type="button"
            :disabled="loading"
            class="text-fg-3 hover:text-fg-1 inline-flex items-center gap-1 text-2xs transition-colors disabled:opacity-45"
            @click="check"
          >
            <RefreshCw :size="11" :class="loading && 'animate-spin'" />重新检测连接
          </button>
        </div>
      </div>
    </form>
  </main>
</template>
