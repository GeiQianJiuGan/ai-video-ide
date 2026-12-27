<script setup lang="ts">
/**
 * 「当前生效」：每条链到底走哪条路、连的是哪儿、绑了什么、缺什么。
 *
 * 配置散在好几处（设置页的几个分组、「默认预设」那张表、「Tela 引擎」页、工程概览页），
 * 每一处只说自己那一格。这张表把它们合起来说一遍——**一条判断都不在前端算**，
 * 全部照 `GET /settings/effective` 画（后端与工程里那次解析是同一段代码）。
 *
 * 三个取舍：
 *   · 没配也不算故障的那几条（出图 / 配音 / LLM）画成灰色的「没配」，不画成红色——
 *     手动那条路走得通，红色只留给「按下生成会报错」的那种；
 *   · 缺什么连建议一起摆出来（硬约束 4），不是一个红点；
 *   · 每一行都带「去哪儿改」：设置页里的分组由父组件滚过去（`jump`），别的页面直接跳。
 */
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { RefreshCw } from '@lucide/vue'
import AppBadge from './AppBadge.vue'
import AppButton from './AppButton.vue'
import { ApiError } from '@/shared/api/client'
import { settingsApi, type EffectiveConfig, type EffectiveRow } from '@/shared/api/settings'

const emit = defineEmits<{ jump: [string] }>()

const data = ref<EffectiveConfig | null>(null)
const failed = ref<ApiError | null>(null)
const busy = ref(false)

async function load(): Promise<void> {
  busy.value = true
  try {
    data.value = await settingsApi.effective()
    failed.value = null
  } catch (err) {
    if (!(err instanceof ApiError)) throw err
    failed.value = err
  } finally {
    busy.value = false
  }
}

onMounted(load)
defineExpose({ load })

function tone(row: EffectiveRow): 'ok' | 'warn' | 'neutral' {
  if (row.ready) return 'ok'
  return row.optional ? 'neutral' : 'warn'
}

function stateText(row: EffectiveRow): string {
  if (row.ready) return '可以用'
  return row.optional ? '没配' : '还缺东西'
}

/**
 * 「这个答案是谁给的」。这张表摆在设置页上，所以不能照工程页那句「跟随设置页」说——
 * 在这儿要分清的是「你选过」还是「谁都没选过、用的是代码里的默认值」。
 */
const SOURCE_TEXT: Record<string, string> = {
  settings: '在设置里选的',
  default: '默认值（没选过）',
  project: '工程指定',
}

function sourceText(row: EffectiveRow): string {
  return SOURCE_TEXT[row.provider_source] ?? ''
}
</script>

<template>
  <div>
    <div v-if="failed" class="text-st-review px-4 py-3 text-xs">
      读不到当前生效的配置：{{ failed.title }}
    </div>
    <div v-if="data" class="overflow-x-auto">
      <table class="w-full text-xs">
        <thead>
          <tr class="text-fg-4 border-line-1 bg-base-2/40 border-b text-left text-2xs">
            <th class="px-4 py-2 font-medium">用途</th>
            <th class="px-3 py-2 font-medium">走哪条路</th>
            <th class="px-3 py-2 font-medium">连的是哪儿</th>
            <th class="px-3 py-2 font-medium">用的是什么</th>
            <th class="px-4 py-1.5 text-right font-medium">
              <AppButton size="sm" variant="ghost" :disabled="busy" @click="load()">
                <RefreshCw :size="11" />刷新
              </AppButton>
            </th>
          </tr>
        </thead>
        <tbody class="divide-line-1 divide-y">
          <template v-for="row in data.rows" :key="row.id">
            <tr class="hover:bg-base-2/35 align-top transition-colors">
              <td class="text-fg-1 px-4 py-2.5 font-medium">{{ row.title }}</td>
              <td class="text-fg-1 px-3 py-2.5">
                {{ row.provider || '—' }}
                <span v-if="sourceText(row)" class="text-fg-4 mt-0.5 block text-2xs">
                  {{ sourceText(row) }}
                </span>
              </td>
              <td class="text-fg-2 px-3 py-2.5 font-mono text-2xs break-all">
                {{ row.target || '—' }}
              </td>
              <td class="text-fg-1 px-3 py-2.5">
                <template v-if="row.bound_label">
                  <span class="text-fg-4">{{ row.bound_label }}：</span>{{ row.bound || '还没选' }}
                </template>
                <template v-else>—</template>
                <span v-if="row.bound_detail" class="text-fg-4 mt-0.5 block text-2xs break-all">
                  {{ row.bound_detail }}
                </span>
              </td>
              <td class="px-4 py-2.5 text-right whitespace-nowrap">
                <AppBadge :tone="tone(row)">{{ stateText(row) }}</AppBadge>
              </td>
            </tr>
            <tr v-if="row.issue && !row.ready" class="bg-base-2/25">
              <td />
              <td colspan="4" class="px-3 py-2">
                <p class="text-2xs" :class="row.optional ? 'text-fg-3' : 'text-st-review'">
                  {{ row.issue.title
                  }}<template v-if="row.issue.detail">：{{ row.issue.detail }}</template>
                </p>
                <ul v-if="!row.optional" class="text-fg-4 mt-1 space-y-0.5 text-2xs">
                  <li v-for="line in row.issue.suggestions" :key="line">· {{ line }}</li>
                </ul>
                <button
                  v-if="row.where.page === 'settings'"
                  class="text-accent hover:text-accent-hi mt-1 text-2xs font-medium transition-colors"
                  @click="emit('jump', row.where.section)"
                >
                  去{{ row.where.label }} →
                </button>
                <RouterLink
                  v-else
                  :to="{ name: row.where.page }"
                  class="text-accent hover:text-accent-hi mt-1 inline-block text-2xs font-medium transition-colors"
                >
                  去{{ row.where.label }} →
                </RouterLink>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <p
      v-if="data"
      class="text-fg-4 border-line-1 bg-base-2/30 border-t px-4 py-2 text-2xs leading-relaxed"
    >
      {{ data.note }}
    </p>
  </div>
</template>
