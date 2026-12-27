"""Tela 适配器：把镜头交给一个**外部运行的** `tela serve`（MiniMax H3 专用原生推理引擎）。

与另外三条路的区别只有一句话：**它不需要工作流**。tela 自己就实现了 H3 的整条管线
（参考图 / 参考视频 / 参考音频、首尾帧、LoRA、采样器、稀疏注意力），所以这里只交「意图」：
正向 prompt + 参考素材 + 首末帧 + 时长 + seed，外加这一种镜头用的那份**配方**
（`generation/tela/recipes.py`：主模型 + 采样选项；入队时由工程路由解析并冻结，见 `service()`）。

**只连外部地址**（定下来的口径）：起停 tela、选显存预算、带哪几个 LoRA，都写在 tela 自己的
启动命令里——「Tela 引擎」页会照配方与模型视图把那条命令拼好。地址缺了在入队那道门槛就报
（`service()` 回的 issue），不会排进队列再失败。

下面这些都是**对着真的 tela 0.5.18 跑出来、并对过它的源码**的事实，不是猜的：

  · 素材一律以 **data URI** 放在请求体里：tela 在 HTTP 上拒收本地路径
    （`local file paths are not allowed over HTTP`），一次请求最多 64 MiB；
  · `refs` 里图片依次是 `<Picture 1..N>`，视频是 `<Video k>`，音频是 `<Audio j>`；
  · **首末帧排在参考图之后**：`first_frame` 是 `<Picture N+1>`、`last_frame` 紧跟其后
    （`models/h3/codecs.cpp::encode_prompt`）。这与 ComfyUI 官方 `MiniMaxH3ImageToVideo`
    节点「首帧是 `<Picture 1>`」的口径**相反**，所以图册在这里另排一遍——照 ComfyUI 那套编号
    会让提示词里的 `<Picture n>` 指错人；
  · `seconds` 会被向上对齐到 H3 的帧网格（17k+5 帧，24 fps）：要 1 秒给 39 帧；
  · LoRA 不能按请求换（`option 'lora' is not allowed over HTTP`），认不得的字段直接 400；
  · 上限按 H3 那组数（9 张图 / 3 段视频 / 3 段音频），多出来的**只降级不失败**，
    少喂了哪几个写进 `req.notes`。
"""

from __future__ import annotations

import base64
import math
import mimetypes
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.generation import renderers
from app.generation.providers import base
from app.generation.providers.base import (
    MEDIA,
    MEDIA_LABEL,
    RefAsset,
    RefCapacity,
    ServiceBinding,
    TaskState,
    VideoRequest,
    refs_by_media,
)
from app.generation.tela import client, recipes

log = get_logger("provider.tela")

#: H3 一次能收的参考素材（ComfyUI 核心节点 `MiniMaxH3ReferenceToVideo` 的 Autogrow 上限）。
LIMITS: dict[str, int] = {"image": 9, "video": 3, "audio": 3}

#: tela 一次请求体的上限（MiB）。素材是 base64 编码进请求里的，超了它会回 413。
MAX_BODY_MB = 64

#: 没在配方里指定时的像素预算（百万像素）。与 tela 自己的默认值（`--size 0.92mp`）一致。
DEFAULT_MEGAPIXELS = 0.92

#: tela 的任务状态 → 本工具的四个状态字。
_STATUS = {
    "queued": "queued",
    "in_progress": "running",
    "completed": "done",
    "failed": "failed",
    "cancelled": "failed",
}
_DETAIL = {
    "queued": "已提交给 Tela，排队中",
    "running": "Tela 正在出片",
    "done": "已出片",
    "failed": "任务失败",
}

#: 二次处理在这条路上还没有：tela 的局部重绘（`--canvas` / `--denoise`）以后再接。
WAY_OUT_REFINE = (
    "把这个工程的调用方式改成「ComfyUI 预设」，再在设置页的「二次处理」里选一份标了"
    " AIVS_SOURCE_VIDEO 的图",
    "或改成「通用 REST API」：那份合同里本来就有 source_video 这一项",
)


def binding_of(role: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """这一种镜头在 tela 上用什么：选中的配方解析成模型名 + 采样选项。**只读设置，不出网。**

    `role` 是预设那条路就有的两个角色（`r2v` 普通镜头 / `flf` 衔接与转场），口径同
    `services/route.py::preset_role`。回 (绑定, 问题)：选了一份已经不在的配方是一条四要素问题，
    入队那道门槛会把它抛出来——悄悄退回「不用配方」等于换了一种出片方式却不说。

    `loras` / `startup` 也进绑定：它们**不会随请求发出去**（tela 在 HTTP 上拒收），留档只为
    事后翻得到「这一版是按哪份配方出的、它要求启动时带什么」。
    """
    role = "flf" if role == "flf" else "r2v"
    name = str((settings.tela_flf_recipe if role == "flf" else settings.tela_r2v_recipe) or "")
    name = name.strip()
    if not name:
        return (
            {
                "role": role,
                "recipe": "",
                "label": "",
                "model": recipes.default_model(),
                "options": [],
                "loras": recipes.default_loras(),
            },
            [],
        )
    recipe = recipes.find(name)
    if recipe is None:
        empty = {"role": role, "recipe": name, "label": name, "model": "", "options": []}
        return empty, [recipes.missing_error(name, role).to_dict()]
    return (
        {
            "role": role,
            "recipe": recipe.name,
            "label": recipe.label,
            #: 配方自己写了主模型 / LoRA 才用它的，否则跟随「Tela 引擎」页上选的那一份。
            "model": recipes.model_of(recipe),
            "options": list(recipe.options),
            "loras": recipes.loras_of(recipe),
            "startup": list(recipe.startup),
        },
        [],
    )


def size_of(binding: dict[str, Any], options: list[str]) -> tuple[str | None, list[str]]:
    """按工程画幅算一个 tela 认的 `宽x高`（两边都是 32 的倍数），并回要发出去的选项。

    tela 不给尺寸时按它自己的默认画幅出（横屏），竖屏工程出来就是被裁过的画面。工程的宽高比
    由路由层放进 `binding["canvas"]`；像素预算取配方里的 `megapixels=`，没有就用 tela 的默认值。
    配方里明说了 `size=` / `width=` / `height=` 时原样交给 tela，这里不插手。
    """
    keys = {o.partition("=")[0].strip().lower().replace("_", "-") for o in options}
    if keys & {"size", "width", "height"}:
        return None, options
    canvas = binding.get("canvas") or {}
    try:
        width, height = int(canvas.get("width") or 0), int(canvas.get("height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    if width <= 0 or height <= 0:
        return None, options
    megapixels = DEFAULT_MEGAPIXELS
    rest: list[str] = []
    for option in options:
        key, _, value = option.partition("=")
        if key.strip().lower() == "megapixels":
            try:
                megapixels = max(0.05, float(value))
            except ValueError:
                rest.append(option)
            continue
        rest.append(option)
    area = megapixels * 1_000_000
    ratio = width / height
    out_w = max(32, round(math.sqrt(area * ratio) / 32) * 32)
    out_h = max(32, round(math.sqrt(area / ratio) / 32) * 32)
    return f"{out_w}x{out_h}", rest


def _data_uri(path: Path) -> str:
    if not path.is_file():
        raise AppError(
            ErrorCode.MISSING_ASSET,
            "参考素材不在磁盘上",
            f"{path} 找不到。",
            ["确认该资产文件还在工程目录里", "或重新挑一个参考素材"],
            {"path": path.as_posix()},
        )
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _book_of(req: VideoRequest, refs: list[RefAsset]) -> base.PictureBook:
    """这一次的图册：**参考图 → 首帧 → 末帧**（tela 的编号顺序，见模块开头）。"""
    seeds: dict[str, base.Picture] = {}
    for index, ref in enumerate(refs):
        seeds[f"ref_{index}"] = base.Picture(
            role=ref.kind if ref.kind in base.FRAME_ROLES else "reference",
            kind=ref.kind,
            media=ref.media,
            name=ref.who,
            desc=ref.desc,
            asset_id=ref.asset_id,
        )
    for role, path in (("first_frame", req.first_frame), ("last_frame", req.last_frame)):
        if path is not None:
            seeds[role] = base.frame_seed(role, path.name)
    return base.picture_book(
        seeds,
        list(seeds),
        order_source="contract",
        others=[r for r in refs if r.media != "image"],
    )


def _too_big(size: int) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        "这个镜头要送给 Tela 的素材太大了",
        f"参考素材编码之后约 {size / 1024 / 1024:.0f} MiB，tela 一次请求最多收 {MAX_BODY_MB} MiB。",
        [
            "参考视频 / 音频是整段送过去的：把它们裁短或压小",
            "或减少这个镜头的参考素材",
            "或启动 tela 时加 --max-body-mb 调大上限（新版本才有这个参数）",
        ],
    )


class TelaVideoProvider:
    name = "tela"

    def __init__(self, base_url: str | None = None, api_key: str | None = None) -> None:
        self._base_url = base_url
        self._api_key = api_key

    def _cfg(self) -> client.TelaConfig:
        return client.config(self._base_url, self._api_key)

    # --- 路由要问的两件事 ---

    def ref_capacity(self) -> RefCapacity:
        return RefCapacity(
            LIMITS["image"],
            "Tela",
            f"Tela 按 MiniMax H3 的参考上限收素材：参考图 {LIMITS['image']} 张、参考视频 "
            f"{LIMITS['video']} 段、参考音频 {LIMITS['audio']} 段（与 ComfyUI 核心节点同一组数）。",
            video=LIMITS["video"],
            audio=LIMITS["audio"],
        )

    def service(self, role: str) -> ServiceBinding:
        """这条路绑的是什么：一个地址 + 这一种镜头用的配方。**只读、绝不抛。**"""
        cfg = self._cfg()
        binding, issues = binding_of(role)
        if not cfg.base_url:
            issues = [client.missing_base_error().to_dict(), *issues]
        return ServiceBinding(cfg.base_url, binding, issues)

    # --- 四件事 ---

    async def probe(self) -> dict[str, Any]:
        cfg = client.require(self._cfg())
        info = await client.health(cfg)
        summary = client.summarize_health(info)
        state = "就绪" if summary["ready"] else "还在加载权重"
        parts = [f"Tela {summary['version']}".strip(), summary["gpu"], state]
        return {
            "ok": True,
            "target": cfg.base_url,
            "detail": f"Tela 已连接（{' · '.join(p for p in parts if p)}）",
            "raw": info,
        }

    async def submit(self, req: VideoRequest, *, client_id: str) -> str:
        cfg = client.require(self._cfg())
        if req.mode == "refine":
            raise AppError(
                ErrorCode.MISSING_CAPABILITY,
                "Tela 这条路暂时做不了二次处理",
                "二次处理要把已经出好的那一段再过一遍，Tela 适配器还没有接这一种请求。",
                list(WAY_OUT_REFINE),
            )
        binding = dict(req.extra.get("binding") or {})
        if "options" not in binding:
            #: 这次改造之前入队的任务、或直接拿适配器用的调用方：按现在的设置现解析一份。
            binding = {**binding_of("flf" if req.mode == "flf" else "r2v")[0], **binding}
        groups = refs_by_media(req.refs)
        sent: list[RefAsset] = []
        for media in MEDIA:
            items = groups.get(media, [])
            keep = items[: LIMITS[media]]
            dropped = items[len(keep) :]
            if dropped:
                req.notes.append(
                    f"Tela 一次最多收 {LIMITS[media]} 个{MEDIA_LABEL[media]}，"
                    f"账单里这几个没喂进去：{'、'.join(r.who for r in dropped)}。"
                )
            sent += keep
        book = _book_of(req, sent)
        body: dict[str, Any] = {}

        def write(text: str) -> bool:
            body["prompt"] = text
            return True

        renderers.retell(req, book, "Tela", write)
        body["prompt"] = req.sent_prompt or req.prompt
        body["seconds"] = round(max(0.2, min(120.0, float(req.duration or 4.0))), 3)
        if req.negative.strip():
            body["prompt_neg"] = req.negative
        if req.seed is not None:
            body["seed"] = int(req.seed)
        if binding.get("model"):
            body["model"] = str(binding["model"])
        size, options = size_of(binding, [str(o) for o in binding.get("options") or []])
        if size:
            body["size"] = size
        if options:
            body["options"] = options
        if req.first_frame is not None:
            body["first_frame"] = _data_uri(req.first_frame)
        if req.last_frame is not None:
            body["last_frame"] = _data_uri(req.last_frame)
        if sent:
            body["refs"] = [_data_uri(r.path) for r in sent]
        payload = sum(
            len(v) if isinstance(v, str) else sum(len(x) for x in v)
            for k, v in body.items()
            if k in ("first_frame", "last_frame", "refs")
        )
        if payload > (MAX_BODY_MB - 1) * 1024 * 1024:
            raise _too_big(payload)
        data = await client.create_video(cfg, body)
        task_id = str(data.get("id") or "")
        if not task_id:
            raise AppError(
                ErrorCode.WORKFLOW_ERROR,
                "Tela 没有返回任务 id",
                f"POST {cfg.base_url}/v1/videos 的响应里没有 id：{str(data)[:400]}",
                ["确认 tela 的版本支持 /v1/videos（0.5 及以上）"],
            )
        #: tela 回的是它**真正要用的**模型与画幅。写进降级说明一起冻结：「这一版到底是哪个
        #: 模型出的」只有这里答得了——`/health` 不报当前模型。帧数不记：这一刻回的还是对齐到
        #: 帧网格之前的数（实测要 24 帧、成片 39 帧），记下来就是一个错的数字。
        used = [str(data.get("model") or ""), str(data.get("size") or "")]
        recipe = f"配方「{binding['label']}」" if binding.get("label") else "没有用配方"
        req.notes.append(f"Tela 这一版：{' · '.join(x for x in used if x)}（{recipe}）。")
        log.info(
            "provider.submitted",
            provider=self.name,
            task_id=task_id,
            mode=req.mode,
            refs=len(sent),
            model=data.get("model") or "",
            recipe=binding.get("recipe") or "",
        )
        return task_id

    async def poll(self, task_id: str) -> TaskState:
        data = await client.video(client.require(self._cfg()), task_id)
        raw = str(data.get("status") or "").strip().lower()
        status = _STATUS.get(raw)
        if status is None:
            raise AppError(
                ErrorCode.WORKFLOW_ERROR,
                "Tela 返回了不认识的状态",
                f"status={data.get('status')!r}，这里只认 {'、'.join(_STATUS)}。",
                ["确认 tela 的版本支持 /v1/videos（0.5 及以上）"],
                {"task_id": task_id},
            )
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        detail = str(error.get("message") or "")
        if raw == "cancelled":
            detail = detail or "这个任务在 Tela 那边被取消了。"
        if status == "failed" and not detail:
            detail = "Tela 报告任务失败，但没有给出原因。"
        try:
            progress = float(data.get("progress") or 0.0) / 100.0
        except (TypeError, ValueError):
            progress = 0.0
        if status in ("done", "failed"):
            progress = 1.0
        return TaskState(status, max(0.0, min(1.0, progress)), detail or _DETAIL[status], raw=data)

    async def fetch(self, task_id: str) -> tuple[str, bytes]:
        cfg = client.require(self._cfg())
        name, data = await client.content(cfg, task_id)
        await client.delete_video(cfg, task_id)
        return name, data
