<script setup lang="ts">
/**
 * 核心链路条：把「这个系统怎么工作」画成一条可点击的流水线。
 *
 * 它只出现在项目概览页——链路上的每一节点（Character / Scene / Shot / …）
 * 都是某个工程里的数据，没打开工程时画它没有意义，点了也无处可去。
 */
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { ChevronRight } from '@lucide/vue'
import AppPanel from './AppPanel.vue'
import { CHAIN } from '@/app/features'

const route = useRoute()
const pid = computed(() => (route.params.pid as string | undefined) ?? null)
</script>

<template>
  <AppPanel title="核心链路">
    <div class="flex flex-wrap items-stretch gap-1.5 p-3.5">
      <template v-for="(node, i) in CHAIN" :key="node.label">
        <ChevronRight v-if="i > 0" :size="13" class="text-fg-4/70 self-center" />
        <component
          :is="node.route && pid ? RouterLink : 'div'"
          :to="node.route && pid ? { name: node.route, params: { pid } } : undefined"
          class="border-line-1 bg-base-2/80 flex min-w-26 flex-col gap-0.5 rounded-sm border px-2.5 py-2 transition-all duration-150"
          :class="
            node.route && pid
              ? 'hover:border-accent/45 hover:bg-base-3 hover:-translate-y-px'
              : 'opacity-80'
          "
        >
          <div class="flex items-center gap-1.5">
            <span class="text-accent/80 tnum font-mono text-[10px]">
              {{ String(i + 1).padStart(2, '0') }}
            </span>
            <span class="text-fg-1 font-mono text-2xs font-medium">{{ node.label }}</span>
          </div>
          <span class="text-fg-4 text-2xs leading-snug">{{ node.desc }}</span>
        </component>
      </template>
    </div>
    <p class="text-fg-4 border-line-1 bg-base-2/35 border-t px-3.5 py-2 text-2xs leading-relaxed">
      业务层不绑定任何具体视频模型：差异全部下沉到生成适配层（provider）。模型端的图由模型端维护，
      本工具只按约定注入入口参数。生成版本永不覆盖。
    </p>
  </AppPanel>
</template>
