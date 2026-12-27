<script setup lang="ts">
/**
 * 预设 Workflow：**上面一张「默认预设」表，下面一份预设图库**。
 *
 * 这一页以前把「设成哪种默认」做成每一行末尾的四颗按钮（设为 R2V 默认 / 首尾帧默认 /
 * 共用默认 / 出图默认），设置页里还有一份一模一样的清单外加六个手填预设名的文本框——
 * 同一件事三个入口，谁压谁得自己猜。现在分成两件事各说一次：
 *
 *   · **用哪一份**：上面那张表（`PresetDefaults`），每种用途一行、一个下拉；
 *   · **有哪些图、每份图能干什么**：下面的图库。每行只说事实（能力徽标、参考槽位、
 *     现在被哪几种用途用着），不再摆按钮。
 *
 * 就绪判断、能力、`how_to` 全部读后端给的（`GET /settings/presets`），这里一条都不算。
 */
import { computed, onMounted, ref } from 'vue'
import { RefreshCw, Trash2, Upload } from '@lucide/vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppPanel from '@/shared/ui/AppPanel.vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import StatusDot from '@/shared/ui/StatusDot.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import FeatureHeader from '@/shared/ui/FeatureHeader.vue'
import PresetDefaults from '@/shared/ui/PresetDefaults.vue'
import type { PresetRow } from '@/shared/api/settings'
import { useSettingsStore } from '@/stores/settings'

const cfg = useSettingsStore()
const fileInput = ref<HTMLInputElement | null>(null)
const name = ref('')
const text = ref('')

onMounted(() => void cfg.load())

const rows = computed<PresetRow[]>(() => cfg.presets?.items ?? [])

/** 这份图现在被哪几种用途用着（含沿用来的）。读的是那张表的 `effective`，不另算。 */
function usedFor(row: PresetRow): string[] {
  return (cfg.presets?.purposes.rows ?? [])
    .filter((purpose) => purpose.effective === row.name)
    .map((purpose) => purpose.label)
}

/** 删之前说清后果：正被用着的那几种用途会跟着清空。 */
function removeTitle(row: PresetRow): string {
  const used = usedFor(row)
  return used.length
    ? `删掉这份图。它正被「${used.join('、')}」用着，删掉后这几项会一并清空`
    : '删掉这份图'
}

async function pick(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  await cfg.uploadPreset(file).catch(() => {})
}

async function save(): Promise<void> {
  if (!name.value.trim() || !text.value.trim()) return
  await cfg.savePreset(name.value.trim(), text.value).catch(() => {})
  if (!cfg.lastError) {
    name.value = ''
    text.value = ''
  }
}
</script>

<template>
  <div class="min-h-0 flex-1 overflow-auto">
    <FeatureHeader />
    <div class="mx-auto max-w-4xl space-y-3.5 p-4 md:p-5">
      <ErrorPanel v-if="cfg.lastError" :error="cfg.lastError" @dismiss="cfg.clearError()" />

      <AppPanel title="默认预设">
        <PresetDefaults />
      </AppPanel>

      <AppPanel title="预设图库">
        <template #actions>
          <AppButton size="sm" variant="ghost" :disabled="cfg.busy" @click="cfg.loadPresets()">
            <RefreshCw :size="12" />刷新
          </AppButton>
          <AppButton size="sm" variant="primary" :disabled="cfg.busy" @click="fileInput?.click()">
            <Upload :size="12" />上传 API json
          </AppButton>
          <input
            ref="fileInput"
            type="file"
            accept=".json,application/json"
            class="hidden"
            @change="pick"
          />
        </template>

        <!-- 「怎么把图改成本工具认的样子」由后端给（`presets.HOW_TO`）。默认折起来：
             第一次用才需要读，之后每次打开都顶着七八行说明只是噪音。 -->
        <details
          v-if="cfg.presets"
          class="border-line-1 bg-base-2/30 border-b"
          :open="!rows.length"
        >
          <summary class="text-fg-3 hover:text-fg-1 cursor-pointer px-4 py-2 text-xs font-medium">
            怎么把 ComfyUI 里的图改成这里认的样子
          </summary>
          <ul class="text-fg-4 space-y-1 px-4 pb-3 text-2xs leading-relaxed">
            <li v-for="line in cfg.presets.how_to" :key="line">· {{ line }}</li>
            <li class="font-mono">预设目录：{{ cfg.presets.dir }}</li>
          </ul>
        </details>

        <ul class="divide-line-1 divide-y">
          <li
            v-for="row in rows"
            :key="row.name"
            class="hover:bg-base-2/35 px-4 py-3 transition-colors"
          >
            <div class="flex flex-wrap items-center gap-2">
              <StatusDot :status="row.ready ? 'completed' : 'failed'" />
              <span class="text-fg-1 text-xs font-semibold">{{ row.name }}</span>
              <!-- 这份图能干什么：后端体检出来的事实 -->
              <AppBadge v-if="row.r2v_ready" tone="ok">普通镜头</AppBadge>
              <AppBadge v-if="row.flf_ready" tone="ok">首尾帧</AppBadge>
              <AppBadge v-if="row.t2i_ready" tone="ok">出图</AppBadge>
              <AppBadge v-if="row.refine_ready" tone="ok">二次处理</AppBadge>
              <AppBadge v-if="row.audio_ready" tone="ok">声音</AppBadge>
              <AppBadge v-if="row.declares_image && !row.prompt_ok" tone="fail">
                缺 AIVS_PROMPT
              </AppBadge>
              <AppBadge v-if="row.ready" :tone="row.ref_slots ? 'neutral' : 'warn'">
                参考图 {{ row.ref_slots }} 槽
              </AppBadge>
              <!-- 参考视频 / 音频 0 槽是常态，只在真标了时画 -->
              <AppBadge v-if="row.ready && row.ref_video_slots" tone="neutral">
                参考视频 {{ row.ref_video_slots }} 槽
              </AppBadge>
              <AppBadge v-if="row.ready && row.ref_audio_slots" tone="neutral">
                参考音频 {{ row.ref_audio_slots }} 槽
              </AppBadge>
              <!-- 现在被哪几种用途用着：上面那张表的另一面 -->
              <AppBadge v-if="usedFor(row).length" tone="accent">
                在用：{{ usedFor(row).join('、') }}
              </AppBadge>
              <AppButton
                size="sm"
                variant="danger"
                class="ml-auto"
                :disabled="cfg.busy"
                :title="removeTitle(row)"
                :aria-label="`删除预设 ${row.name}`"
                @click="cfg.removePreset(row.name)"
              >
                <Trash2 :size="12" />
              </AppButton>
            </div>
            <!-- 「人物形象跑偏」的原因常常就在这一句里，文案由后端给 -->
            <p
              v-if="row.ready ? row.ref_hint : row.impact"
              class="mt-1 pl-4 text-2xs leading-relaxed break-words"
              :class="row.ready && row.ref_slots ? 'text-fg-4' : 'text-st-review'"
            >
              {{ row.ready ? row.ref_hint : row.impact }}
            </p>
          </li>
          <li v-if="!rows.length" class="text-fg-3 px-4 py-8 text-center text-xs">
            还没有预设图。从 ComfyUI 用「Save (API Format)」导出一份，点右上角「上传 API json」。
          </li>
        </ul>

        <details class="border-line-1 bg-base-2/25 border-t">
          <summary class="text-fg-3 hover:text-fg-1 cursor-pointer px-4 py-2.5 text-xs font-medium">
            没有文件？直接粘贴 API 格式 json
          </summary>
          <div class="space-y-2 px-4 pb-3.5">
            <input
              v-model="name"
              placeholder="预设名，例如 minimax-h3-fast"
              class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 h-row w-full rounded-sm border px-2.5 text-xs outline-none"
            />
            <textarea
              v-model="text"
              rows="5"
              placeholder="把 ComfyUI 导出的 API 格式 json 粘在这里"
              class="border-line-1 bg-base-2 text-fg-1 placeholder:text-fg-4 w-full rounded-sm border px-2.5 py-2 font-mono text-xs outline-none"
            />
            <AppButton
              size="sm"
              variant="primary"
              :disabled="cfg.busy || !name.trim() || !text.trim()"
              :title="
                !name.trim() ? '先给这份图起个名字' : !text.trim() ? '把 json 粘进上面那个框' : ''
              "
              @click="save()"
            >
              保存这份图
            </AppButton>
          </div>
        </details>
      </AppPanel>
    </div>
  </div>
</template>
