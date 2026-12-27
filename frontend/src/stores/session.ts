/**
 * 这位访问者在这套部署上能做什么——**本机 IDE 与线上部署的差异，前端只认这一处**。
 *
 * 这个项目起先只打算做成本机的桌面 IDE，界面默认「我就是这台机器的主人」：按后端机器上的
 * 目录打开工程、浏览它的文件系统、改应用级设置。后来加了线上部署（访问 Key + 项目范围
 * 授权），后端每条接口都守住了，前端却不知道自己跑在哪种模式下——线上的非管理员一进来就是
 * 一串 403，页面上还摆着主机路径与「重启桌面应用」这类对他毫无意义的话。
 *
 * 三条规矩：
 *   1. **问「这件事能不能做」，不问「现在是哪种模式」**。`can.*` 由后端按权限表给
 *      （`services/access.py::profile`），页面照它决定画不画那个入口；模式名只用来挑措辞。
 *   2. **读不到就当本机**（`LOCAL_PROFILE`，什么都能做）。后端没起来时界面本来就什么都做不了，
 *      错误会从各自的请求里报出来；这里再把入口全藏掉只会让人更摸不着头脑。
 *   3. **这只是「别摆一个点了必 403 的入口」**，不是安全边界——那道门在后端。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/shared/api/client'

export interface SessionProfile {
  /** local 本机直连（桌面版 / 开发期）；server 线上部署（要访问 Key）。 */
  mode: 'local' | 'server'
  name: string
  admin: boolean
  /** 这把 Key 被限定到哪几个项目；null = 不限。 */
  project_ids: string[] | null
  can: {
    /** 指定 / 浏览后端机器上的目录。 */
    host_paths: boolean
    /** 应用级设置、预设图、依赖体检、演示项目（新手引导人人都有，只是按这里筛章节）。 */
    settings: boolean
    /** Tela 本地引擎入口与配置（受管理员权限与服务端 AIVS_TELA_ENABLED 双重约束）。 */
    tela: boolean
    create_project: boolean
    write: boolean
    generate: boolean
    delete: boolean
    library: boolean
  }
}

const LOCAL_PROFILE: SessionProfile = {
  mode: 'local',
  name: '本机',
  admin: true,
  project_ids: null,
  can: {
    host_paths: true,
    settings: true,
    tela: true,
    create_project: true,
    write: true,
    generate: true,
    delete: true,
    library: true,
  },
}

export const useSessionStore = defineStore('session', () => {
  const profile = ref<SessionProfile>(LOCAL_PROFILE)
  /** true = 已经从后端读到过一次（之前显示的是「当本机」那份兜底）。 */
  const loaded = ref(false)

  const can = computed(() => profile.value.can)
  const online = computed(() => profile.value.mode === 'server')

  /** 进应用、登录之后各读一次。失败不抛：兜底就是本机那一份（规矩 2）。 */
  async function load(): Promise<void> {
    try {
      const body = await api.get<{
        profile?: Omit<SessionProfile, 'can'> & {
          can: Omit<SessionProfile['can'], 'tela'> & { tela?: boolean }
        }
      }>('/integration/capabilities')
      if (body.profile) {
        profile.value = {
          ...body.profile,
          can: {
            ...body.profile.can,
            tela: body.profile.can.tela ?? body.profile.can.settings,
          },
        }
        loaded.value = true
      }
    } catch {
      // 后端没起来 / 还没登录：保持兜底，错误由真正要用的那个请求去报
    }
  }

  return { profile, loaded, can, online, load }
})
