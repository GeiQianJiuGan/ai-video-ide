<script setup lang="ts">
/** 徽标：里程碑、能力要求、计数等短标签的统一外观。 */
withDefaults(
  defineProps<{
    tone?: 'neutral' | 'accent' | 'ok' | 'warn' | 'fail'
  }>(),
  { tone: 'neutral' },
)

const TONE = {
  neutral: 'border-line-2/80 text-fg-2 bg-base-2/90',
  accent: 'border-accent/35 text-accent-hi bg-accent/12',
  ok: 'border-st-done/35 text-st-done bg-st-done/12',
  warn: 'border-st-review/35 text-st-review bg-st-review/12',
  fail: 'border-st-failed/35 text-st-failed bg-st-failed/12',
} as const
</script>

<template>
  <span
    class="inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-2xs leading-tight font-medium whitespace-nowrap"
    :class="TONE[tone]"
  >
    <slot />
  </span>
</template>
