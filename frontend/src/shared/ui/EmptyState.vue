<script setup lang="ts">
/**
 * 空状态：告诉用户「这里将出现什么」以及「现在该做什么」。
 * 硬要求——不允许出现没有下一步动作的空白区域。
 */
import { Sparkles } from '@lucide/vue'

defineProps<{
  title: string
  body?: string
}>()
</script>

<template>
  <div
    class="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 px-6 py-10 text-center"
  >
    <div
      class="border-line-1 bg-base-2/80 text-fg-3 mb-1 flex size-10 items-center justify-center rounded-lg border shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]"
    >
      <slot name="icon">
        <Sparkles :size="16" :stroke-width="1.6" />
      </slot>
    </div>
    <p class="text-fg-1 text-sm font-medium">{{ title }}</p>
    <p v-if="body" class="text-fg-3 max-w-md text-xs leading-relaxed">{{ body }}</p>
    <div v-if="$slots.default" class="mt-2.5 flex flex-wrap items-center justify-center gap-2">
      <slot />
    </div>
  </div>
</template>
