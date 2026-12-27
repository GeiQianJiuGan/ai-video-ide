"""全局配置。所有配置均可用 AIVS_ 前缀的环境变量覆盖。"""

from __future__ import annotations

import sys
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _repo_root() -> Path:
    """「仓库根」在源码树里和在安装包里不是同一个东西。

    源码树：`backend/app/core/config.py` 往上四级就是仓库根。

    冻结成 sidecar 之后 `__file__` 落在 PyInstaller 的临时解包目录里
    （`<_MEIPASS>/app/core/config.py`），往上数四级会指到系统临时目录——那里没有
    `bin/`、也不该往里写 `.runtime/`，而且每次启动路径都变。所以冻结后改用
    **可执行文件所在目录**：Tauri 的 externalBin 把 sidecar 与 ffmpeg 装在同一层，
    正好是 `app/core/ffmpeg.py` 要找的那个位置。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


REPO_ROOT = _repo_root()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AIVS_", env_file=".env", extra="ignore")

    app_name: str = "AI Video Studio"
    version: str = "0.1.0"
    schema_version: int = 27

    # --- 网络：只监听回环，绝不对外暴露工程数据 ---
    host: str = "127.0.0.1"
    port: int = 0  # 0 = 由操作系统分配，端口写回 runtime/endpoint.json 供 Tauri 读取
    # 与前端握手的一次性 token；Tauri 启动 sidecar 时注入
    handshake_token: str = ""
    require_handshake: bool = False
    # auto 仅在回环监听时允许本机免 Key；代理 / 容器必须使用 server。
    access_mode: str = "auto"
    projects_root: Path = Field(default=REPO_ROOT / "data" / "projects")
    session_seconds: int = 28800
    session_secure_cookie: bool = True
    # 外层 HTTPS 域名的完整 Origin；只有管理员环境配置可写，绝不自动信任转发头。
    allowed_origins: list[str] = Field(default_factory=list)
    # 长视频上传；限制的是整个请求（含 multipart 边界），可用环境变量覆盖。
    upload_limit_mb: int = Field(default=10240, ge=1)

    # --- 路径 ---
    runtime_dir: Path = Field(default=REPO_ROOT / ".runtime")
    workflows_dir: Path = Field(default=REPO_ROOT / "workflows")
    # 随应用分发的二进制（FFmpeg 等）所在目录。打包后由 Tauri 壳注入主程序目录；
    # 开发期为空，由 app/core/ffmpeg.py 回退到 <repo>/bin。
    bundle_dir: Path | None = None

    # --- 外部依赖 ---
    comfy_base_url: str = "http://127.0.0.1:8188"
    # 裸名字表示「用内置的那份，没有就用 PATH」；写成路径则是指名要用它
    # （查找顺序与理由见 app/core/ffmpeg.py）。
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"

    # --- 调度器 ---
    worker_limit: int = 1
    job_max_attempt: int = 1

    # --- 幕（流程图上的一个节点）---
    # 一幕里人物 / 地点这类小节点各自的上限。9 是「一眼能数清」的默认值，
    # 与「一次能喂几张参考图」无关——后者不是设置，由模型端那份图决定。
    scene_node_limit: int = 9

    # --- 视频生成：本工具不维护模型端的图，只按约定调它 ---
    # comfy_preset  模型端保存好工作流，我们按节点 title 约定注入入口参数（默认，核心路径）
    # http_api      通用 REST 合同（提交 / 轮询 / 下载），模型端按 docs 实现
    # comfy_workflow 按用户自己那份图 + 绑定表填参数（`services/workflows.py` 那套）
    # **这是「跟随设置页」时用的那条路**：工程可以显式选另一条
    # （`project.generation_mode`，空 = 跟随这里），解析口径只有 `services/route.py`。
    video_provider: str = "comfy_preset"
    video_base_url: str = ""  # 留空时 comfy_preset 用 comfy_base_url
    video_api_key: str = ""
    video_preset: str = ""  # comfy_preset 用哪一份图（presets 目录里的文件名）
    # 应用级默认再**按角色分一层**：工程没有单独绑预设时，普通镜头按前者、衔接与转场按后者。
    # 为什么不能只有上面那一个格子：两个角色要的入口本来就不一样（R2V 只要 AIVS_PROMPT，
    # 首尾帧还要两头的帧），所以一台机器上常常是两份不同的图。只有一个格子时「工程没绑就
    # 跟随设置页」在首尾帧上必然落到一份不能用的图上，用户只能回到每个工程里各绑一次。
    # 留空 = 退回上面那份共用的（只有一份图的人什么都不用配），照 refine_preset 的老作风。
    # **解析顺序只有 services/route.py::preset_name_of 一份**，这里不做第二处判断。
    video_r2v_preset: str = ""
    video_flf_preset: str = ""
    video_timeout: int = 900  # 单次生成的等待上限（秒）
    # 参考图**没有应用级上限**：能收几张是模型端那份图的事实（comfy_preset 数
    # AIVS_REF_* 槽位），由适配层的 ref_capacity() 回答。这里再配一个数字只会和它打架，
    # 还得用户自己去对——超出槽位时改成生成前警告 + 确认（REF_OVER_CAPACITY）。
    # 把「第几张图是谁」写进提示词（`providers/base.py::render_video_prompt` 那六段，
    # `<Subject 1> is … <Picture 2>: 林小雨（常服）`）。ComfyUI 那类图收不到标签，只能靠
    # 这几句让模型知道哪张是谁；关掉就原样发送用户手写的提示词，图册照旧记进版本参数。
    video_ref_labels: bool = True
    # **这个工程照哪份 SKILL 把「导演意图」渲染成提示词**（创作层→规范层那一步）。
    # 意图是模型无关的结构化 dict（`shot.intent_json`）；渲染器按这个名字把它翻成该模型的
    # prompt 形状：`minimax-h3`（默认，MiniMax H3 六段）/ `generic`（自由散文兜底）。
    # 它是**跟随设置页**时用的那份：工程可以显式选另一份（`project.render_skill`，
    # 空 = 跟随这里），解析口径只有 `services/route.py::skill_name_of` 一份。
    # 为什么不能从 provider 推：ComfyUI 预设路根本不知道用户跑的是什么模型，所以必须显式选。
    video_skill: str = "minimax-h3"
    # 二次处理（超分 / 插帧 / 重做）用哪一份图：它必须标了 AIVS_SOURCE_VIDEO。
    # 留空时退回**出画面那份默认**（presets.app_default("r2v")：按角色那一格 → 共用那一格）
    # ——很多人就一份图，那份图上标了源视频入口也能处理。
    # **不给它单独的地址 / 密钥**：处理与出画面跑在同一台 ComfyUI 上是常态，
    # 真要分开时改 video_base_url 那一套即可，多一套配置只会多一处对不上。
    refine_preset: str = ""

    # --- Tela：MiniMax H3 专用的本地推理引擎（`tela serve`，OpenAI 兼容的 /v1/videos）---
    # 是否启用 Tela 入口与调用方式（`AIVS_TELA_ENABLED`）。本机桌面端默认开启；
    # 云端纯编排部署（无本地 GPU / 不使用 tela serve）设为 false 后，导航、命令面板、设置页、
    # 工程路由候选与状态栏均不出现 Tela，`/api/v1/tela/*` 与选中 tela 也会明确拒绝。
    tela_enabled: bool = True
    # **只连外部地址，本工具不负责起停它**：tela 常驻显存、要选 checkpoint / LoRA / 显存预算，
    # 这些都写在它自己的启动命令里（「Tela 引擎」页能照着模型视图拼出那条命令）。
    # 选了 video.provider = tela 的工程把镜头交给它；地址留空时入队那道门槛直接说缺什么。
    tela_base_url: str = ""  # 例如 http://127.0.0.1:8190（别用 8765，那是本工具开发期的端口）
    tela_api_key: str = ""  # 对应 tela 的 TELA_API_KEY；tela 没开鉴权就留空
    # 本机上 tela 的安装目录：**只用来**读版本、读它自带的 presets、跑 `tela doctor`、拼启动命令。
    # 留空不影响出片——出片只认上面那个地址。
    tela_home: str = ""
    # 模型视图目录：照 tela 要的 diffusion_models / loras / text_encoders / vae 布局，
    # 里面每个文件都是指向你原模型的**硬链接**（不复制、不占额外空间）。启动 tela 时
    # `--models` 指向它。为什么需要它见 `app/generation/tela/view.py` 开头那段。
    tela_models_view: str = ""
    # 两种镜头各用哪一份**配方**（`app/generation/tela/recipes.py`：主模型 + LoRA + 采样选项）。
    # 留空 = 不用配方，照 tela 启动时的设置出片。配方名是内置的、tela 自带 preset 读出来的
    # （`tela.` 开头）或你自己存的。入队时解析成模型名 + 选项并冻结，之后改配方不影响重试。
    # **主模型与 LoRA 只选一次，所有配方共用**（配方只管怎么采样；配方里单独写了主模型的才盖掉它）。
    # LoRA 每行一个 `文件名:强度[:fold|branch]`，只能在启动 tela 时带上，所以会写进启动命令。
    tela_model: str = ""
    tela_loras: str = ""
    tela_r2v_recipe: str = ""
    tela_flf_recipe: str = ""

    # --- 音频生成：与视频**各是一条路**，不共用一个 provider 名字 ---
    # AI 生成的视频那条音轨往往很差，而以前想换掉它只能重跑整个视频。音频独立成链之后，
    # 声音是同一个镜头上 kind="audio" 的另一版（`shot.current_audio_version_id`），
    # 画面一个字节都不用重跑。音频图和视频图不是同一份图，所以地址 / 密钥 / 预设各一套。
    # none 表示没配音频服务：音频入口一律回 MISSING_CAPABILITY 并说清怎么配，
    # 手动导入音频到音频轨那条路完全不受影响（硬约束 2 的同一个作风）。
    audio_provider: str = "none"  # none|comfy_preset|http_api
    audio_base_url: str = ""  # 留空时 comfy_preset 用 comfy_base_url
    audio_api_key: str = ""
    audio_preset: str = ""  # 音源工作流：presets 目录里的另一份图
    audio_timeout: int = 600

    # --- 图片生成：第三条链（角色四视图 / 地点参考图 / 道具图 / 镜头首尾帧候选） ---
    # 这些参考图不是装饰：context 会把它们当参考素材喂进 AIVS_REF_*，没有它们，
    # 只喂一张首帧的镜头在几秒里就把人物形象丢掉了。以前只能用户自己在别处生成再导入。
    # 与视频 / 音频同一个作风：另一份图、另一个地址、另一份密钥，各是一条路。
    # none 是默认（硬约束 2）：图片入口一律回 MISSING_CAPABILITY 并说清手动上传那条路
    # 完全不受影响。可选值来自协议表（providers/image.py::BY_NAME），加一家 API 不改这里。
    image_provider: str = "none"  # none|comfy_preset|openai_images|gemini|http_api
    image_base_url: str = ""  # 留空时用协议自己的默认地址（comfy_preset 退回 comfy_base_url）
    image_api_key: str = ""
    image_model: str = ""  # 云端端点用哪个模型（comfy_preset 不看它）
    image_preset: str = ""  # comfy_preset 用哪一份 T2I 图：presets 目录里的另一份
    image_size: str = "1024x1024"
    image_timeout: int = 300

    # --- 长视频导入与切段：全靠 FFmpeg，不需要 LLM ---
    # 画面切换的判定阈值（0~1，越大越只认剧烈的切换）。
    ingest_scene_threshold: float = 0.4
    # 一段最短多少秒——比它短的相邻切点会被合并，免得切出一堆半秒的碎片。
    ingest_min_segment: float = 1.5
    # 认不出任何切点时按这个长度铺固定窗口。
    ingest_chunk_seconds: float = 8.0
    # 超过这个大小（MB）的源文件在账单里提示「复制会很慢」，并建议引用原地。
    ingest_copy_warn_mb: int = 2048

    # --- LLM：默认关闭，Manual 模式必须全流程可用 ---
    llm_provider: str = "none"  # none|openai_compatible|anthropic|ollama
    llm_base_url: str = ""
    llm_model: str = ""
    #: 看图用哪个模型（`describe_image`）。留空 = 用主模型。单独一项是因为本机端
    #: （Ollama / LM Studio）的主模型往往不认图，而地址与密钥是同一套。
    llm_vision_model: str = ""
    llm_api_key: str = ""
    #: 单次生成最大输出 token 预算。默认 8192，调大可有效防止分镜参数长文本输出时被截断。
    llm_max_tokens: int = 8192

    # --- AI 协作栏的附件：一份 Word 剧本 / Excel 分镜表 → 一段纯文本（core/doctext.py）---
    # 抽出来的文字只填进输入框，不落库、不落盘、不出网，所以这两个数只是「别把界面和
    # 模型的上下文撑爆」的护栏：字节数挡住误传的整部片子，字符数挡住三百页的文档。
    director_attach_max_mb: int = 20
    director_attach_max_chars: int = 20000

    # --- AI 导演的自动化程度：默认「逐条审阅」，因为提案不是改动 ---
    #: 免确认模式。开着时一轮协作产出的提案**在同一个请求里直接落库**（走的还是那个
    #: `apply()`，不是第二份写路径），「一键全流程」也要它开着才允许跑——那一步要连着
    #: 拆四轮，中途每一批都得真落进库里，下一批才有 scene_id 可用。
    #: 关着是默认：数据库是用户的，改它该由用户点头。
    director_auto_apply: bool = False
    #: 全自动拆解时顺带给新建的角色 / 地点 / 道具排一张参考图（要先配好图片生成 API）。
    #: 关掉就只建素材——素材照旧建成，图那一项如实写进回执里的 `image_skipped`。
    director_auto_image: bool = True
    #: 一次「一键全流程」最多拆几幕。它同时就是这一次要烧多少 token 的上限：
    #: 分镜那一步是**按幕各来一轮**的。剩下的部分照旧可以再跑一次。
    director_max_scenes: int = 6
    #: 协作栏一轮对话里，AI 最多和模型往返多少次工具调用就停手。
    #: 拆一部长剧本是「读一段原文 → 取一份写法 → add_scene → 若干 add_shot」这样一轮
    #: 一轮推进的，一百多幕的剧本本来就要上百轮才拆得完——所以这个上限不能定死在十几。
    #: 真正拦住「转不动的死循环」的是**连续空转检测**（见 `agent.py`），不是这个天花板：
    #: 只要每一轮都在产出提案或读到东西，就一直往下走；连着几轮一次成功的工具调用都没有
    #: 才停手。这里只是最后那道防线，防止极端情况下无限烧 token。
    director_max_rounds: int = 150
    #: 长任务里每一轮发给模型的对话最多多少字符（`ai/director/context.py` 的预算）。
    #: 超了就把最旧的几轮折成一份进度摘要，最近两轮原样保留——上百轮的拆解不会因为
    #: 对话越攒越长而撞上模型的上下文上限。字符只是 token 的粗略替身；模型端仍然报超长时
    #: 循环会自动减半再试，所以这个数配大了不会让任务断掉，只会多花一次被拒的请求。
    #: 本机小上下文模型（8K / 16K）把它调小，省得每趟都先撞一次墙。
    director_context_chars: int = 64000

    # --- 系统提示词：空字符串表示「用内置默认」（内置文本在 app/ai/prompts.py）---
    # 「AI 拆出来的场景不够好」多半是这段话不够好，所以它必须可改。
    # 但 JSON 输出形状由代码始终追加，不受这两个字段影响。
    prompt_breakdown: str = ""
    prompt_director: str = ""
    #: 「照着这张素材写一句描述」用的那段话（`ai/prompts.py::describe`）。
    #: 形状契约（一段中文、只写看得见的事实、不要 JSON）由代码始终追加。
    prompt_describe: str = ""

    log_level: str = "INFO"
    dev_cors: bool = True  # 开发期允许 Vite dev server 跨源


settings = Settings()
settings.runtime_dir.mkdir(parents=True, exist_ok=True)
