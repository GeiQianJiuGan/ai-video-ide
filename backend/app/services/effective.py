"""「当前生效」：把散在各处的配置合起来说一遍——每条链到底走哪条路、连的是哪儿、绑了什么。

配置原先散在五处（设置页的几个分组、「默认预设」那张表、「Tela 引擎」页、工程概览页、场景覆写），
每一处都只说自己那一格。于是「我现在按下生成，到底会用什么」这个问题没有任何一页答得了：
要自己把调用方式、地址、预设三处的值在脑子里拼起来，还得知道谁压谁。

这里**一条规则都不新写**，只把已有的解析结果摆成一张表：

  · 两条视频链（普通镜头 / 衔接与转场）来自 `route.app_route()`——与工程里那次解析是同一段
    代码，只是工程那几列全当成留空，所以它说的是「没有单独选过的工程会怎么出片」；
  · 出图 / 配音 / 二次处理用的哪份图来自 `presets.purposes()`（「默认预设」那张表的同一份）；
  · LLM 来自 `llm.status()`。

**只读、绝不抛**：这张表存在的意义就是把「缺什么」摆出来，自己先 500 就什么都看不到了。
不出网——服务在不在是另一个问题（状态条上那几个点），混在一起这张表每次都要等超时。
"""

from __future__ import annotations

from typing import Any

from app.ai.llm import client as llm
from app.ai.llm import protocols as llm_protocols
from app.core.config import Settings, settings
from app.generation.providers import audio as audio_providers
from app.generation.providers import image as image_protocols
from app.generation.providers import presets
from app.services import route

#: 每条视频路绑的那样东西，界面上叫什么。键是 `route.BINDS` 的值——**照事实分岔，不照名字**。
BOUND_LABEL: dict[str, str] = {
    "preset": "预设",
    "base_url": "地址",
    "workflow": "工作流",
    "service": "配方",
}

#: 去哪儿改这条链。`page` 是前端的路由名，`section` 是设置页里那一组的 id。
WHERE: dict[str, dict[str, str]] = {
    "preset": {"page": "presets", "section": "", "label": "预设 Workflow 页"},
    "base_url": {"page": "settings", "section": "video", "label": "设置页 · 视频生成 API"},
    "workflow": {"page": "settings", "section": "advanced", "label": "设置页 · 高级路径"},
    "service": {"page": "tela", "section": "", "label": "Tela 引擎页"},
}


def _source_of(attr: str) -> str:
    """这个值是不是还停在代码默认上。精确的三态来源在设置页每一项上，这里只要一个提示。"""
    default = Settings.model_fields[attr].default
    return "default" if getattr(settings, attr) == default else "settings"


def _issue(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "title": str(row.get("title") or ""),
        "detail": str(row.get("detail") or ""),
        "suggestions": list(row.get("suggestions") or []),
    }


async def _video(capability: str) -> dict[str, Any]:
    resolved, capacity = await route.app_route(capability)
    binding = resolved.binding or {}
    if resolved.binds == "service":
        bound = str(binding.get("label") or "") or "不用配方（照服务启动时的设置）"
        detail = " · ".join(
            x
            for x in (str(binding.get("model") or ""), "，".join(binding.get("options") or []))
            if x
        )
    else:
        bound = str(resolved.preset or resolved.workflow_name or "")
        detail = ""
    target = str(resolved.base_url or "")
    if resolved.binds in ("preset", "workflow"):
        target = str(settings.video_base_url or settings.comfy_base_url or "").rstrip("/")
    return {
        "id": f"video.{capability}",
        "group": "视频",
        "title": route.CAPABILITY_LABEL.get(capability, capability),
        "provider": resolved.label,
        "provider_source": resolved.source,
        "target": target,
        "bound_label": BOUND_LABEL.get(resolved.binds, ""),
        "bound": bound,
        "bound_detail": detail,
        "skill": resolved.skill,
        "slots": route.slots(capacity),
        "ready": resolved.ready,
        "optional": False,
        "issue": _issue(resolved.issues[0] if resolved.issues else None),
        "where": WHERE.get(resolved.binds, WHERE["base_url"]),
    }


def _purpose(purpose_id: str) -> dict[str, Any]:
    rows = presets.purposes()["rows"]
    return next((r for r in rows if r["id"] == purpose_id), {})


def _preset_issue(purpose: dict[str, Any]) -> dict[str, Any] | None:
    text = str(purpose.get("issue") or "")
    if not text:
        return None
    return {
        "title": "预设还不能用",
        "detail": text,
        "suggestions": ["到「预设 Workflow」页，在「默认预设」那张表里选一份"],
    }


def _image() -> dict[str, Any]:
    name = str(settings.image_provider or "").strip() or image_protocols.NONE
    proto = image_protocols.BY_NAME.get(name)
    row: dict[str, Any] = {
        "id": "image",
        "group": "素材图",
        "title": "出图（角色 / 地点 / 道具参考图）",
        "provider": proto.label if proto else image_protocols.NONE_LABEL,
        "provider_source": _source_of("image_provider"),
        "target": "",
        "bound_label": "",
        "bound": "",
        "bound_detail": "",
        "ready": False,
        "optional": True,
        "issue": None,
        "where": {"page": "settings", "section": "image", "label": "设置页 · 图片生成 API"},
    }
    if proto is None:
        row["issue"] = {
            "title": "没有配置出图服务",
            "detail": "素材图照旧可以手动上传；AI 那条「顺带出一张图」会跳过并说明原因。",
            "suggestions": ["需要自动出图时，到设置页的「图片生成 API」里选一种调用方式"],
        }
        return row
    uses_preset = name == "comfy_preset"
    fallback = settings.comfy_base_url if uses_preset else getattr(proto, "default_base_url", "")
    row["target"] = str(settings.image_base_url or fallback or "").rstrip("/")
    if uses_preset:
        purpose = _purpose("image")
        row.update(
            bound_label="预设",
            bound=str(purpose.get("effective") or ""),
            ready=bool(purpose.get("ready")),
            issue=_preset_issue(purpose),
        )
    else:
        row.update(
            bound_label="模型",
            bound=str(settings.image_model or ""),
            ready=bool(row["target"]),
        )
    return row


def _audio() -> dict[str, Any]:
    name = str(settings.audio_provider or "").strip() or "none"
    row: dict[str, Any] = {
        "id": "audio",
        "group": "声音",
        "title": "配音 / 环境音",
        "provider": audio_providers.LABELS.get(name, "不配（只手动导入音频）"),
        "provider_source": _source_of("audio_provider"),
        "target": "",
        "bound_label": "",
        "bound": "",
        "bound_detail": "",
        "ready": False,
        "optional": True,
        "issue": None,
        "where": {"page": "settings", "section": "audio", "label": "设置页 · 音源生成"},
    }
    if name not in audio_providers.BUILTIN:
        row["issue"] = {
            "title": "没有配置音源服务",
            "detail": "音频照旧可以手动导入成镜头的音频版本，装配与静音不受影响。",
            "suggestions": ["需要自动配音时，到设置页的「音源生成」里选一种调用方式"],
        }
        return row
    if name == "comfy_preset":
        purpose = _purpose("audio")
        row.update(
            target=str(settings.audio_base_url or settings.comfy_base_url or "").rstrip("/"),
            bound_label="预设",
            bound=str(purpose.get("effective") or ""),
            ready=bool(purpose.get("ready")),
            issue=_preset_issue(purpose),
        )
    else:
        row.update(
            target=str(settings.audio_base_url or "").rstrip("/"),
            ready=bool(settings.audio_base_url),
        )
        if not row["ready"]:
            row["issue"] = {
                "title": "还没有配置音源服务地址",
                "detail": "调用方式选了通用 REST API，但地址是空的。",
                "suggestions": ["到设置页的「音源生成」里填上服务地址"],
            }
    return row


def _llm() -> dict[str, Any]:
    status = llm.status()
    proto = llm_protocols.get()
    vision = str(status.get("vision_model") or "")
    return {
        "id": "llm",
        "group": "AI 协作",
        "title": "LLM（AI 编剧 / 协作栏 / 看图补描述）",
        "provider": str(status.get("label") or ""),
        "provider_source": _source_of("llm_provider"),
        "target": str(
            settings.llm_base_url or (getattr(proto, "default_base_url", "") if proto else "") or ""
        ).rstrip("/"),
        "bound_label": "模型",
        "bound": str(status.get("model") or ""),
        "bound_detail": f"看图用 {vision}" if vision else "",
        "ready": bool(status.get("configured")),
        "optional": True,
        "issue": (
            None
            if status.get("configured")
            else {
                "title": "没有配置 LLM",
                "detail": "手动模式同样可以走完全部流程；AI 协作栏与看图补描述用不了。",
                "suggestions": ["需要 AI 协作时，到设置页的「LLM」里选协议并填模型"],
            }
        ),
        "where": {"page": "settings", "section": "llm", "label": "设置页 · LLM"},
    }


async def effective() -> dict[str, Any]:
    """`GET /settings/effective`：一张表画完「现在到底用的是什么配置」。"""
    rows = [await _video(capability) for capability in route.SUMMARY_CAPABILITIES]
    rows += [_image(), _audio(), _llm()]
    return {
        "rows": rows,
        "note": (
            "这里说的是「没有单独选过的工程」会用什么。某个工程在概览页单独选了调用方式或预设时，"
            "以那个工程自己的为准。"
        ),
    }
