<script setup lang="ts">
/** 面板容器：统一圆角、微高光与清晰标题栏的工作区外壳。 */
withDefaults(
  defineProps<{
    title?: string
    /** 内容区是否可滚动 */
    scroll?: boolean
    /** 无边框，用于嵌套在已有边框的容器内 */
    flush?: boolean
  }>(),
  { title: '', scroll: true, flush: false },
)
</script>

<template>
  <section
    class="bg-base-1 flex min-h-0 min-w-0 flex-col overflow-hidden"
    :class="flush ? '' : 'border-line-1 studio-surface rounded-md border'"
  >
    <header
      v-if="title || $slots.actions"
      class="border-line-1 bg-base-2/70 flex h-9 shrink-0 items-center gap-2 border-b px-3.5"
    >
      <span class="text-fg-1 truncate text-xs font-semibold tracking-wide">
        {{ title }}
      </span>
      <div class="ml-auto flex items-center gap-1.5"><slot name="actions" /></div>
    </header>
    <div class="min-h-0 flex-1" :class="scroll ? 'overflow-auto' : 'overflow-hidden'">
      <slot />
    </div>
  </section>
</template>
