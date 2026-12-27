<script setup lang="ts">
/**
 * 一串四要素问题（后端回的 `issues[]`，不是抛出来的错误）。
 *
 * 「模型目录不存在」「跨盘建不了硬链接」这类事不让整个请求失败，但必须连建议一起摆出来
 * （硬约束 4）——`ErrorPanel` 管的是一次请求的失败，这里管的是一份结果里附带的问题。
 */
import type { ErrorPayload } from '@/shared/api/client'

withDefaults(defineProps<{ issues: ErrorPayload[]; tone?: 'warn' | 'fail' }>(), { tone: 'warn' })
</script>

<template>
  <ul v-if="issues.length" class="space-y-1">
    <li
      v-for="(issue, i) in issues"
      :key="`${issue.title}-${i}`"
      class="bg-base-2 border p-1.5 text-2xs"
      :class="tone === 'fail' ? 'border-st-failed/40' : 'border-st-review/40'"
    >
      <p class="text-fg-1">{{ issue.title }}</p>
      <p v-if="issue.detail" class="text-fg-3 break-words">{{ issue.detail }}</p>
      <ul v-if="issue.suggestions?.length" class="text-fg-4 mt-0.5 space-y-px">
        <li v-for="line in issue.suggestions" :key="line">· {{ line }}</li>
      </ul>
    </li>
  </ul>
</template>
