"""Tela（`tela serve`）的 HTTP 客户端：本工具与 tela 之间**唯一的出网口子**。

tela 是 MiniMax H3 专用的原生推理引擎（Sfumato AI，BSL 1.1）。`tela serve` 常驻显存，
提供一套 OpenAI 兼容的接口，本工具只用到其中几条：

    GET    /health                  状态、版本、GPU、显存、队列
    GET    /v1/models               它在 diffusion_models/ 里认得的 checkpoint
    POST   /v1/videos               异步提交，回 {id, status: "queued"}
    GET    /v1/videos/{id}          status（queued / in_progress / completed / failed）、
                                    progress（0~100）、error
    GET    /v1/videos/{id}/content  成片 mp4
    DELETE /v1/videos/{id}          删掉它那边的临时文件

**只连外部地址**（定下来的口径）：这里不起进程、不管它用哪个 checkpoint 启动——那些写在 tela
自己的启动命令里。地址与密钥运行期从 `settings` 读（「Tela 引擎」页改了就生效），也可以由调用方
传一份**还没保存**的进来（「测试连接」要能先试再存，照 `providers/image.py::config` 的作风）。

错误一律归一成四要素（硬约束 4）：tela 回的是 OpenAI 形状 `{error: {message, type, code}}`，
这里按状态码与 `code` 翻成「去哪儿改什么」。**密钥只走请求头**，不进 URL、不进任何错误文案。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings
from app.core.errors import AppError, ErrorCode

#: 四要素里让用户去哪儿改，只说这一个名字（与前端 `features.ts` 里的标题一致）。
PAGE = "「Tela 引擎」页"

PROBE_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
POLL_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


@dataclass(frozen=True, slots=True)
class TelaConfig:
    base_url: str = ""
    api_key: str = ""


def config(base_url: str | None = None, api_key: str | None = None) -> TelaConfig:
    """当前设置 + 可选覆盖。覆盖只为「保存之前先试一下」，不会被写回任何地方。"""
    raw = settings.tela_base_url if base_url is None else base_url
    key = settings.tela_api_key if api_key is None else api_key
    return TelaConfig(base_url=str(raw or "").strip().rstrip("/"), api_key=str(key or "").strip())


def missing_base_error() -> AppError:
    """「还没有配置 Tela 的地址」——**这句话只有一份**（入队门槛、概览页、真出网那一刻共用）。"""
    return AppError(
        ErrorCode.MISSING_CAPABILITY,
        "还没有配置 Tela 的地址",
        "调用方式选了 Tela，但不知道 tela serve 跑在哪儿。本工具只连外部地址，不负责启动它。",
        [
            f"到{PAGE}填上地址（例如 http://127.0.0.1:8190）并点「测试连接」",
            f"还没启动 tela：在{PAGE}选好本地 tela 目录与模型视图，照「启动命令」在终端里跑一次",
            "或把这个工程的调用方式换回 ComfyUI 预设",
        ],
    )


def require(cfg: TelaConfig) -> TelaConfig:
    if not cfg.base_url:
        raise missing_base_error()
    return cfg


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    """唯一的 HTTP 出口，也是测试的接缝：换掉它就能把整条链关在机器里跑。"""
    return httpx.AsyncClient(timeout=timeout)


def _headers(cfg: TelaConfig) -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}


def offline_error(cfg: TelaConfig, exc: Exception) -> AppError:
    return AppError(
        ErrorCode.COMFY_OFFLINE,
        "Tela 未连接",
        f"{cfg.base_url} 无法访问：{type(exc).__name__}: {exc}",
        [
            "确认 tela serve 正在运行，且监听的正是这个地址和端口",
            f"在{PAGE}核对地址后点「测试连接」",
            "只做手动整理与时间线编辑时可以忽略",
        ],
        {"base_url": cfg.base_url},
    )


def _error_body(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return err
        if isinstance(err, str):
            return {"message": err}
        if isinstance(data.get("message"), str):
            return {"message": data["message"]}
    return {}


def error_of(resp: httpx.Response, where: str) -> AppError:
    """把 tela 的错误响应翻成四要素。**按状态码与 `code` 分，不看 message 里的字**（措辞会变）。

    401 / 403 刻意不翻成 `UNAUTHORIZED`：那个码在本工具里说的是「你这个访问者没登录」，
    前端见到它会把人带去登录页——而这里错的是 tela 那把 Key。
    """
    info = _error_body(resp)
    message = str(info.get("message") or resp.text[:400] or f"HTTP {resp.status_code}")
    code = str(info.get("code") or info.get("type") or "")
    detail = f"{where} → HTTP {resp.status_code}：{message}"
    related: dict[str, Any] = {"status": resp.status_code, "code": code}
    if resp.status_code in (401, 403) or code == "invalid_api_key":
        return AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 拒绝了密钥",
            detail,
            [
                f"在{PAGE}填上与 tela 启动时 TELA_API_KEY 相同的那把 Key",
                "tela 没开鉴权的话，把这里的 Key 清空",
            ],
            related,
        )
    if resp.status_code == 503:
        return AppError(
            ErrorCode.COMFY_OFFLINE,
            "Tela 还没准备好",
            detail,
            [
                "tela 刚启动时要先加载二十来 GB 权重，等它的终端里出现 ready 再试",
                f"在{PAGE}点「测试连接」，状态变成就绪后再生成",
            ],
            related,
        )
    if resp.status_code == 429:
        return AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 的任务队列满了",
            detail,
            ["等它手上的任务跑完再提交", "把设置页「运行」里的并发生成数调回 1"],
            related,
        )
    if resp.status_code == 413 or code == "payload_too_large":
        return AppError(
            ErrorCode.WORKFLOW_ERROR,
            "这次要送给 Tela 的素材太大了",
            detail,
            [
                "tela 一次请求最多收 64 MiB：参考视频 / 音频是整段编码进请求里的，把它们裁短或压小",
                "或减少这个镜头的参考素材",
                "或启动 tela 时加 --max-body-mb 调大上限（新版本才有这个参数）",
            ],
            related,
        )
    if code in ("unknown_parameter", "invalid_value") or resp.status_code == 400:
        param = str(info.get("param") or "")
        related["param"] = param
        hints = [
            f"到{PAGE}的「配方」里检查这份配方的采样选项（每行一个 key=value）",
            "LoRA、量化、显存预算这类只能在启动 tela 时给，不能写在采样选项里",
        ]
        if param in ("refs", "first_frame", "last_frame", "first-frame", "last-frame"):
            hints = [
                "这个镜头的某个素材 tela 读不了：确认它是常见的图片 / 视频 / 音频格式",
                "换一个素材，或先把它从这个镜头的参考里去掉再试",
            ]
        return AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 不接受这次请求里的参数",
            detail + (f"（出问题的是 {param}）" if param else ""),
            hints,
            related,
        )
    if code == "model_not_found":
        return AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 找不到这个模型",
            detail,
            [
                f"在{PAGE}的「出片参数」里重新选模型（下拉里的是 tela 现在认得的）",
                "想用的模型不在下拉里：先在同一页同步模型视图，再让 tela 用 --models 指向视图重启",
            ],
            related,
        )
    return AppError(
        ErrorCode.WORKFLOW_ERROR,
        "Tela 拒绝了请求",
        detail,
        ["展开原始报错查看 tela 给的原因", f"在{PAGE}核对出片参数（模型名、每行一个的选项）"],
        related,
    )


def _json(resp: httpx.Response, where: str) -> dict[str, Any]:
    if resp.status_code >= 400:
        raise error_of(resp, where)
    try:
        data = resp.json()
    except ValueError as exc:
        raise AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 的响应不是 JSON",
            f"{where} → {resp.text[:400]}",
            ["确认这个地址上跑的是 tela serve，而不是别的服务", f"在{PAGE}核对地址"],
        ) from exc
    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.WORKFLOW_ERROR,
            "Tela 的响应形状不对",
            f"{where} 返回了 {type(data).__name__}，这里需要一个 JSON 对象。",
            ["确认 tela 的版本支持 /v1/videos（0.5 及以上）"],
        )
    return data


async def _call(
    cfg: TelaConfig,
    method: str,
    path: str,
    *,
    limit: httpx.Timeout = POLL_TIMEOUT,
    json: dict[str, Any] | None = None,
) -> httpx.Response:
    require(cfg)
    try:
        async with _client(limit) as http:
            return await http.request(
                method, f"{cfg.base_url}{path}", json=json, headers=_headers(cfg)
            )
    except httpx.HTTPError as exc:
        raise offline_error(cfg, exc) from exc


def summarize_health(info: dict[str, Any]) -> dict[str, Any]:
    """把 `/health` 收成界面要的几项。实测形状：`gpu` 是一个字符串（不是对象），
    `ready` 为假表示还在加载权重。"""
    gpu = info.get("gpu")
    if isinstance(gpu, dict):
        gpu = gpu.get("name")
    return {
        "version": str(info.get("version") or ""),
        "gpu": str(gpu or ""),
        "ready": bool(info.get("ready", info.get("ok", True))),
        "status": str(info.get("status") or ""),
        "vram_free_mb": info.get("vram_free_mb"),
        "vram_total_mb": info.get("vram_total_mb"),
        "jobs_queued": int(info.get("jobs_queued") or 0),
        "jobs_in_progress": int(info.get("jobs_in_progress") or 0),
    }


async def health(cfg: TelaConfig) -> dict[str, Any]:
    resp = await _call(cfg, "GET", "/health", limit=PROBE_TIMEOUT)
    return _json(resp, f"GET {cfg.base_url}/health")


async def models(cfg: TelaConfig) -> list[dict[str, Any]]:
    """tela 现在认得的 checkpoint（`/v1/models` 的 `data`）。只留形状稳定的那几个键。"""
    resp = await _call(cfg, "GET", "/v1/models", limit=PROBE_TIMEOUT)
    data = _json(resp, f"GET {cfg.base_url}/v1/models").get("data") or []
    rows: list[dict[str, Any]] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("id"):
            rows.append(
                {
                    "id": str(item["id"]),
                    #: 实测 0.5.18 的形状：{id, family, format, bytes, capabilities, default_fps…}。
                    #: 没有「现在加载的是哪一个」这一项——那要等提交之后看响应里的 `model`。
                    "family": str(item.get("family") or ""),
                    "format": str(item.get("format") or ""),
                    "bytes": int(item.get("bytes") or 0),
                    "capabilities": sorted(
                        k for k, v in (item.get("capabilities") or {}).items() if v
                    ),
                    "default_fps": item.get("default_fps"),
                }
            )
    return rows


def _long_timeout() -> httpx.Timeout:
    """提交（素材以 data URI 塞在请求体里，几十 MB 很常见）与下载成片用的那一档。"""
    return httpx.Timeout(float(settings.video_timeout), connect=5.0)


async def create_video(cfg: TelaConfig, body: dict[str, Any]) -> dict[str, Any]:
    resp = await _call(cfg, "POST", "/v1/videos", limit=_long_timeout(), json=body)
    return _json(resp, f"POST {cfg.base_url}/v1/videos")


async def video(cfg: TelaConfig, video_id: str) -> dict[str, Any]:
    resp = await _call(cfg, "GET", f"/v1/videos/{video_id}")
    return _json(resp, f"GET {cfg.base_url}/v1/videos/{video_id}")


_FILENAME = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", re.IGNORECASE)


async def content(cfg: TelaConfig, video_id: str) -> tuple[str, bytes]:
    resp = await _call(cfg, "GET", f"/v1/videos/{video_id}/content", limit=_long_timeout())
    if resp.status_code >= 400:
        raise error_of(resp, f"GET {cfg.base_url}/v1/videos/{video_id}/content")
    match = _FILENAME.search(resp.headers.get("content-disposition", ""))
    name = match.group(1).strip().replace("\\", "/").rsplit("/", 1)[-1] if match else ""
    return (name if "." in name else f"{video_id}.mp4"), resp.content


async def delete_video(cfg: TelaConfig, video_id: str) -> None:
    """取回成片后删掉 tela 那边的临时文件。**失败不打断出片**：成片已经落进工程了。"""
    try:
        await _call(cfg, "DELETE", f"/v1/videos/{video_id}")
    except AppError:
        return


async def dep() -> dict[str, Any] | None:
    """状态条上「Tela」那个点。**没在用或已禁用就不出现**（地址没填、调用方式也不是它）。绝不抛。

    与 ComfyUI 那个点并排：两者都常驻显存，一眼看得到谁开着，才知道显存被谁占了。
    """
    if not settings.tela_enabled:
        return None
    cfg = config()
    in_use = bool(cfg.base_url) or str(settings.video_provider or "") == "tela"
    if not in_use:
        return None
    if not cfg.base_url:
        return {
            "ok": False,
            "detail": "调用方式选了 Tela，但还没填它的地址",
            "hint": f"到{PAGE}填上 tela serve 的地址。",
        }
    try:
        summary = summarize_health(await health(cfg))
    except AppError as exc:
        return {"ok": False, "detail": exc.title, "hint": "；".join(exc.suggestions[:2])}
    if not summary["ready"]:
        return {
            "ok": False,
            "detail": f"已连上 {cfg.base_url}，还在加载权重",
            "hint": "等 tela 的终端里出现 ready。",
        }
    free = summary["vram_free_mb"]
    tail = f" · 空闲显存 {free} MB" if isinstance(free, int) else ""
    return {
        "ok": True,
        "detail": f"就绪 · Tela {summary['version']} · {summary['gpu']}{tail}",
        "hint": "",
    }
