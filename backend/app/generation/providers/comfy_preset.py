"""ComfyUI 预设适配器（默认，核心路径）。

与旧的 Workflow 绑定路径的区别只有一处，但很关键：**我们不维护图**。
预设里已经按标题标好了入口（见 `presets.py`），这里做五件事：

  1. 把首/末帧与参考素材上传到 ComfyUI 的 input 目录（文件在我们这边，ComfyUI 只认它自己的文件名）；
  2. 按标题把首帧 / 末帧 / 参考素材 / prompt / 负向 / 时长 / 种子填进去；
  3. **把这一次没有值的媒体入口连节点一起摘掉**（`_detach_idle`）——标了标题却没填，
     图里留着的是存图时挂着的示例文件，不摘就等于把一张不相干的图真喂进模型；
  4. 提交，拿 prompt_id 当 task_id（被摘掉的那一格在图里是**必填**的时候，
     `ComfyTasks._submit_graph` 会把它接回这一次真在喂的入口再提交一次，不让「跳过多余的
     参考图」变成一个 400）；
  5. 轮询 history，取最后一个产物。

图里的 lora、加速节点、采样器我们不看也不校验——那是模型端的事。摘节点只跟着连线走；
清理结束后，对已知的图片数组节点压紧输入编号（`app/generation/comfy/graph.py::detach`）。

参考素材（`AIVS_REF_*` / `AIVS_REF_VIDEO_*` / `AIVS_REF_AUDIO_*`）与首尾帧分开处理，
**按媒体各填各的槽位**（图片、视频、音频接的节点根本不是一类），且**槽位不够不是失败**：
图里只标了 3 个图片槽、账单给了 5 张，就填前 3 张并把这件事写进 `req.notes` 冻结进版本——
降级要说出来，但不该让整个任务跑不了。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.generation.comfy.graph import Detached, detach, feed_order
from app.generation.providers import base, presets
from app.generation.providers.base import VideoRequest
from app.generation.providers.comfy_base import ComfyTasks

log = get_logger("provider.comfy_preset")


@dataclass
class _Fed:
    """这一次真喂进去了什么。`_refs()` 的回值——三样东西一起回，别拆成三个返回值。

    · `values`：入口 → 填进图里的那个文件名（ComfyUI 只认它自己 input 目录里的名字）；
    · `pics`：入口 → 图册种子（这张图是谁）。**键的顺序就是入口名的约定顺序**
      （首帧、末帧、`AIVS_REF_1`…），实际编号由接线实测的那一串定（`_book_of`）；
    · `others`：编不进 `<Picture n>` 的那些（参考视频 / 参考音频）——模型收到的那一串
      `<Picture n>` 说的是图，把一段 `.mp4` 编进去只会让后面所有序号都指错人。
    """

    values: dict[str, Any] = field(default_factory=dict)
    pics: dict[str, base.Picture] = field(default_factory=dict)
    others: list[base.RefAsset] = field(default_factory=list)


#: 首尾帧那一张的图册种子。**造它的地方只有 `base.frame_seed()` 一处**（措辞见
#: `base.FRAME_LABEL`）：三条路的入口名各不相同（这里是 `AIVS_FIRST_FRAME`，绑定那条是
#: `first_frame`），但落到图册上的那两个名字必须是同一个字——它会进 `params.pictures`
#: 与界面上那张对号表，两处写成不同的话会让人以为是两回事。
_frame_pic = base.frame_seed


def _book_of(
    graph: dict[str, Any],
    points: dict[str, dict[str, str]],
    fed: _Fed,
) -> base.PictureBook:
    """按**这份图的接线**给这一次喂进去的图编号。`AIVS_REF_n` 里那个 n 只是入口名。

    两个时机不能换：

      · 在 `_detach_idle` **之后**数——这一次没喂的槽位已经从图里摘掉了，不该占一个号；
      · 在提交**之前**数——`ComfyTasks._submit_graph` 只在 ComfyUI 拒收时才会
        `reconnect()` 改接线，那条重试路径接回去的是本次已经在喂的同一个文件，
        图册按文件去重，所以编号不会因此多出一张。
    """
    entries = {marker: points[marker]["node_id"] for marker in fed.pics if marker in points}
    order = feed_order(graph, entries)
    return base.picture_book(fed.pics, order.order, order_source=order.source, others=fed.others)


def _numbered_sources(node: dict[str, Any], prefix: str) -> list[str]:
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return []
    numbered = sorted(
        (int(key[len(prefix) :]), value)
        for key, value in inputs.items()
        if key.startswith(prefix) and key[len(prefix) :].isdigit()
    )
    return [str(value[0]) for _, value in numbered if isinstance(value, list) and len(value) == 2]


def _align_llm_pictures(
    graph: dict[str, Any],
    points: dict[str, dict[str, str]],
    fed: _Fed,
    book: base.PictureBook,
    name: str,
) -> None:
    """让接图片批次的 LLM 系统提示词使用本次视频节点的实际 Picture 编号。"""
    video_nodes = [
        node for node in graph.values() if node.get("class_type") == "MiniMaxH3ReferenceToVideo"
    ]
    if not video_nodes:
        return
    video_sources = _numbered_sources(video_nodes[0], "ref_images.ref_image_")
    by_node = {
        points[marker]["node_id"]: pic for marker, pic in fed.pics.items() if marker in points
    }
    for llm_id, llm in graph.items():
        if llm.get("class_type") != "llama_cpp_instruct_adv":
            continue
        inputs = llm.get("inputs")
        if not isinstance(inputs, dict) or inputs.get("inference_mode") != "images":
            continue
        link = inputs.get("images")
        if not isinstance(link, list) or len(link) != 2:
            continue
        source = graph.get(str(link[0]), {})
        if source.get("class_type") == "PreviewImage":
            preview_link = source.get("inputs", {}).get("images")
            source = graph.get(str(preview_link[0]), {}) if isinstance(preview_link, list) else {}
        if source.get("class_type") != "BatchImagesNode":
            continue
        llm_sources = _numbered_sources(source, "images.image")
        ordered_files = [by_node[node_id].file for node_id in video_sources if node_id in by_node]
        if (
            llm_sources != video_sources
            or len(ordered_files) != len(video_sources)
            or ordered_files != [pic.file for pic in book.items]
        ):
            raise AppError(
                ErrorCode.INVALID_WORKFLOW,
                "LLM 与视频的图片编号不一致",
                f"预设 {name} 中 LLM 节点 {llm_id} 收到的图片顺序，与视频节点的"
                "参考图顺序或本次 <Picture N> 图册不一致。",
                [
                    "在 ComfyUI 中让图片合批节点与视频参考图节点按同一顺序连接相同图片",
                    "同一张图不要占两个编号；修改后重新导出并导入预设",
                ],
                {"llm_sources": llm_sources, "video_sources": video_sources},
            )
        mapping = "\n".join(
            f"<Picture {pic.index}> = image {pic.index} in the input batch = {pic.name or pic.entry}"
            for pic in book.items
        )
        inputs["system_prompt"] = (
            str(inputs.get("system_prompt") or "")
            + "\n\n[Actual image mapping for this request]\n"
            + "The input is an ordered batch of separate images, not a labeled contact sheet. "
            + "The image positions below are authoritative for both this LLM and the video generator. "
            + "Ignore earlier instructions about contact-sheet panels or visible labels. "
            + "Use only these <Picture N> numbers; do not infer numbers from image content.\n"
            + mapping
        )


def _idle_summary(idle: list[str]) -> str:
    """把「这一次没用到哪些入口」说成一句人话：参考素材按族数个数，其余点名。

    标了 9 个参考图槽位、这一版只用掉两三个是常态，逐个点名会把 note 刷成一长串序号，
    真正要紧的那句（示例文件没有喂进去）反而被埋掉。
    """
    parts = [
        presets.MARKER_LABEL.get(marker, marker)
        for marker in idle
        if not any(marker in group for group in presets.REF_MARKERS_BY_MEDIA.values())
    ]
    for media, group in presets.REF_MARKERS_BY_MEDIA.items():
        hit = [marker for marker in idle if marker in group]
        if hit:
            parts.append(f"{len(hit)} 个{presets.MEDIA_LABEL.get(media, '参考素材')}槽位")
    return "、".join(parts)


def _detach_idle(
    graph: dict[str, Any],
    name: str,
    points: dict[str, dict[str, str]],
    idle: list[str],
    req: VideoRequest | base.ImageRequest,
) -> Detached:
    """把这一次没有值的**媒体**入口从提交的那份图里摘掉，并把摘了什么写进 `req.notes`。

    这是「多标几个入口不该有代价」这件事的落点，理由整段写在
    `app/generation/comfy/graph.py::detach()` 上：图里那一格存的是在 ComfyUI 里存图时挂着的
    示例文件，留着就等于把一张不相干的图真喂进模型（画面往它上面收敛，而队列里一条错误都没有）。

    只摘媒体入口。标量入口（种子 / 时长 / 宽高）没给值时保持图里原来的值——那是用户有意
    存进去的默认参数。这条分界只有一张表：`presets.MEDIA_MARKERS`。

    回的 `Detached` 里除了「摘了谁」还有「切断了哪些还留着的输入」，提交那一步要用它
    （`ComfyTasks._submit_graph`：被切的那一格是必填的话，接回本次真在喂的入口再提交一次）。
    """
    if not idle:
        return Detached()
    removed = detach(
        graph,
        [points[marker]["node_id"] for marker in idle],
        #: 这一次真填了值的那些入口节点绝不能被连带摘掉——最坏也只是少一个输入键，
        #: 而不是把这次真正要跑的那条链摘断。
        keep=[spot["node_id"] for marker, spot in points.items() if marker not in idle],
    )
    cascade = len(removed.nodes) - len(idle)
    req.notes.append(
        f"预设 {name} 这一版没有用到这几个入口：{_idle_summary(idle)}。"
        f"它们已经从提交的那份图里摘掉"
        + (f"（连带 {cascade} 个只为它们服务的中间节点）" if cascade > 0 else "")
        + "——图里挂在这些节点上的示例文件一个都没有送进 ComfyUI。"
    )
    log.info(
        "provider.entries_detached",
        preset=name,
        idle=len(idle),
        removed=len(removed.nodes),
        cuts=len(removed.cuts),
        markers=idle,
    )
    return removed


def _filled_media(
    points: dict[str, dict[str, str]], values: dict[str, Any], idle: list[str]
) -> list[str]:
    """这一次真填了素材的那几个媒体入口的节点 id，**参考素材排在前面**。

    它是「被切断的那一格接回到哪儿」的候选清单（`ComfyTasks._submit_graph` →
    `graph.reconnect`）。**顺序即优先**：被切的那一格几乎总是某个 `AIVS_REF_n`，接到另一个
    参考素材上最贴近原意；接到首帧上（图里只有首帧一个媒体入口时）也比整个任务失败好，
    但要排在后面。
    """
    filled = [
        marker
        for marker in points
        if marker in presets.MEDIA_MARKERS
        and marker not in idle
        and values.get(marker) not in (None, "")
    ]
    refs = {marker for group in presets.REF_MARKERS_BY_MEDIA.values() for marker in group}
    filled.sort(key=lambda marker: (marker not in refs, marker))
    return list(dict.fromkeys(points[marker]["node_id"] for marker in filled))


def _role_of(mode: str) -> str:
    """这一次要的是哪一份**应用级默认预设**（`presets.app_default` 的两级里那一级）。

    适配层只认 `VideoRequest.mode`（`i2v` / `flf` / `refine`）——「能力」是路由层的词汇，
    这里不认识它（硬约束 1 的方向：业务层的名字不下沉，路由层的名字也不上浮）。
    `refine` 的那份图由 `services/refine.py::preset_of` 解析好放进 `extra["preset"]`，
    所以这里只需分出首尾帧与其余两种。
    """
    return "flf" if mode == "flf" else "r2v"


def _preset_note(role: str, name: str, row: dict[str, Any] | None) -> str:
    """一句「这一格默认能不能用」。**不可用要点名缺哪个入口**，只说「不可用」等于让用户猜。

    判定一律读 `presets.listing()` 里那几个 `*_ready`（与设置页那份预设清单、
    `route.preset_ready()` 同一份），这里只负责把它说成一句话。
    """
    label = presets.ROLE_LABEL.get(role, role)
    if row is None:
        return f"{label} {name} 读不到"
    if row.get(f"{role}_ready"):
        return f"{label} {name} 就绪"
    #: 整份图连「至少能做一件事」都不成立（文件坏了、一个入口都填不进去）时，`listing()` 已经把
    #: 原因写成 `impact` 了——这时按「缺哪个标题」去说会指错方向：真正的问题是这份图读不出来，
    #: 而不是少标了一个 `AIVS_PROMPT`，照那句去改的人会在一份坏文件上白折腾一轮。
    if not row.get("ready") and row.get("impact"):
        return f"{label} {name} 不可用：{row['impact']}"
    missing = [m for m in presets.ROLE_REQUIRED[role] if m not in (row.get("found") or [])]
    if missing:
        return f"{label} {name} 缺 {'、'.join(missing)}"
    if row.get("declares_image"):
        return f"{label} {name} 标了 {presets.DECLARE_IMAGE}（那是出图那份图）"
    return f"{label} {name} 不可用"


class ComfyPresetProvider(ComfyTasks):
    """按 `AIVS_*` 标题填参数。上传 / 轮询 / 取回那半条链在 `ComfyTasks` 里。"""

    name = "comfy_preset"

    # --- 探测 ---

    def ref_capacity(self) -> base.RefCapacity:
        """能收几个参考素材 = 默认预设里标了几个 `AIVS_REF_*` / `_VIDEO_` / `_AUDIO_`。

        看的是**应用级那份默认预设**（`presets.app_default`：按角色那一格 → 共用那一格），
        也就是「按当前应用级设置会怎样」这一问的答案；这里没有能力上下文，所以按普通镜头
        那个角色（`r2v`）数——**工程 + 能力**那一问（这个工程的首尾帧镜头到底数哪一份预设）由
        `services/route.py::capacity()` 回答：它先把路由与预设解析出来，再拿解析后的那个
        名字问 `presets.capacity_of()`——也就是下面这同一段话，两处不各写一遍。
        """
        return presets.capacity_of(presets.app_default("r2v") or "")

    async def probe(self) -> dict[str, Any]:
        ping = await self._client.ping()
        if not ping["online"]:
            raise AppError(
                ErrorCode.COMFY_OFFLINE,
                "ComfyUI 未连接",
                ping["detail"],
                [
                    "启动 ComfyUI 后重试",
                    f"确认地址正确（当前 {self._client.base_url}）",
                    "只做手动整理与时间线编辑时可以忽略",
                ],
            )
        rows = presets.listing()
        by_name = {str(row["name"]): row for row in rows}
        # **应用级默认有两格**（R2V / 首尾帧，各自留空退回共用那份），所以「配没配好」这一问
        # 也要按角色答。以前这里只读共用那一格，于是只按角色配了默认、共用那格留空的机器上，
        # 「测试连接」会说「还没有选默认预设」——事实是配了，那是谎报（硬约束 4）。
        chosen = {role: presets.app_default(role) for role in presets.PRESET_ROLES}
        gone = sorted({name for name in chosen.values() if name and name not in by_name})
        if gone:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "选中的预设不存在",
                f"应用级默认预设里指到了 {'、'.join(gone)}，但预设目录里没有它。",
                [
                    "在「预设 Workflow」页重新上传这份预设",
                    "或在那一页的「默认预设」里给「普通镜头」/「衔接与转场」改选一份",
                ],
                {"available": [str(row["name"]) for row in rows], "missing": gone},
            )
        r2v, flf = chosen["r2v"], chosen["flf"]
        r2v_row, flf_row = by_name.get(r2v or ""), by_name.get(flf or "")
        notes = [
            _preset_note(role, name, by_name.get(name)) for role, name in chosen.items() if name
        ]
        # 两个角色跟的是同一份图（只有一份图的人是这一种）且两件事都能干：一句话说完，
        # 不必把同一个名字念两遍。
        if r2v and r2v == flf and r2v_row and r2v_row.get("r2v_ready") and r2v_row.get("flf_ready"):
            notes = [f"预设 {r2v} 就绪（R2V / 首尾帧共用这一份）"]
        return {
            "ok": True,
            "target": self._client.base_url,
            #: `preset` / `preset_ready` 说的是**普通镜头那一格**（绝大多数任务走它），
            #: 首尾帧那一格另外给——两格折成一个 bool 的话，「首尾帧那份图不能用」就没了。
            "preset": r2v or None,
            "preset_ready": bool(r2v_row and r2v_row.get("r2v_ready")),
            "preset_flf": flf or None,
            "preset_flf_ready": bool(flf_row and flf_row.get("flf_ready")),
            "preset_count": len(rows),
            "detail": (
                f"ComfyUI 已连接 · {' · '.join(notes)}"
                if notes
                else f"ComfyUI 已连接 · 共 {len(rows)} 份预设，还没有选默认预设——生成时必须指定一份"
            ),
        }

    # --- 生成 ---

    async def submit(self, req: VideoRequest, *, client_id: str) -> str:
        # 正常路径上这个名字是**入队时解析并冻结**的那一份（`params["preset"]` →
        # `extra["preset"]`，见 `services/route.py::preset_name_of`）。兜底那一级也走
        # `presets.app_default(角色)` 而不是共用那一格：只按角色配了默认的机器上，
        # 直接调适配层（测试 / 老任务）不该在「配了但共用格是空的」时报「还没有选预设」。
        role = _role_of(req.mode)
        name = str(req.extra.get("preset") or presets.app_default(role) or "")
        if not name:
            raise AppError(
                ErrorCode.MISSING_CAPABILITY,
                "还没有选生成预设",
                "comfy_preset 方式需要一份模型端的图（API 格式）作为预设。",
                [
                    f"到「预设 Workflow」页上传一份图，在「默认预设」的"
                    f"「{presets.ROLE_ACTION[role]}」那一行选它"
                    "（「衔接与转场」留空时沿用「普通镜头」那一份）",
                    "或把调用方式改成 http_api",
                ],
            )
        graph = copy.deepcopy(presets.load(name))
        points = presets.entry_points(graph)
        values: dict[str, Any] = {
            "AIVS_PROMPT": req.prompt,
            "AIVS_NEGATIVE": req.negative,
            "AIVS_DURATION": req.duration,
            "AIVS_SEED": req.seed,
        }
        # 首帧**没有槽位就降级成参考图 1**（`_refs` 里插队）：出正片的 R2V 图往往只有
        # AIVS_REF_*，为此拒绝生成等于把这类模型整个挡在外面。
        pics: dict[str, base.Picture] = {}
        if req.first_frame is not None and "AIVS_FIRST_FRAME" in points:
            values["AIVS_FIRST_FRAME"] = await self._upload(req.first_frame)
            pics["AIVS_FIRST_FRAME"] = _frame_pic("first_frame", values["AIVS_FIRST_FRAME"])
        # 末帧相反，要的是**严格首尾帧**，图里没这个入口就只能换一份预设——这条不降级：
        # 悄悄丢掉末帧的话，补出来的转场接不上下一镜，而界面上会显示「已生成」。
        if req.last_frame is not None:
            if "AIVS_LAST_FRAME" not in points:
                raise AppError(
                    ErrorCode.INVALID_WORKFLOW,
                    "这份预设不支持首尾帧",
                    f"预设 {name} 里没有标题为 AIVS_LAST_FRAME 的节点，无法接收末帧。",
                    [
                        "换一份支持首尾帧的预设（转场与单线程续接都要用它）",
                        *presets.HOW_TO,
                    ],
                    {"preset": name, "found": sorted(points)},
                )
            values["AIVS_LAST_FRAME"] = await self._upload(req.last_frame)
            pics["AIVS_LAST_FRAME"] = _frame_pic("last_frame", values["AIVS_LAST_FRAME"])
        # 二次处理的源视频同样**不降级**：图里没有 AIVS_SOURCE_VIDEO 就说明它不是一份
        # 处理图。悄悄跳过的话，超分任务会变成「凭提示词重出一段」，而版本轨上写着
        # 「从 v1 超分而来」——血缘就是假的了。
        if req.source_video is not None:
            if "AIVS_SOURCE_VIDEO" in points:
                values["AIVS_SOURCE_VIDEO"] = await self._upload(req.source_video)
            elif req.mode == "refine":
                raise AppError(
                    ErrorCode.INVALID_WORKFLOW,
                    "这份预设不能做二次处理",
                    f"预设 {name} 里没有标题为 AIVS_SOURCE_VIDEO 的节点，"
                    "接不了「要处理的那一段视频」。",
                    [
                        "在 ComfyUI 里把接视频的那个节点（VHS_LoadVideoPath / LoadVideo）"
                        "标题改成 AIVS_SOURCE_VIDEO，重新上传预设",
                        "注意它和 AIVS_REF_VIDEO_n 不是一回事：源视频是「就处理这一段」",
                        "或在设置页把二次处理预设换成一份标了它的图",
                    ],
                    {"preset": name, "found": sorted(points)},
                )
        fed = await self._refs(req, name, points)
        values.update(fed.values)
        pics.update(fed.pics)
        fed.pics = pics
        idle: list[str] = []
        for marker, spot in points.items():
            value = values.get(marker)
            if value is None or value == "":
                #: 标量没给就保持图里原来的值（那是用户有意存进去的默认参数，
                #: 不要用空串把它冲掉）；**媒体不行**——图里那一格是存图时挂着的示例文件，
                #: 留着等于真喂一张不相干的图进去。收集起来，下面连节点一起摘掉。
                if marker in presets.MEDIA_MARKERS:
                    idle.append(marker)
                continue
            graph[spot["node_id"]]["inputs"][spot["field"]] = value
        removed = _detach_idle(graph, name, points, idle, req)
        book = _book_of(graph, points, fed)
        _align_llm_pictures(graph, points, fed, book, name)
        self._retell(req, graph, points, book, name)
        prompt_id = await self._submit_graph(
            graph,
            client_id=client_id,
            source=f"预设 {name}",
            detached=removed,
            #: 被切断的必填输入接回哪儿：这一次真填了素材的那几个入口（参考素材优先）。
            refill=_filled_media(points, values, idle),
            notes=req.notes,
        )
        self._used[prompt_id] = name
        log.info(
            "provider.submitted",
            preset=name,
            prompt_id=prompt_id,
            mode=req.mode,
            refs=len(req.refs),
            detached=len(removed.nodes),
        )
        return prompt_id

    def _retell(
        self,
        req: VideoRequest,
        graph: dict[str, Any],
        points: dict[str, dict[str, str]],
        book: base.PictureBook,
        name: str,
    ) -> None:
        """把正向 prompt 换成六段图册格式。**判断全在 `ComfyTasks._retold`**（两条路共用），
        这里只回答「这份预设的正向提示词落在哪个节点的哪个字段」。

        `AIVS_PROMPT` 是必需入口（入队那道门早就拦下了没有它的图），所以写不进去正常走不到；
        真到了那里也不假装重排过——回 False 让共用那层把 `sent_prompt` 留成原样。
        """

        def write(sent: str) -> bool:
            spot = points.get("AIVS_PROMPT")
            if spot is None or spot["node_id"] not in graph:
                return False
            graph[spot["node_id"]]["inputs"][spot["field"]] = sent
            return True

        self._retold(req, book, f"预设 {name}", write)

    async def _refs(self, req: VideoRequest, name: str, points: dict[str, dict[str, str]]) -> _Fed:
        """把账单里的参考素材按媒体、按序号填进 `AIVS_REF_*`，并记下每一格喂的是谁。

        五条取舍：
          · **按媒体分开填**：图片进 `AIVS_REF_n`、视频进 `AIVS_REF_VIDEO_n`、音频进
            `AIVS_REF_AUDIO_n`。混着数会把一段 `.mp4` 填进 LoadImage，ComfyUI 那边既不
            报错也出不了片——一个媒体的槽位不够只影响它自己那一组，别的照喂。
          · **槽位不够只降级，不失败**——图是模型端维护的，我们没资格因为它只标了 3 个槽位
            就拒绝生成；少喂的那几个写进 `req.notes`，跟着版本一起冻结，事后查得到。
          · **图里没有首帧入口时，首帧插到参考图 1**：分工是「首尾帧那类模型补转场，
            R2V 出正片」，而多参考图的 R2V 图常常没有 `AIVS_FIRST_FRAME`。这时把首帧
            当第一张参考图送进去，并写一条 note——绝不静默丢掉那一张。
          · **一个槽位都没有时也照样跑**，但要留一条 note：那种图只能靠首帧带形象，
            这正是「人物形象丢失」的现场，用户得看得见原因。
          · **顺序即语义**：账单已按优先级排好，每种媒体的 1 号槽放它那组里优先级最高的那个。
            但**「1 号槽」不等于「模型看到的第 1 张」**——真实喂入顺序按这份图的接线实测
            （`_book_of` → `comfy/graph.py::feed_order`），这里只负责把素材填进槽位并记下
            每一格是谁（`_Fed.pics`），编号的事一概不在这里定。
        """
        by_slots = presets.ref_slots_by_media(points)
        refs = list(req.refs)
        first_as_ref = req.first_frame is not None and "AIVS_FIRST_FRAME" not in points
        if first_as_ref and req.first_frame is not None:
            refs.insert(0, base.RefAsset(req.first_frame, "首帧", "first_frame", "image"))
        if not refs:
            return _Fed()
        fed = _Fed()
        for media, group in base.refs_by_media(refs).items():
            if not group:
                continue
            slots = by_slots.get(media) or []
            label = presets.MEDIA_LABEL.get(media, "参考素材")
            family = presets.MARKER_FAMILY.get(media, "AIVS_REF_*")
            if not slots:
                names = "、".join(r.who for r in group)
                if media == "image" and first_as_ref:
                    req.notes.append(
                        f"预设 {name} 既没有 AIVS_FIRST_FRAME 也没有 AIVS_REF_* 槽位，"
                        f"首帧与账单里 {len(group) - 1} 张参考图一张都没喂进去"
                        "——这一版只有提示词起作用。"
                    )
                else:
                    req.notes.append(
                        f"预设 {name} 里没有 {family} 槽位，账单里 {len(group)} 个{label}"
                        f"没有喂进去：{names}。"
                        + ("人物形象只能靠首帧带，这一版容易跑偏。" if media == "image" else "")
                    )
                log.info("provider.refs_unsupported", preset=name, media=media, refs=len(group))
                continue
            if media == "image" and first_as_ref:
                req.notes.append(
                    f"预设 {name} 没有 AIVS_FIRST_FRAME 槽位，首帧已当作参考图 1 送进去"
                    "（这份图做不了严格首尾帧，补转场请另选一份）。"
                )
            sent = group[: len(slots)]
            if len(group) > len(slots):
                dropped = "、".join(r.who for r in group[len(slots) :])
                req.notes.append(
                    f"预设 {name} 只有 {len(slots)} 个{label}槽位，"
                    f"账单里这几个没喂进去：{dropped}。"
                )
                log.info(
                    "provider.refs_truncated",
                    preset=name,
                    media=media,
                    slots=len(slots),
                    refs=len(group),
                )
            for marker, ref in zip(slots, sent, strict=False):
                file = await self._upload(ref.path)
                fed.values[marker] = file
                if media == "image":
                    fed.pics[marker] = base.Picture(
                        #: 首帧降级进 1 号槽的那一张照旧是「帧」而不是 subject——它说的是
                        #: 「画面从哪一格开始」，不是「谁出场」。`kind` 与角色名同字，
                        #: 分界表只有 `base.FRAME_ROLES` 一张。
                        role=ref.kind if ref.kind in base.FRAME_ROLES else "reference",
                        kind=ref.kind,
                        media=ref.media,
                        name=ref.who,
                        desc=ref.desc,
                        asset_id=ref.asset_id,
                        file=str(file),
                    )
                else:
                    #: 参考视频 / 参考音频编不进 `<Picture n>`，只能在 summary 里点一句它们是谁。
                    fed.others.append(ref)
        return fed
