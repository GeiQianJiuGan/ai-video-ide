/**
 * 新手引导的内容：分几节、每一节圈哪些按钮、各说什么。**引导的文案只有这一份。**
 *
 * 以前的引导是一个五步的大弹窗（这是什么 → 演示工程 → 连上生成服务 → 绑定 → 功能巡览）：
 * 它讲的东西都对，但全在弹窗里讲——关掉弹窗，人面前还是那个不知道该点哪的界面。现在改成
 * **在真实界面上把按钮圈出来**，照做片子的顺序一步步带着点。
 *
 * 四条规矩：
 *
 *   1. **圈的是真按钮**。`target` 是模板里 `data-tour="…"` 的值，不是坐标也不是选择器；
 *      页面改版时锚点跟着元素走。`__tests__/chapters.test.ts` 逐条对账：这里引用的每一个
 *      锚点都必须真的出现在某个模板里，否则引导会圈出一块空气。
 *   2. **按访问者能做什么筛**（`stores/session.ts` 的 `can`）。线上部署里只有管理员进得了
 *      设置页，「接上生成服务」那一节对别人就是一串点不开的入口——整节不给他看。
 *   3. **不写死「现在是哪种模式」**，也不写死调用方式的名字（硬约束 1）：文案只说
 *      「连你自己的 ComfyUI，或者走通用的 REST API」这类用户看得见的话。
 *   4. **不替用户做有后果的事**。圈住的地方默认点不动（看完再说），只有标了
 *      `interactive` 的才放行；会真的入队生成、真的导出的按钮一律只讲不放行。
 *
 * 步骤怎么往下走：默认点「下一步」；写了 `go` 的是「点一下圈住的导航」，走到那一页就自动
 * 往下（按「下一步」也行——下一步自己会跳过去，所以永远不会卡住）。
 */

import type { SessionProfile } from '@/stores/session'
import type { Side } from './geometry'

export type TourCan = SessionProfile['can']

export interface TourStep {
  id: string
  /** 圈哪里：`data-tour` 的值，可以同时圈几处。不写 = 屏幕中间一张卡（开场白）。 */
  target?: string | string[]
  title: string
  /** 一段一条。 */
  body: string[]
  /** 说明卡想摆在圈的哪一边；摆不下会自动换边。 */
  placement?: Side
  /** 这一步站在哪一页（route name）。进这一步时不在那一页就先跳过去。 */
  route?: string
  /** 点圈住的导航、走到这一页就算做完，自动进下一步。 */
  go?: string
  /** 圈住的地方能不能直接点。写了 `go` 的恒为能。 */
  interactive?: boolean
  /** 进这一步之前先把哪一栏打开（离开这一步时恢复原样）。 */
  prepare?: 'director' | 'console'
  when?: (can: TourCan) => boolean
}

export interface TourChapter {
  id: string
  title: string
  /** 目录里那一句。 */
  summary: string
  /** 这一节要在一个打开的项目里演示。没打开时先圈出「进一个项目」的几条路。 */
  needsProject?: boolean
  when?: (can: TourCan) => boolean
  steps: TourStep[]
}

/** 管得了这台机器的人（本机，或线上的管理员）：设置页、AI 导演、演示项目都只对他开放。 */
const owner = (can: TourCan): boolean => can.settings

export const CHAPTERS: TourChapter[] = [
  {
    id: 'shell',
    title: '认识界面',
    summary: '导航、标题栏、状态条各管什么',
    steps: [
      {
        id: 'welcome',
        title: '用几分钟把这个工具走一遍',
        body: [
          '这份引导会把界面上的按钮一个个圈出来，带你照做片子的顺序走一遍：进项目 → 备角色与场景 → 写剧本拆镜头 → 生成画面 → 拼成片。',
          '圈住的地方写着「点一下」就照着点，其余的看完按「下一步」。随时可以暂停下来自己试，进度会记住。',
        ],
      },
      {
        id: 'nav',
        target: 'nav',
        placement: 'right',
        title: '左边这一条是导航',
        body: [
          '没打开项目时，这里只有应用级的几项。打开项目之后，它会换成按做片子的顺序排好的项目内功能。',
        ],
      },
      {
        id: 'place',
        target: 'title-place',
        placement: 'bottom',
        title: '你在哪',
        body: ['标题栏这一段一直写着「哪个项目 › 哪个功能」。'],
      },
      {
        id: 'palette',
        target: 'title-palette',
        placement: 'bottom',
        title: '找不到入口就搜',
        body: [
          '所有功能都能在这里按名字搜到并跳过去（Ctrl K）。不在左栏里的细看页面，比如生成队列，也从这里进。',
        ],
      },
      {
        id: 'status',
        target: 'status-bar',
        placement: 'top',
        title: '底下是系统状态',
        body: [
          '后端与各项外部依赖各一盏灯：绿的可用；红的把鼠标停上去，会写明原因和怎么修。',
          '生成服务和 LLM 没接上，不影响先把项目搭起来——角色、剧本、分镜、时间线都能手动做。',
        ],
      },
    ],
  },
  {
    id: 'project',
    title: '进一个项目',
    summary: '项目内的导航与概览页',
    needsProject: true,
    steps: [
      {
        id: 'project-nav',
        target: 'nav',
        placement: 'right',
        title: '进了项目，导航换成了做片子的顺序',
        body: [
          '从上到下：概览 → 创作准备（角色、场景、道具）→ 叙事规划（剧本、分镜）→ 成片（时间线、资产）。',
          '顺序不能跳：镜头要引用角色与地点，所以先备素材，再写戏。',
        ],
      },
      {
        id: 'project-exit',
        target: 'nav-exit',
        placement: 'right',
        title: '回项目列表',
        body: ['点它离开这个项目的工作区。已经在排队的生成任务会继续在后台跑，回来接着看。'],
      },
      {
        id: 'overview',
        route: 'dashboard',
        target: 'overview-progress',
        placement: 'bottom',
        title: '概览页：做到哪了',
        body: [
          '打开项目先看到这一页：多少镜头已经有画面、总片长多少、卡在哪。项目还是空的时候，它会直接告诉你下一步去哪。',
        ],
      },
      {
        id: 'overview-env',
        route: 'dashboard',
        target: 'overview-env',
        placement: 'left',
        title: '这个项目能不能出片',
        body: [
          '右边这一栏是运行环境，以及这个项目走哪条生成路线、预设绑没绑上。显示「还缺东西」时，生成会被拦下并写明缺什么。',
        ],
      },
    ],
  },
  {
    id: 'cast',
    title: '备角色与场景',
    summary: '谁出场、在哪里、用什么道具',
    needsProject: true,
    steps: [
      {
        id: 'go-characters',
        target: 'nav-characters',
        placement: 'right',
        go: 'characters',
        title: '第一件事：定下谁出场',
        body: ['点左边的「角色」。'],
      },
      {
        id: 'cast-create',
        route: 'characters',
        target: 'cast-create',
        placement: 'bottom',
        interactive: true,
        title: '新建角色只要一个名字',
        body: [
          '建好后系统会顺手给它一个「默认形象」——没有形象的角色没法被镜头引用。',
          '想试就点它建一个，弹窗关掉后引导接着走。',
        ],
      },
      {
        id: 'cast-list',
        route: 'characters',
        target: 'cast-list',
        placement: 'right',
        interactive: true,
        title: '点一位角色',
        body: ['选中之后，中间换成它的形象与角色表，右边是属性。'],
      },
      {
        id: 'cast-appearances',
        route: 'characters',
        target: 'cast-appearances',
        placement: 'bottom',
        title: '一个角色可以有多个形象',
        body: [
          '少年、成年、战损各是一个形象。「派生」出来的形象默认继承父形象的特征，只有你改过的字段才算覆写。',
        ],
      },
      {
        id: 'cast-sheets',
        route: 'characters',
        target: 'cast-sheets',
        placement: 'top',
        title: '角色表：让人物不走形的那张图',
        body: [
          '每个形象配一张多视角参考图：可以上传，也可以用工具条上的「生成角色表」让模型出一张（要先接上出图服务）。',
          '之后每个镜头会自动引用当前这一版。新版本只增不改，旧的一张都不会被覆盖。',
        ],
      },
      {
        id: 'go-locations',
        target: 'nav-locations',
        placement: 'right',
        go: 'locations',
        title: '第二件事：定下在哪里',
        body: ['点「场景」。'],
      },
      {
        id: 'world',
        route: 'locations',
        target: ['world-list', 'world-variants'],
        title: '地点是「哪儿」，变体是「什么时候的那儿」',
        body: [
          '同一处的白天与雨夜各是一个变体，各挂一套参考图。剧本里的一场戏引用的是变体，所以换天气不用重建地点。',
        ],
      },
      {
        id: 'props',
        target: 'nav-props',
        placement: 'right',
        title: '反复出现的东西建成道具',
        body: [
          '怀表、佩剑、招牌这类要在多个镜头里长得一样的东西，在「道具」页登记并配参考图。一次性的摆设写在镜头描述里就够了。',
        ],
      },
    ],
  },
  {
    id: 'story',
    title: '写剧本、拆镜头',
    summary: '把故事切成幕与镜头',
    needsProject: true,
    steps: [
      {
        id: 'go-story',
        target: 'nav-story',
        placement: 'right',
        go: 'story',
        title: '把故事写进来',
        body: ['点「剧本」。'],
      },
      {
        id: 'story-scenes',
        route: 'story',
        target: 'story-scenes',
        interactive: true,
        title: '一部片子拆成幕，一幕拆成镜头',
        body: ['点一幕把它展开，就能看到里面的镜头；展开后最底下那一行可以给它加镜头。'],
      },
      {
        id: 'story-new',
        route: 'story',
        target: 'story-new-scene',
        placement: 'bottom',
        interactive: true,
        title: '手动建一幕',
        body: ['填个名字再点「新建」。这条路不依赖任何 AI，完整流程照样走得通。'],
      },
      {
        id: 'story-props',
        route: 'story',
        target: 'story-scene-props',
        placement: 'left',
        title: '把这一幕钉在一个地点上',
        body: [
          '选中一幕后，在这里改它的梗概与时间，并把它挂到某个地点变体上——这一幕的镜头会顺着这条线取参考图。',
        ],
      },
      {
        id: 'director-button',
        route: 'story',
        target: 'title-director',
        placement: 'bottom',
        when: owner,
        title: '也可以把剧情讲给 AI 导演',
        body: ['点它会在右侧叫出 AI 导演（Ctrl I）。这一栏跟着你换页，不会关掉。'],
      },
      {
        id: 'director-dock',
        route: 'story',
        target: 'director-dock',
        placement: 'left',
        prepare: 'director',
        when: owner,
        title: '它只提提案，你点了采用才生效',
        body: [
          '接好 LLM（大模型）之后，在这一栏底下说一句话，比如「把这段剧情拆成三幕」。它先看清项目现状，再给出一份可以逐条审阅的提案——默认情况下，按下「采用」之前项目里什么都不会变。',
          '还没接 LLM 时这一栏只有一句提示。没关系，前面几步手动都能做完。',
        ],
      },
    ],
  },
  {
    id: 'board',
    title: '分镜板',
    summary: '每个镜头一张卡，成批推进',
    needsProject: true,
    steps: [
      {
        id: 'go-board',
        target: 'nav-storyboard',
        placement: 'right',
        go: 'storyboard',
        title: '每个镜头一张卡',
        body: ['点左边圈住的分镜入口。'],
      },
      {
        id: 'mode',
        target: 'nav-mode',
        placement: 'right',
        title: '两种制作方式',
        body: [
          '「直出」：用剧情与设定素材直接生成视频。「制帧」：先做出镜头的关键画面，再用画面生成视频——选它时左栏会多出「制作图片」。',
          '切换只改变导航与分镜页显示的内容，不动项目里的数据。',
        ],
      },
      {
        id: 'board-lanes',
        route: 'storyboard',
        target: 'board-lanes',
        interactive: true,
        title: '一幕一条泳道',
        body: [
          '卡片上写着状态、版本数和缺什么；卡片之间那条线是转场。',
          '单击一张卡选中它，右边那一栏会跟着换。',
        ],
      },
      {
        id: 'board-inspector',
        route: 'storyboard',
        target: 'board-inspector',
        placement: 'left',
        title: '选中的镜头在这里改',
        body: ['标题、时长、剧情与提示词都在右边这一栏，改完即存。'],
      },
      {
        id: 'board-run',
        route: 'storyboard',
        target: ['board-generate-scene', 'board-run'],
        placement: 'bottom',
        title: '成批生成',
        body: [
          '左边那一颗把选中镜头所在的那一幕全部入队，右边那一颗把全片按顺序生成。',
          '缺上下文的镜头会被跳过并写明原因，不会悄悄失败。',
        ],
      },
    ],
  },
  {
    id: 'generate',
    title: '生成画面',
    summary: '进镜头工作台出一个版本，看任务跑到哪',
    needsProject: true,
    steps: [
      {
        id: 'board-enter',
        route: 'storyboard',
        target: 'board-lanes',
        go: 'shot',
        title: '进一个镜头的工作台',
        body: ['在分镜板上双击一张卡。'],
      },
      {
        id: 'shot-pick',
        route: 'shot',
        target: 'shot-picker',
        placement: 'bottom',
        interactive: true,
        title: '镜头工作台：这条片段是怎么来的',
        body: [
          '先在这里选一个镜头——从分镜板双击卡片进来的话已经选好了。这一页列着真正喂给模型的每一张参考图、提示词与参数。',
        ],
      },
      {
        id: 'shot-generate',
        route: 'shot',
        target: 'shot-generate',
        placement: 'bottom',
        title: '生成',
        body: [
          '按当前的上下文入队一个新版本。版本只增不改：每次生成都是新的一版，换用哪一版只是换个指针，旧的一条都不删。',
          '生成服务还没接上时，按下去会直接告诉你缺什么、去哪里配。',
        ],
      },
      {
        id: 'tasks',
        target: 'status-tasks',
        placement: 'top',
        title: '任务在后台排队跑',
        body: ['生成不用守着。点状态条上的这一项，底部会升起控制台。'],
      },
      {
        id: 'console',
        target: 'console',
        placement: 'top',
        prepare: 'console',
        title: '控制台：任务框与日志框',
        body: [
          '每个任务跑到哪、失败的原因与修法都在任务框里，这里还能暂停队列、重试失败的任务。再点一次状态条上的「任务」就收起来。',
        ],
      },
    ],
  },
  {
    id: 'timeline',
    title: '拼成片',
    summary: '装配时间线并导出',
    needsProject: true,
    steps: [
      {
        id: 'go-timeline',
        target: 'nav-timeline',
        placement: 'right',
        go: 'timeline',
        title: '把镜头拼成片',
        body: ['点「时间线」。'],
      },
      {
        id: 'assemble',
        route: 'timeline',
        target: 'timeline-assemble',
        placement: 'bottom',
        title: '自动装配',
        body: [
          '按幕与镜头的顺序，把每个镜头当前采用的那一版铺到视频轨上。还没有版本的镜头会被跳过，并写明理由。',
          '之后哪个镜头换了版本，再点一次就同步过来；你手工做的裁切、静音都会保留。',
        ],
      },
      {
        id: 'export',
        route: 'timeline',
        target: 'timeline-export',
        placement: 'bottom',
        title: '导出成片',
        body: ['用原始素材合成最终视频。配乐、切分、调音量都在这一页的轨道上做，不依赖 AI。'],
      },
      {
        id: 'assets',
        target: 'nav-assets',
        placement: 'right',
        title: '所有文件的总账',
        body: [
          '「资产」页列着项目里每一个落盘的文件：哪来的、被谁用着、哪些已经没人引用可以清理。',
        ],
      },
    ],
  },
  {
    id: 'service',
    title: '接上生成服务',
    summary: '视频生成与 LLM 在哪里配',
    when: owner,
    steps: [
      {
        id: 'go-settings',
        target: 'nav-settings',
        placement: 'right',
        go: 'settings',
        title: '生成服务在设置里接',
        body: ['点左下角的「设置」。进设置不会退出当前项目。'],
      },
      {
        id: 'settings-nav',
        route: 'settings',
        target: 'settings-nav',
        placement: 'right',
        title: '设置按分区排',
        body: ['点一项直接滚到那一块。哪一组有改了没保存的，这里会标出来。'],
      },
      {
        id: 'settings-video',
        route: 'settings',
        target: 'settings-video',
        title: '视频生成：唯一必须接的一项',
        body: [
          '先选「调用方式」：连你自己的 ComfyUI，或者走通用的 REST API。填好后点这一块右上角的「测试连接」，连不上会写明原因与修法。',
        ],
      },
      {
        id: 'settings-llm',
        route: 'settings',
        target: 'settings-llm',
        title: 'LLM（可选）',
        body: ['AI 导演拆剧本、写提示词用的大模型。不接也行，手动能走完全程。'],
      },
      {
        id: 'settings-save',
        route: 'settings',
        target: 'settings-save',
        title: '改完要点保存',
        body: ['这一页的改动不会自动生效，点「保存」才写进配置。API Key 保存后不再显示明文。'],
      },
      {
        id: 'settings-presets',
        route: 'settings',
        target: 'settings-presets',
        title: '默认预设：每种用途用哪一份图',
        body: [
          '走 ComfyUI 的话，在这张表的「普通镜头」那一行选一份预设图就能开始生成，其余几行留空会沿用它。',
          '预设图在「预设 Workflow」页上传与管理，按 Ctrl K 搜「预设」就能进。',
        ],
      },
    ],
  },
  {
    id: 'finish',
    title: '走完了',
    summary: '以后去哪里再看',
    steps: [
      {
        id: 'again',
        target: 'title-tour',
        placement: 'bottom',
        title: '引导到这里结束',
        body: ['以后想再看哪一节，点标题栏的「引导」，从目录里直接挑。'],
      },
    ],
  },
]

/**
 * 「先进一个项目」那一步。它不属于哪一节：任何一节标了 `needsProject`、而眼下没有打开的
 * 项目时，引导层就先摆它，项目一打开自动让位给原来那一步。
 *
 * 圈住的是项目页上能进项目的全部入口（顶上那排按钮 + 列表），而且放行点击：选哪一条路
 * 是用户的事。弹出来的「新建项目」「演示项目」弹窗由它们自己讲清楚，引导此时让到一边。
 */
export function projectGate(can: TourCan): TourStep {
  const ways: string[] = []
  if (can.settings) {
    ways.push(
      '点「演示项目」：一份现成的小片子，角色、地点、道具和几幕戏都有。会先列出要建什么、放在哪，你确认了才动手',
    )
  }
  if (can.create_project) ways.push('点「新建项目」：只填一个名字')
  ways.push('在下面的列表里点「打开」')
  const lead = '接下来几节要在一个打开的项目里演示'
  return {
    id: 'gate',
    route: 'projects',
    target: ['project-entry', 'project-list'],
    interactive: true,
    title: '先进一个项目',
    // 只有一条路时不说「任选」
    body:
      ways.length > 1
        ? [`${lead}，任选一条路：`, ...ways.map((w) => `· ${w}`)]
        : [`${lead}：${ways[0]}。`],
  }
}

export function targetsOf(step: TourStep): string[] {
  if (!step.target) return []
  return Array.isArray(step.target) ? step.target : [step.target]
}

/** 这位访问者看得到的章节与步骤。筛完一步不剩的章节整节不出现。 */
export function chaptersFor(can: TourCan): TourChapter[] {
  return CHAPTERS.filter((c) => !c.when || c.when(can))
    .map((c) => ({ ...c, steps: c.steps.filter((s) => !s.when || s.when(can)) }))
    .filter((c) => c.steps.length > 0)
}
