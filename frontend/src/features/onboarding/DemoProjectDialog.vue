<script setup lang="ts">
/**
 * 演示项目弹窗：一份现成的小片子，照着它看每一页是怎么组织的。
 *
 * 它原来是五步向导里的第二步；向导换成了「圈按钮」的引导（`features/tour/`）之后，
 * 建演示项目这件事单独留成一个弹窗，入口在项目页。
 *
 * 照 `services/adopt.py` / `services/packages.py` 那条规矩：**先账单再动手**。弹窗一开先拉
 * `POST /onboarding/demo/plan`（一个字节都不写），把「落在哪、会建什么、多大、已经有了会怎样」
 * 摆出来，用户点了「创建并打开」才真的落地。目录可改，默认在文档目录下——安装目录在
 * Windows 上常常只读。
 *
 * 演示项目里**没有任何已生成的版本**，账单的 `warnings` 会说这句话，这里原样显示：
 * 给一个看着能播其实是假的演示，比空版本轨更糟。
 */
import { computed, ref, watch } from 'vue'
import { FolderOpen, Play, RefreshCw } from '@lucide/vue'
import AppBadge from '@/shared/ui/AppBadge.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppDialog from '@/shared/ui/AppDialog.vue'
import DirPicker from '@/shared/ui/DirPicker.vue'
import ErrorPanel from '@/shared/ui/ErrorPanel.vue'
import type { Project } from '@/shared/api/projects'
import { useOnboardingStore } from '@/stores/onboarding'
import { useProjectStore } from '@/stores/project'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ 'update:open': [boolean]; done: [project: Project] }>()

const wiz = useOnboardingStore()
const proj = useProjectStore()

const picking = ref(false)
/** 用户改过的目录；空串表示用后端给的默认位置。 */
const dir = ref('')

const target = computed(() => wiz.plan?.dir || dir.value || wiz.state?.default_demo_dir || '')

function mb(bytes: number): string {
  return bytes >= 1024 * 1024
    ? `${(bytes / 1024 / 1024).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`
}

async function refresh(): Promise<void> {
  // 失败留在 `wiz.lastError` 里，由下面的错误面板原样显示
  await wiz.loadPlan(dir.value || undefined).catch(() => {})
}

watch(
  () => props.open,
  (open) => {
    if (!open) return
    wiz.clearError()
    proj.clearError()
    void refresh()
  },
  { immediate: true },
)

function pick(path: string): void {
  dir.value = path
  void refresh()
}

/**
 * 建（或打开）演示项目，并让它成为前端的当前项目。
 *
 * 后端那边建完就已经打开了；这里再走一次 `proj.open(dir)`，是因为前端的 store 要持有那份
 * Project（`current` + 最近列表），而 open 是幂等的。
 */
async function run(): Promise<void> {
  const result = await wiz.createDemo(dir.value || undefined).catch(() => null)
  if (!result) return
  const project = await proj.open(result.project.dir).catch(() => null)
  if (!project) return
  emit('update:open', false)
  emit('done', project)
}
</script>

<template>
  <AppDialog
    :open="open"
    title="演示项目"
    subtitle="一份现成的小片子：角色、地点、道具与几幕戏"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-2 p-3">
      <ErrorPanel :error="wiz.lastError" @dismiss="wiz.clearError()" />
      <ErrorPanel :error="proj.lastError" @dismiss="proj.clearError()" />

      <div class="border-line-1 border">
        <div class="border-line-1 flex items-start gap-2 border-b px-3 py-2">
          <div class="min-w-0 flex-1">
            <p class="text-fg-3 text-2xs">落在这里</p>
            <p class="text-fg-1 mt-0.5 font-mono text-2xs break-all">
              {{ target || '正在读取…' }}
            </p>
            <p v-if="wiz.plan" class="text-fg-3 mt-1 text-2xs">
              <template v-if="wiz.plan.action === 'open'">
                这个目录里已经有一个项目了——点下面的按钮只会打开它，不重建、不覆盖。
              </template>
              <template v-else>
                约 {{ mb(wiz.plan.estimated_bytes) }}，其中大部分是几张占位素材图。
              </template>
            </p>
          </div>
          <AppButton size="sm" variant="ghost" :disabled="wiz.busy" @click="refresh()">
            <RefreshCw :size="10" />重新算
          </AppButton>
          <AppButton size="sm" @click="picking = true">
            <FolderOpen :size="10" />换个位置
          </AppButton>
        </div>

        <p class="text-fg-3 border-line-1 border-b px-3 py-1.5 text-2xs">会建这些：</p>
        <ul v-if="wiz.plan" class="divide-line-1 divide-y">
          <li
            v-for="item in wiz.plan.items"
            :key="item.kind"
            class="flex items-center gap-2 px-3 py-1.5"
          >
            <span class="text-fg-2 min-w-0 flex-1 text-xs">{{ item.label }}</span>
            <AppBadge tone="neutral">{{ item.count }}</AppBadge>
          </li>
        </ul>
        <p v-else class="text-fg-4 px-3 py-2 text-2xs">
          {{ wiz.busy ? '正在算账单…' : '账单没拿到，原因见上面。' }}
        </p>

        <ul v-if="wiz.plan?.warnings.length" class="border-line-1 border-t px-3 py-2">
          <li
            v-for="w in wiz.plan.warnings"
            :key="w"
            class="text-st-review text-2xs leading-relaxed"
          >
            · {{ w }}
          </li>
        </ul>
      </div>
    </div>

    <template #footer>
      <p class="text-fg-4 min-w-0 flex-1 text-2xs">建完直接进这个项目的概览页。</p>
      <AppButton variant="ghost" @click="emit('update:open', false)">取消</AppButton>
      <AppButton variant="primary" :disabled="wiz.busy || proj.busy || !wiz.plan" @click="run()">
        <Play :size="11" />
        {{ wiz.plan?.action === 'open' ? '打开这个项目' : '创建并打开' }}
      </AppButton>
    </template>
  </AppDialog>

  <DirPicker
    v-model:open="picking"
    :start="target"
    title="演示项目放在哪"
    confirm-label="就放这里"
    @pick="pick"
  />
</template>
