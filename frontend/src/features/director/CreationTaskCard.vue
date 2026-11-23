<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { creationApi, type CreationGoal, type CreationTask } from '@/shared/api/creation'
import type { DirectorAttachment } from '@/shared/api/director'
import { loadProductionMode, productionModeForRoute } from '@/app/productionNavigation'
import { FRAME_ROLE_LABEL } from '@/shared/api/frames'
import { ApiError } from '@/shared/api/client'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'

const props = defineProps<{ pid: string }>()
const emit = defineEmits<{ applied: []; settled: [] }>()
const route = useRoute()
const task = ref<CreationTask | null>(null)
/** 开始 / 暂停 / 恢复 / 采用没成时的那条错误。四要素原样显示——suggestions 就是「怎么修」。 */
const failure = ref<ApiError | null>(null)
/** 不是四要素错误时的兜底文字（极少见：连 `ApiError` 都不是的异常）。 */
const error = ref('')
const pollError = ref('')
/**
 * 轮询连着失败了几次。**一两次不算事**：长任务一跑几十分钟，中间网络抖一下、后端忙一下都
 * 正常，每两秒闪一条红字只会让人以为任务坏了——它在后端照跑。连着几次都拉不到才说出来。
 */
let pollMisses = 0
const POLL_MISSES_BEFORE_ALERT = 3
let revision = 0
const busy = ref(false)
const working = computed(
  () => busy.value || ['running', 'applying'].includes(task.value?.status || ''),
)
const labels: Record<string, string> = {
  running: '创作中',
  applying: '正在保存',
  paused: '已暂停',
  failed: '待恢复',
  review: '待审阅',
  completed: '已完成',
  discarded: '草稿已丢弃',
}
let published = ''
let settled = ''
let polling = false
let stopped = false
function accept(row: CreationTask | null) {
  task.value = row
  if (
    row &&
    ['review', 'failed', 'completed'].includes(row.status) &&
    settled !== `${row.id}:${row.status}`
  ) {
    settled = `${row.id}:${row.status}`
    emit('settled')
  }
  if (row?.status === 'completed' && published !== row.id) {
    published = row.id
    emit('applied')
  }
}
function clearFailure() {
  failure.value = null
  error.value = ''
}
/** 后端的失败一律是四要素：整条留着给 `ErrorPanel` 显示，别只剩一个标题。 */
function fail(e: unknown) {
  if (e instanceof ApiError) failure.value = e
  else error.value = e instanceof Error ? e.message : String(e)
}
async function refresh() {
  if (polling || busy.value || !props.pid) return
  polling = true
  const pid = props.pid
  const rev = revision
  try {
    const out = await creationApi.latest(pid)
    if (!stopped && pid === props.pid && rev === revision) {
      accept(out)
      pollMisses = 0
      pollError.value = ''
    }
  } catch (e) {
    if (pid !== props.pid) return
    pollMisses += 1
    if (pollMisses >= POLL_MISSES_BEFORE_ALERT)
      pollError.value = `拉不到任务进度（${e instanceof Error ? e.message : String(e)}）。任务在后端照常进行，连上之后这里会自己跟上。`
  } finally {
    polling = false
  }
}
async function start(
  message: string,
  goal: CreationGoal,
  attachments: DirectorAttachment[],
): Promise<boolean> {
  if (working.value) return false
  revision++
  busy.value = true
  clearFailure()
  const pid = props.pid
  try {
    const explicit = route.query.production
    const mode =
      productionModeForRoute(String(route.name || '')) ||
      (explicit === 'frames' || explicit === 'direct' ? explicit : loadProductionMode(pid))
    const out = await creationApi.start(pid, message, goal, mode, attachments)
    if (pid === props.pid) accept(out)
    return true
  } catch (e) {
    fail(e)
    return false
  } finally {
    busy.value = false
  }
}
async function control(action: 'pause' | 'resume' | 'apply' | 'discard') {
  if (!task.value || busy.value) return
  revision++
  busy.value = true
  clearFailure()
  const pid = props.pid
  try {
    const out = await creationApi.control(pid, task.value.id, action)
    if (pid === props.pid) accept(out)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
watch(
  () => props.pid,
  () => {
    revision++
    task.value = null
    clearFailure()
    pollMisses = 0
    pollError.value = ''
    void refresh()
  },
  { immediate: true },
)
const timer = window.setInterval(() => {
  if (!document.hidden) void refresh()
}, 2000)
onBeforeUnmount(() => {
  stopped = true
  window.clearInterval(timer)
})
defineExpose({ start, working })
</script>

<template>
  <section
    v-if="task || failure || error || pollError"
    class="border-line-1 bg-base-2 mx-2 my-2 max-h-[45%] shrink-0 overflow-auto rounded border p-2 text-xs"
    aria-label="创作任务"
  >
    <ErrorPanel :error="failure" class="mb-1" @dismiss="failure = null" />
    <p v-if="error" role="alert" class="text-st-failed">{{ error }}</p>
    <!-- 进度一时拉不到不是任务失败（它在后端照跑），所以是警示色的一句话，不是红字 -->
    <p v-else-if="pollError" role="status" class="text-st-review">{{ pollError }}</p>
    <template v-if="task">
      <div class="flex items-center justify-between gap-2">
        <strong>{{ task.state.goal === 'screenplay' ? '完整剧本' : '完整分镜' }}</strong
        ><span>{{ labels[task.status] }}</span>
      </div>
      <p class="text-fg-3 mt-1">
        {{ task.state.mode === 'frames' ? '制帧制作' : '直接制作' }} · 进度自动保存
      </p>
      <p class="text-fg-2 my-1" role="status">{{ task.state.message }}</p>
      <p v-if="task.state.outlines" class="text-fg-3">
        {{ task.state.scenes.length }} / {{ task.state.outlines.length }} 幕已完成 ·
        {{ task.state.scenes.reduce((n, s) => n + s.shots.length, 0) }} 个镜头
      </p>
      <p v-if="task.state.error" class="text-st-failed mt-1">{{ task.state.error }}</p>
      <details v-if="task.state.draft" class="my-2">
        <summary class="cursor-pointer text-accent">查看完整草稿</summary>
        <div class="mt-2 max-h-72 overflow-auto whitespace-pre-wrap text-fg-2">
          {{ task.state.draft.screenplay_md }}
          <div v-for="(scene, i) in task.state.scenes" :key="i" class="mt-3">
            <strong>{{ scene.title }}</strong>
            <div v-for="(shot, j) in scene.shots" :key="j" class="mt-2">
              <p>{{ j + 1 }}. {{ shot.title }} — {{ shot.description }}</p>
              <template v-if="task.state.mode === 'frames'">
                <p v-if="shot.video_prompt" class="mt-1">视频提示词：{{ shot.video_prompt }}</p>
                <div v-for="(frame, k) in shot.frames" :key="k" class="ml-2 mt-1">
                  <strong>
                    画面 {{ k + 1 }} · {{ frame.title }}
                    {{ frame.role ? `（${FRAME_ROLE_LABEL[frame.role]}）` : '' }}
                  </strong>
                  <p v-if="frame.story">对应剧情：{{ frame.story }}</p>
                  <p>图片提示词：{{ frame.prompt }}</p>
                </div>
              </template>
            </div>
          </div>
        </div>
      </details>
      <div class="mt-2 flex flex-wrap gap-2">
        <button
          v-if="['running', 'applying'].includes(task.status)"
          :disabled="busy"
          class="text-accent"
          @click="control('pause')"
        >
          暂停
        </button>
        <button
          v-if="['paused', 'failed'].includes(task.status)"
          :disabled="busy"
          class="text-accent"
          @click="control('resume')"
        >
          从检查点恢复
        </button>
        <button
          v-if="task.status === 'review'"
          :disabled="busy"
          class="text-accent"
          @click="control('apply')"
        >
          采用完整结果
        </button>
        <button
          v-if="['review', 'paused', 'failed'].includes(task.status)"
          :disabled="busy"
          class="text-fg-3"
          @click="control('discard')"
        >
          丢弃未采用草稿
        </button>
      </div>
    </template>
  </section>
</template>
