"""AI 导演接口（全局协作栏的后端）。

界线就是「提案」与「落库」的界线：

  - `POST /director/runs`        说一句话 → 起一轮**后台**协作，立刻返回 `{run, turn}`。
    协作栏走这条：那一轮不绑在这条请求上，刷新页面、断网它都照跑；
  - `GET  /director/runs/{id}/events?after=N`  订阅那一轮的事件（SSE，每帧带 `id:` 序号）。
    **是 GET**：只读、不持工程级的写锁，所以它开着几十分钟也不挡别的改动；
    断了带着最后收到的序号回来续看；
  - `POST /director/runs/{id}/stop`  停下那一轮。停不是失败——已经产出的照旧落成记录；
  - `POST /director/chat`        说一句话 → 拿回一份提案，**数据库一行不动**
    （免确认模式开着时是唯一的例外：那时同一个请求里接着走 `apply()`）。绑在这条请求上；
  - `POST /director/chat/stream` 兼容路径：起一轮 + 一路跟到底（SSE），**这条连接断了就停下
    那一轮**。不知道后台运行那几个端点的调用方照旧能用；
  - `POST /director/apply`       把审阅通过的条目落库，只落 `op != "reject"` 的；
  - `POST /director/autopilot`   一键全流程：核心剧本 → 素材 → 幕 → 分镜，四步都直接落库，
    **要求免确认模式开着**（关着时是四要素错误，不会偷偷写几十行数据）；
  - `POST /director/attach`      一份 .docx / .xlsx / … → 一段纯文本回给前端，前端挂成
    一张附件卡（不再灌进输入框），发送时随消息作为 `attachments` 一起走：**不落库、
    不落盘、不出网**，也**不要求配好 LLM**（用户得先看见抽出来什么）；
  - `GET  /director`             历史对话与提案（刷新页面不丢）+ LLM 状态
    （未配置时前端据此显示去配置页的引导，而不是一个红叉）+ 附件能收什么
    + **免确认那一组的当前口径**（`auto`：开没开、顺带出图的服务配没配、最多拆几幕）——
    协作栏照它改口并禁用「一键全流程」，前端不记第二份默认值。

这一层照旧极薄：SSE 那条也只是**把 service 给的事件按 `event:` / `data:` 写出去**，
一个业务判断都不做。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.director import director
from app.services.director_runs import director_runs

router = APIRouter(tags=["director"])


class CreationBody(BaseModel):
    message: str = Field(default="", max_length=100000)
    goal: Literal["screenplay", "storyboard"] = "screenplay"
    mode: Literal["direct", "frames"] = "direct"
    attachments: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/projects/{pid}/director/tasks", status_code=201)
async def start_creation(pid: str, body: CreationBody) -> dict[str, Any]:
    from app.services.creation import creation
    from app.services.director import compose_message

    message = compose_message(body.message, body.attachments)
    return await creation.start(pid, message, body.goal, body.mode)


@router.get("/projects/{pid}/director/tasks/latest")
async def latest_creation(pid: str) -> dict[str, Any] | None:
    from app.services.creation import creation

    return await creation.latest(pid)


@router.get("/projects/{pid}/director/tasks/{rid}")
async def get_creation(pid: str, rid: str) -> dict[str, Any]:
    from app.services.creation import creation

    return await creation.get(pid, rid)


@router.post("/projects/{pid}/director/tasks/{rid}/{action}")
async def control_creation(
    pid: str, rid: str, action: Literal["pause", "resume", "apply", "discard"]
) -> dict[str, Any]:
    from app.services.creation import creation

    return await creation.control(pid, rid, action)


class Attachment(BaseModel):
    """随消息发来的一份附件。字段对齐 `core/doctext.py::Extracted.to_dict()`——它已经在
    `POST /director/attach` 那一下抽成文字了，这里只是把它随消息带回来。正文由后端的
    `compose_message()` 拼进给模型的提示词，user turn 里也结构化存下来（气泡显示成附件卡）。"""

    filename: str = Field(default="附件")
    kind: str = Field(default="")
    kind_label: str = Field(default="")
    text: str = Field(default="")
    chars: int = Field(default=0)
    truncated: bool = Field(default=False)
    notes: list[str] = Field(default_factory=list)


class ChatBody(BaseModel):
    production_mode: Literal["direct", "frames"] | None = None
    message: str = Field(description="想让 AI 做什么，例如「在第 2 幕后面加一幕雨夜追车」")
    #: 用户现在开着哪一页。**只影响这一次请求拼的系统提示词**那一句提示，不落库——
    #: 剧本页与幕流程图共用同一个会话，换页不该让历史对话变味。
    scope: str = Field(
        default="flow", description="script / flow / frames（制作图片）/ frame-video（制帧分镜）"
    )
    #: 随这句话一起发来的附件（可空）。抽文字在 `attach` 端点做过了，这里只带结果。
    attachments: list[Attachment] = Field(default_factory=list)


class ApplyBody(BaseModel):
    ops: list[dict[str, Any]] = Field(
        default_factory=list, description="审阅过的提案条目；丢弃的那条把 op 改成 reject"
    )


@router.get("/projects/{pid}/director")
async def history(pid: str) -> dict[str, Any]:
    return await director.history(pid)


@router.post("/projects/{pid}/director/chat", status_code=201)
async def chat(pid: str, body: ChatBody) -> dict[str, Any]:
    """产出提案。落库的是「提案」这条记录，不是提案里的改动。"""
    return await director.chat(
        pid,
        body.message,
        body.scope,
        [a.model_dump() for a in body.attachments],
        production_mode=body.production_mode,
    )


def _sse(item: dict[str, Any]) -> bytes:
    """一条 SSE 帧。`data` 永远是一行 JSON——多行 data 的拼接规则不值得让前端去处理。

    `id:` 是这条事件在那一轮里的序号：断线重连时把最后收到的那个当 `after` 带回来，
    就只收之后的。心跳（`ping`）是一行 SSE 注释——它不是事件，只为了让连接上有字节在走，
    中间那层反代才不会把一条安静的连接当成死的掐掉。
    """
    if item["event"] == "ping":
        return b": ping\n\n"
    body = json.dumps(item["data"], ensure_ascii=False)
    return f"id: {item['seq']}\nevent: {item['event']}\ndata: {body}\n\n".encode()


#: SSE 响应的两个头是给中间那层代理的：`no-cache` 不许缓存，`X-Accel-Buffering: no` 让
#: nginx 别攒着一起发（攒着就等于不流式了）。
_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post("/projects/{pid}/director/chat/stream")
async def chat_stream(pid: str, body: ChatBody) -> StreamingResponse:
    """兼容路径：起一轮并一路跟到底。**和不流式那条落的是同一份记录，业务数据照旧一行不动。**

    那一轮先起来再开流：消息空的 / LLM 没配 / 工程没打开 / 已经有一轮在跑，都在 200 之前抛，
    前端拿到的是正常的 JSON 四要素错误。开流之后的失败才走 `error` 事件——
    `done` 与 `error` 互斥且必有其一。

    **这条连接断了那一轮就停下**（已经产出的照旧落成记录）。要「断了还接着跑」，
    用下面的 `POST /director/runs` + `GET /director/runs/{id}/events`。
    """
    started = await _start(pid, body)
    rid = str(started["run"]["id"])

    async def frames() -> AsyncIterator[bytes]:
        async for item in director.chat_stream(pid, rid):
            yield _sse(item)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=_SSE_HEADERS)


async def _start(pid: str, body: ChatBody) -> dict[str, Any]:
    return await director.start_run(
        pid,
        body.message,
        body.scope,
        [a.model_dump() for a in body.attachments],
        production_mode=body.production_mode,
    )


@router.post("/projects/{pid}/director/runs", status_code=201)
async def start_run(pid: str, body: ChatBody) -> dict[str, Any]:
    """说一句话，起一轮**后台**协作，立刻返回 `{run, turn}`。业务数据一行不动。

    那一轮不绑在这条请求上：之后用 `GET …/runs/{id}/events` 订阅它的事件，
    断了随时回来续看；`GET /director` 的 `run` 块说的是「现在有没有一轮在跑」。
    """
    return await _start(pid, body)


@router.get("/projects/{pid}/director/runs/{rid}/events")
async def run_events(
    pid: str,
    rid: str,
    after: int = Query(default=0, ge=0, description="只要序号在它之后的事件；续看时带上"),
) -> StreamingResponse:
    """订阅一轮的事件（SSE）：先回放 `after` 之后已经发生的，再跟着直播到收尾。

    **刻意是 GET**：它只读，不该像改写请求那样整程持着工程级的锁——这条流会开很久。
    断开这条连接**不会**停下那一轮（要停走 `POST …/stop`）。
    """
    director_runs.get(pid, rid)  # 不认识这一轮：在开流之前给四要素错误

    async def frames() -> AsyncIterator[bytes]:
        async for item in director_runs.follow(pid, rid, after):
            yield _sse(item)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.post("/projects/{pid}/director/runs/{rid}/stop")
async def stop_run(pid: str, rid: str) -> dict[str, Any]:
    """停下一轮。已经说过的话与攒出的提案先落成记录再收尾；幂等，不为「它刚好跑完了」报错。"""
    return await director.stop_run(pid, rid)


class AutopilotBody(BaseModel):
    text: str = Field(
        default="",
        description="这一章的剧本原文。留空就用工程里已经存着的那份；非空且与库里不同时"
        "会被拒绝，除非勾上 replace_script",
    )
    replace_script: bool = Field(
        default=False, description="确实要用带来的这份原文替换工程里已有的那份"
    )
    #: 这两项留空 = 跟随设置页的「AI 导演」那一组，不在前端记第二份默认值。
    auto_image: bool | None = Field(
        default=None, description="新建素材时顺带出参考图；留空跟随设置页"
    )
    max_scenes: int | None = Field(
        default=None, ge=1, description="这一趟最多拆几幕；留空跟随设置页"
    )
    #: 随原文一起发来的附件（可空）：附件文字会由 `compose_message` 拼进这一章的原文。
    attachments: list[Attachment] = Field(default_factory=list)


@router.post("/projects/{pid}/director/apply", status_code=201)
async def apply(pid: str, body: ApplyBody) -> dict[str, Any]:
    return await director.apply(pid, body.ops)


@router.post("/projects/{pid}/director/autopilot", status_code=201)
async def autopilot(pid: str, body: AutopilotBody) -> dict[str, Any]:
    """一键全流程。**四步都真落库**，所以要求免确认模式开着（否则四要素错误）。

    某一步失败时：一行业务数据都还没落就抛错，已经落过就回 200 + `stages[].error`
    与 `warnings`——跳过不是失败，但必须说出来。
    """
    return await director.autopilot(
        pid,
        body.text,
        replace_script=body.replace_script,
        auto_image=body.auto_image,
        max_scenes=body.max_scenes,
        attachments=[a.model_dump() for a in body.attachments],
    )


@router.post("/projects/{pid}/director/attach")
async def attach(pid: str, file: UploadFile = File(...)) -> dict[str, Any]:
    """一份附件 → 一段纯文本，回给前端填进输入框。**什么都不落，也不出网。**

    刻意**不是** 201：这一下没有创建任何东西——没有记录、没有文件、没有资产。
    """
    data = await file.read()
    return await director.attach(pid, file.filename or "附件", data)


@router.delete("/projects/{pid}/director", status_code=204)
async def clear(pid: str) -> None:
    """清空协作记录。已经落库的改动不受影响。"""
    await director.clear(pid)
