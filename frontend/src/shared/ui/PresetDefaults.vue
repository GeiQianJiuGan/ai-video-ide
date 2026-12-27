<script setup lang="ts">
/**
 * 「默认预设」——**每种用途用哪一份图，全应用只有这一张表**。
 *
 * 以前同一件事有三个入口、六个格子：设置页里六个手填预设名的文本框、设置页底部那份预设
 * 清单上每行四颗「设为…默认」、「预设 Workflow」页上一模一样的四颗；视频那一族还分
 * 「共用 / R2V / 首尾帧」三格，后两格留空退回共用。用户看到的是一堆互相覆盖的格子，得自己
 * 猜谁压谁——而绝大多数人只有一两份图。
 *
 * 现在每种用途一行、一个下拉，四条规矩：
 *
 *   1. **行、候选、能不能用、为什么不能，全部来自后端**（`GET /settings/presets` 的
 *      `purposes`，口径在 `providers/presets.py::purposes`）。这里一条就绪判断都不算——
 *      前端另算一遍，必然和生成时真正提交的那一份说的不一致。
 *   2. **留空是一个看得见的选项**：能沿用的那几行（衔接与转场 / 二次处理）第一项写明
 *      「沿用普通镜头（xxx）」，于是「优先级」不用猜——只填第一行，其余自动跟着。
 *   3. **改完立刻生效**，不进设置页那一批「保存」草稿：这是在指一份图，不是在敲一个地址。
 *   4. **不能用的要说出来**（硬约束 4）：沿用来的那份干不了这件事、图被删了，都是这一行
 *      底下一句话；候选里没有的当前值照旧显示成一项（标「不可用」），不悄悄变成空白。
 *
 * 「预设 Workflow」页与设置页画的是这同一个组件。工程自己另绑的那一份在概览页，
 * 那一级排在这张表前面——这句话写在表底下。
 */
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import StatusDot from '@/shared/ui/StatusDot.vue'
import type { PresetPurpose } from '@/shared/api/settings'
import { useSettingsStore } from '@/stores/settings'

withDefaults(
  defineProps<{ /** 表底下要不要给一个去「预设 Workflow」页的链接。 */ link?: boolean }>(),
  {
    link: false,
  },
)

const cfg = useSettingsStore()
const rows = computed<PresetPurpose[]>(() => cfg.presets?.purposes.rows ?? [])
const notes = computed<string[]>(() => cfg.presets?.purposes.notes ?? [])

/** 这一行底下那句小字：用的是哪一份、是自己选的还是沿用来的。有问题时让位给 `issue`。 */
function hint(row: PresetPurpose): string {
  if (row.issue) return row.issue
  return row.value ? '' : `沿用普通镜头那一份：${row.fallback}`
}

/**
 * 这一行的状态点。**红色只留给「自己选的那一份坏了」**（图被删了 / 入口没标齐）——那是要
 * 用户动手的事。沿用来的那份干不了这件事只是警示：很多人根本不做二次处理，不该为此满屏红。
 */
function dot(row: PresetPurpose): 'completed' | 'failed' | 'needs_review' | 'draft' {
  if (row.ready) return 'completed'
  if (row.value) return 'failed'
  return row.effective ? 'needs_review' : 'draft'
}

/** 第一项：留空意味着什么。能沿用的写明沿用谁，不能沿用的就是「不指定」。 */
function blank(row: PresetPurpose): string {
  if (!row.inherits) return '（不指定）'
  return row.fallback ? `沿用普通镜头（${row.fallback}）` : '沿用普通镜头（那一行还没选）'
}

/** 当前值不在候选里（图被删了 / 入口没标齐）：照旧列成一项，别让下拉悄悄变成空白。 */
function stale(row: PresetPurpose): boolean {
  return Boolean(row.value) && !row.options.includes(row.value)
}

async function pick(row: PresetPurpose, event: Event): Promise<void> {
  await cfg.setPurpose(row, (event.target as HTMLSelectElement).value).catch(() => {})
}
</script>

<template>
  <div>
    <p class="text-fg-3 border-line-1 bg-base-2/30 border-b px-4 py-2 text-2xs leading-relaxed">
      每种用途用哪一份图。<strong class="text-fg-1 font-medium"
        >只有一份图的话，只选第一行就够</strong
      >——衔接与转场、二次处理留空时沿用它。改完立刻生效。
    </p>
    <ul class="divide-line-1 divide-y">
      <li v-for="row in rows" :key="row.id" class="px-4 py-2.5">
        <div class="flex items-center gap-2.5">
          <StatusDot :status="dot(row)" />
          <label
            :for="`preset-purpose-${row.id}`"
            class="text-fg-2 w-24 shrink-0 text-xs font-medium"
          >
            {{ row.label }}
          </label>
          <select
            :id="`preset-purpose-${row.id}`"
            :value="row.value"
            :disabled="cfg.busy"
            class="border-line-1 bg-base-2 text-fg-1 h-row min-w-0 flex-1 rounded-sm border px-2.5 text-xs outline-none disabled:opacity-50"
            @change="pick(row, $event)"
          >
            <option value="">{{ blank(row) }}</option>
            <option v-if="stale(row)" :value="row.value">{{ row.value }}（不可用）</option>
            <option v-for="name in row.options" :key="name" :value="name">{{ name }}</option>
          </select>
        </div>
        <p
          v-if="hint(row)"
          class="mt-1 pl-28 text-2xs break-words"
          :class="row.issue ? (row.value ? 'text-st-failed' : 'text-st-review') : 'text-fg-4'"
        >
          {{ hint(row) }}
        </p>
      </li>
      <li v-if="!rows.length" class="text-fg-4 px-4 py-4 text-center text-xs">
        还没读到预设目录。点右上角的「刷新」再试一次。
      </li>
    </ul>
    <!-- 这台机器还留着旧版的格子之类：后端给的整句话，原样显示 -->
    <p
      v-for="note in notes"
      :key="note"
      class="text-st-review border-line-1 border-t px-4 py-2 text-2xs"
    >
      {{ note }}
    </p>
    <p class="text-fg-4 border-line-1 bg-base-2/30 border-t px-4 py-2 text-2xs leading-relaxed">
      某个工程想用别的图，在它的概览页「这个工程怎么出片」里单独选——那一处优先于这张表。
      <RouterLink
        v-if="link"
        :to="{ name: 'presets' }"
        class="text-accent hover:text-accent-hi font-medium"
      >
        上传 / 管理预设图 →
      </RouterLink>
    </p>
  </div>
</template>
