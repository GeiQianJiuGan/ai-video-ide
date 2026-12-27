<script setup lang="ts">
/**
 * 功能页标题条：图标 + 标题 + **还缺的**能力徽标 + 一句话作用。
 *
 * 以前这里常驻一枚里程碑徽标（M1 / M4…）和每一项依赖的徽标。里程碑是开发期的编号，对用的人
 * 没有意义；依赖齐了还挂着绿徽标，等于每一页顶上都有三四枚不需要读的东西。现在只在**缺**的
 * 时候说：缺 ComfyUI / FFmpeg 是警示，LLM 是可选的所以只是中性提示。
 *
 * 从 FeatureView 里抽出来，好让「已接后端的实页面」和「还是外壳的页面」
 * 顶部长得一模一样——注册表（app/features.ts）仍是这些文案的唯一真源。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import AppBadge from './AppBadge.vue'
import { REQUIREMENT_LABEL, featureByRoute, type Requirement } from '@/app/features'
import { useSystemStore } from '@/stores/system'

const props = defineProps<{
  /** 留空时取当前路由名。 */
  route?: string
  title?: string
  purpose?: string
}>()

const currentRoute = useRoute()
const sys = useSystemStore()

const feature = computed(() =>
  featureByRoute(props.route ?? (currentRoute.name as string | undefined)),
)

function satisfied(req: Requirement): boolean {
  if (req === 'backend') return sys.health !== null
  return sys.deps.find((d) => d.name === req)?.ok ?? false
}

/** 这一页还缺哪几样。齐了的不列——没有要用户做的事，就不占他的注意力。 */
const missing = computed<Requirement[]>(() =>
  (feature.value?.requires ?? []).filter((req) => !satisfied(req)),
)
</script>

<template>
  <header
    v-if="feature"
    class="border-line-1 bg-base-1/90 shrink-0 border-b px-4 py-3 shadow-[inset_0_-1px_0_rgba(0,0,0,0.2)]"
  >
    <div class="flex items-center gap-2.5">
      <div
        class="border-accent/25 bg-accent/10 text-accent flex size-7 shrink-0 items-center justify-center rounded-sm border"
      >
        <component :is="feature.icon" :size="15" :stroke-width="1.75" />
      </div>
      <div class="min-w-0 flex-1">
        <div class="flex flex-wrap items-center gap-2">
          <h1 class="text-fg-1 text-sm font-semibold tracking-tight">
            {{ props.title ?? feature.title }}
          </h1>
          <AppBadge
            v-for="r in missing"
            :key="r"
            :tone="r === 'llm' ? 'neutral' : 'warn'"
            :title="
              r === 'llm'
                ? '没配 LLM：AI 协作用不了，手动路径不受影响'
                : '这一项还没就绪，去设置页看看'
            "
          >
            {{ r === 'llm' ? '未配 LLM（可选）' : `缺 ${REQUIREMENT_LABEL[r]}` }}
          </AppBadge>
        </div>
        <p class="text-fg-3 mt-0.5 text-xs leading-relaxed">
          {{ props.purpose ?? feature.purpose }}
        </p>
      </div>
      <div class="ml-auto flex shrink-0 items-center gap-1.5"><slot name="actions" /></div>
    </div>
  </header>
</template>
