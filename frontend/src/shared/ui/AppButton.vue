<script setup lang="ts">
/** 基础按钮。密度与 --spacing-row 对齐，带触感层级与悬停反馈。 */
withDefaults(
  defineProps<{
    variant?: 'default' | 'primary' | 'ghost' | 'danger'
    size?: 'sm' | 'md'
    disabled?: boolean
    /** 表单里的提交按钮要显式声明，否则回车提交不了。 */
    type?: 'button' | 'submit'
  }>(),
  { variant: 'default', size: 'md', disabled: false, type: 'button' },
)

const VARIANT = {
  default:
    'bg-base-2 hover:bg-base-3 text-fg-1 border-line-1 hover:border-line-2 shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]',
  primary:
    'bg-accent/18 hover:bg-accent/26 text-accent-hi border-accent/45 hover:border-accent/70 shadow-[inset_0_1px_0_rgba(94,234,212,0.18),0_1px_2px_rgba(0,0,0,0.3)]',
  ghost:
    'bg-transparent hover:bg-base-2/90 text-fg-2 hover:text-fg-1 border-transparent hover:border-line-1/60',
  danger:
    'bg-st-failed/8 hover:bg-st-failed/18 text-st-failed border-st-failed/25 hover:border-st-failed/45',
} as const

const SIZE = {
  sm: 'h-7 px-2.5 text-xs',
  md: 'h-row px-3.5 text-xs',
} as const
</script>

<template>
  <button
    :type="type"
    :disabled="disabled"
    class="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-sm border font-medium transition-all duration-150 active:translate-y-px disabled:pointer-events-none disabled:opacity-40"
    :class="[VARIANT[variant], SIZE[size]]"
  >
    <slot />
  </button>
</template>
