"""AI 导演 agent：第一级（幕流程图）的协作者。

它做的事只有一件：**把「加一幕雨夜追车」这种话，变成一份可逐条审阅的提案。**

四条设计：

  1. **读立刻执行、写只进缓冲区。** 边界在 `tools.py`。模型可以随便看这个工程里有谁、
     有哪些地点、现在几幕；但它想改什么，只会变成提案条目。数据库是用户的。
  2. **上限是硬的。** `MAX_ROUNDS` 轮之后停手——但**已经产出的提案照旧保留**，
     由 `services/director.py` 先落成一条 proposal 记录再报错。转了六轮还没说完话
     不该让用户白等一场，也不该让它无限烧 token。
  3. **不支持 tools 的端也要能用。** Ollama 那类端退化成一次性 `complete_json()`：
     先把工程现状塞进提示里（模型没法自己去查了），让它一口气吐一个 ops 数组，
     再走同一个 `to_op()` 翻译。两条路产出的提案形状一模一样。
  4. **流式与不流式共用同一个循环。** 只有 `collaborate()` 一份实现，它是个事件流；
     `propose()` 只是把事件收干、把最后那条 `result` 拿出来。多轮工具调用的循环、
     工具失败怎么回喂、提案怎么攒——这些绝不能有第二份，两份必然分叉。
  5. **长任务不该死在一次抖动上。** 上百轮往返里总会撞上一次限流 / 网关 502 / 半路断线：
     问模型那一下瞬时失败时**按轮退避重试**（`ai/llm/retry.py` 定「再试吗、等多久」），
     用尽了才往外抛。重试期间往外吐 `retry` 事件——界面得说清「在等什么」，而不是静静卡住。
  6. **长任务不该死在上下文超长上。** 每一轮发给模型的是 `context.Window.view()` 给的那份：
     超了预算就把最旧的几轮折成一份进度摘要（并进开场那句 user 消息），最近两轮原样保留。
     模型端仍然报超长时预算自动减半再试。完整的 `messages` 一直留在这个循环手里，
     折叠只发生在发出去的那份副本上。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from app.ai import prompts
from app.ai.director import context
from app.ai.director.tools import TOOLS, WRITE_TOOLS, run_read, to_op, tool_specs
from app.ai.llm import client as llm
from app.ai.llm import protocols, retry
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

log = get_logger("director")

#: 转多少轮就停手的**默认值**（也是 `config.director_max_rounds` 的默认）。真正生效的上限
#: 由 `max_rounds()` 从应用级设置里取——一部一百多幕的长剧本，一轮只推进一幕左右，本来就要
#: 上百轮才拆得完，所以这个天花板定得高。它只是最后那道防线：真正拦住「转不动的死循环」的是
#: 下面的**连续空转检测**（`STALL_LIMIT`），而不是这个数。
MAX_ROUNDS = 150

#: 连着这么多轮一次成功的工具调用都没有（既没攒出提案、也没读到东西，全是报错 / 未知工具 /
#: 参数损坏）就判定它转不动了，提前收尾——把已经产出的提案照旧保留。有了它，把上面那个天花板
#: 抬高就不再等于「多烧几十轮的错」：真在推进就一直走，真卡住了几轮就停。
#: 连续 JSON 参数损坏另有一条更早的熔断（3 轮，见下面 `collaborate`），措辞不同、不改这条。
STALL_LIMIT = 6


def max_rounds() -> int:
    """这一轮协作最多和模型往返几次。来自应用级设置，夹在 [1, 400] 之间防误配。"""
    return max(1, min(400, int(settings.director_max_rounds)))


def context_budget() -> int:
    """一轮往返发给模型的对话最多多少字符（`context.Window` 的预算）。

    来自应用级设置 `director.context_chars`，夹在 `context.MIN_BUDGET` ~ `MAX_BUDGET` 之间。
    它只是起点：模型端报「上下文超长」时循环会自动减半再试，所以配大了不会让长任务断掉，
    只会多花一次被拒的请求。
    """
    return max(context.MIN_BUDGET, min(context.MAX_BUDGET, int(settings.director_context_chars)))


#: 角色与规则那一段是**可配的**（设置页「AI 提示词」→「AI 导演」），内置默认在
#: `app/ai/prompts.py::DIRECTOR_TASK`。这里只负责把它取出来用。
FALLBACK_SHAPE = """你现在没有工具可用。根据用户的要求与下面给出的工程现状，输出一个 JSON 对象：
{"reply": "一两句中文说明", "ops": [{"tool": "工具名", "args": {...}}]}。

可用的工具名与参数：
%s

所有 id 必须来自「工程现状」里出现过的 id。每个 args 里都要带 why 字段说明理由。
SKILL 全文这条路上取不到（这个端不支持工具），照清单里那句「什么时候用」判断该写哪种锚定语。
**这条路上也看不了任何一张图**（没有 look_at_image）：所以不要对素材提 set_description
（`target_kind="asset"`）——那只能是编的。缺素材描述时，在 reply 里告诉用户这个端不支持
看图补描述，问他要不要按剧本与已有设定推断着写，或者去素材页一张一张手填。
只输出 JSON，不要解释。"""

#: 退化路径喂进去的剧本原文最多多少字。这条路没法分段读，所以只给开头一段，
#: 并在提示里说清「这只是开头」——比悄悄截断然后让它以为拆完了要好。
FALLBACK_SCRIPT_CHARS = 4000


def _fallback_system(scope: str = "flow", production_mode: str | None = None) -> str:
    """不支持工具的端用的系统提示词。

    形状那一段（`FALLBACK_SHAPE`）永远由代码拼在最后，用户改不到——和
    `prompts.breakdown()` 同一条规矩。工具清单也得由代码生成：写死一份迟早和
    `tools.py` 打架。
    """
    lines = "\n".join(
        f"- {name}: {spec['desc']} 参数：{'、'.join(spec['params']) or '（无）'}"
        for name, spec in TOOLS.items()
        if spec["kind"] == "write"
    )
    return f"{prompts.director(scope, production_mode)}\n\n{FALLBACK_SHAPE % lines}"


async def _snapshot(pid: str, *, include_frames: bool = False) -> str:
    """退化路径用：模型没法自己查，就把现状喂给它。

    **剧本原文的开头一段也塞进来**：这条路没有 `read_script`，不给它原文就只能凭空编。
    只给开头是刻意的——整段塞进一次请求正是「一次性拆解」那个毛病。
    """
    data: dict[str, Any] = {
        "scenes": await run_read(pid, "list_scenes", {}),
        "characters": await run_read(pid, "list_characters", {}),
        "locations": await run_read(pid, "list_locations", {}),
        "props": await run_read(pid, "list_props", {}),
        #: 这条路没有 read_screenplay，把现有的剧本 MD 一起喂进去，它才能整份回填地维护
        #: （update_screenplay 是整份替换，看不到现状就会把它冲成一行增量）。
        "screenplay": await run_read(pid, "read_screenplay", {}),
    }
    if include_frames:
        from app.persistence.models_frames import FrameCard
        from app.services.base import db_of, fetch_all

        data["frame_reference_materials"] = await run_read(
            pid, "list_frame_reference_materials", {}
        )
        # 只读已有画面的镜头，避免普通拆剧本请求逐镜加载制作输入。
        shot_ids = list(dict.fromkeys(c.shot_id for c in await fetch_all(db_of(pid), FrameCard)))
        data["frame_workspaces"] = [
            {"shot_id": sid, **await run_read(pid, "get_frame_workspace", {"shot_id": sid})}
            for sid in shot_ids
        ]
    try:
        head = await run_read(pid, "read_script", {"offset": 0, "limit": FALLBACK_SCRIPT_CHARS})
    except Exception:  # noqa: BLE001 —— 没存剧本原文很正常，不是失败
        head = None
    if head:
        data["script_head"] = head
    return json.dumps(data, ensure_ascii=False)


async def propose(
    pid: str,
    message: str,
    history: list[dict[str, Any]],
    scope: str = "flow",
    production_mode: str | None = None,
) -> dict[str, Any]:
    """跑一轮协作，**不落库**。返回 `{reply, ops, rounds, over_limit, ended, degraded}`。

    非流式那条路（`POST /director/chat`）用它。实现只是把 `collaborate()` 的事件收干——
    循环只有那一份。
    """
    result: dict[str, Any] = {}
    async for event in collaborate(
        pid, message, history, scope=scope, live=False, production_mode=production_mode
    ):
        if event["kind"] == "result":
            result = event["result"]
    return result


def _safe_assistant_arguments(name: str, args: dict[str, Any]) -> str:
    """确保回喂给大模型的 assistant.tool_calls.arguments 是合法 JSON，且包含该工具所需必填项。

    当模型端工具参数截断或格式损坏时（带 __incomplete__ 标记），如果直接把 __incomplete__
    塞进 arguments，Anthropic / Gemini 等上游端点会对历史工具调用重新校验，因缺少 required 字段
    报 HTTP 400 导致整个对话中断。这里构造满足该工具最小 schema 要求的安全占位 JSON。
    """
    if not isinstance(args, dict) or not args.get("__incomplete__"):
        clean = (
            {k: v for k, v in args.items() if not k.startswith("__")}
            if isinstance(args, dict)
            else {}
        )
        return json.dumps(clean, ensure_ascii=False)

    spec = TOOLS.get(name) or {}
    required = spec.get("required") or []
    safe: dict[str, Any] = {}
    for req in required:
        safe[req] = "(invalid_arguments)"
    return json.dumps(safe, ensure_ascii=False)


#: 摘要里那句一句话账要带哪些参数：只挑「认得出是哪一条」的短字段。
#: 剧情、意图、提示词这些长文本不带——它们正是要折掉的东西。
_BRIEF_SKIP = frozenset({"why"})
_BRIEF_VALUE_MAX = 40
_BRIEF_ARGS_MAX = 5
#: 读工具的结果里哪几个键说的是「读到哪儿了」。折进摘要之后模型靠它们接着往下读。
_BRIEF_PROGRESS = ("next_offset", "total", "done")


def _brief(name: str, args: Any) -> str:
    """一次工具调用压成 `name(k=v, …)`：给上下文摘要用的一句话账（`context.Round.notes`）。"""
    parts: list[str] = []
    for key, value in (args if isinstance(args, dict) else {}).items():
        if key in _BRIEF_SKIP or str(key).startswith("__"):
            continue
        if isinstance(value, bool | int | float):
            parts.append(f"{key}={value}")
        elif isinstance(value, str):
            if value and len(value) <= _BRIEF_VALUE_MAX:
                parts.append(f"{key}={value}")
        elif isinstance(value, list) and value:
            short = all(isinstance(v, str) and len(v) <= 20 for v in value) and len(value) <= 6
            parts.append(f"{key}={'/'.join(value)}" if short else f"{key}×{len(value)}")
        if len(parts) >= _BRIEF_ARGS_MAX:
            break
    return f"{name}({', '.join(parts)})"


def _overflow(exc: AppError, budget: int) -> AppError:
    """上下文已经收到底了模型端还是拒收：换一句人话，别把一条裸的 HTTP 400 丢给用户。"""
    return AppError(
        ErrorCode.LLM_UNAVAILABLE,
        "对话超出了这个模型的上下文长度",
        f"已经把发给模型的对话收到 {budget} 字符以内，模型端仍然拒收。原始报错：{exc.detail}",
        [
            "换一个上下文更大的模型（设置页的「LLM」）",
            "这句话带的附件太长时，只留要它看的那一部分再发",
            "把任务拆小一点分几次说——已经产出的提案都还在",
            protocols.MANUAL_WAY_OUT,
        ],
        dict(exc.related_ids),
    )


async def collaborate(
    pid: str,
    message: str,
    history: list[dict[str, Any]],
    scope: str = "flow",
    *,
    live: bool = True,
    production_mode: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """跑一轮协作，把过程当事件流吐出来。**一行库都不改。**

    事件（`kind`）：

      · `round`   —— 新的一轮往返开始了（`n` 第几轮、`limit` 上限）。长任务靠它说清走到哪了；
      · `delta`   —— 模型正在写的文字增量（`live=False` 时一条都没有）；
      · `tool`    —— 一次工具调用的 `start` / `done`（`done` 带 `ok` 与失败标题）；
      · `op`      —— 新攒出的一条提案，**产出即可见**，不用等这一轮说完；
      · `retry`   —— 问模型这一下瞬时失败了，等一会儿重试（见 `ai/llm/retry.py`）。
                     `discard` 是这一次尝试已经吐出去的字数：接收方要把它们从正在写的
                     那段话里拿掉——重试会把这一轮重写一遍，不拿掉就是两份；
      · `result`  —— **必定收尾**，`propose()` 的那份返回值。

    `result.ended` 说的是**为什么停**：`done` 模型自己说完了 / `limit` 转满轮数 /
    `stall` 连续空转 / `json` 参数连续损坏。**四种都不是失败**——提案照旧保留，
    后三种只是「没做完」，由调用方决定怎么告诉用户。`over_limit` 是 `ended == "limit"`
    的老名字，留给一键全流程那条路。

    `scope` 只透传给 `prompts.director()`（那一句「用户现在在哪一页」），不影响别的。
    `live=False` 走非流式的 `complete_tools()`：同一个循环、同一套工具执行，
    只是没有 delta——于是「提案不落库」这条边界只有一处实现，测试盯住它就够。
    """
    llm.require_configured()
    if not llm.supports_tools():
        async for event in _without_tools(pid, message, scope, production_mode):
            yield event
        return

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompts.director(scope, production_mode)}
    ]
    messages.extend(history)
    messages.append({"role": "user", "content": message})
    #: 到这里为止是开场白。之后每一轮追加的东西由 `window` 记着，超了预算就从最旧的折起。
    window = context.Window(context_budget(), head=len(messages))
    ops: list[dict[str, Any]] = []
    #: 这一轮对话里**真的看过图**的那几个 asset_id（`look_at_image` 回了
    #: `looked_at_image=true` 才进来）。`set_description` 写到素材上时靠它判断
    #: 「这一句是看图看出来的吗」——不是的话提案上挂一句警告（`to_op(looked_at=…)`）。
    #: **只活在这一次请求里**：不落库、不跨会话，下一次 chat 得重新看一眼。
    looked: set[str] = set()
    #: 中途几轮的「我先看一下现状」也算它说过的话：用户在流里看见了，落库的记录里
    #: 就不该只剩最后一句，不然刷新页面等于把看过的内容擦掉。
    said: list[str] = []
    rounds = 0
    ended = "limit"
    consecutive_json_errors = 0
    #: 连着几轮一次成功的工具调用都没有。>= STALL_LIMIT 就判定转不动、提前收尾。
    consecutive_stalls = 0
    retries = 0
    limit = max_rounds()
    while rounds < limit:
        rounds += 1
        yield {"kind": "round", "n": rounds, "limit": limit}
        out: dict[str, Any] = {"content": "", "tool_calls": []}
        tried = 0
        while True:
            #: 这一次尝试已经吐出去多少字。失败重试时要告诉接收方把它们拿掉。
            typed = 0
            try:
                async for event in _one_round(window.view(messages), live):
                    if event["kind"] == "final":
                        out = event["out"]
                    else:
                        typed += len(str(event.get("text") or ""))
                        yield event
                break
            except AppError as exc:
                step = retry.plan(exc, tried, progressed=rounds > 1)
                #: 上下文超长不是「等一会儿就好」：先把预算减半（下一次 `view()` 会折得
                #: 更狠）再试。已经收到底了就别再发同一份——那只会得到同一个 400。
                if step is not None and step.kind == "overflow" and not window.shrink():
                    step = None
                if step is None:
                    if retry.kind_of(exc) == "overflow":
                        raise _overflow(exc, window.budget) from exc
                    raise
                tried += 1
                retries += 1
                log.info(
                    "director.retry",
                    project_id=pid,
                    round=rounds,
                    kind=step.kind,
                    attempt=step.attempt,
                    wait=step.wait,
                )
                yield {
                    "kind": "retry",
                    "attempt": step.attempt,
                    "of": step.of,
                    "reason": step.label,
                    "wait": step.wait,
                    "discard": typed,
                }
                await asyncio.sleep(step.wait)
        calls = out["tool_calls"]
        text = str(out.get("content") or "").strip()
        if not calls:
            if text:
                said.append(text)
            ended = "done"
            break
        if text:
            said.append(text)
        for c in calls:
            if isinstance(c.get("arguments"), str):
                c["arguments"] = protocols._tool_args(c.get("name"), c["arguments"])
        start = len(messages)
        messages.append(
            {
                "role": "assistant",
                "content": out.get("content") or "",
                "tool_calls": [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {
                            "name": c["name"],
                            "arguments": _safe_assistant_arguments(
                                c["name"], c.get("arguments") or {}
                            ),
                        },
                    }
                    for c in calls
                ],
            }
        )
        round_has_ok = False
        round_had_json_err = False
        notes: list[str] = []
        for call in calls:
            yield {"kind": "tool", "name": call["name"], "phase": "start"}
            done = await _run_one(pid, call, len(ops) + 1, looked)
            if done["op"] is not None:
                ops.append(done["op"])
                yield {"kind": "op", "op": done["op"]}
            yield {
                "kind": "tool",
                "name": call["name"],
                "phase": "done",
                "ok": done["ok"],
                "error": done["error"],
            }
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": done["text"]})
            notes.append(done["brief"])
            if done["ok"]:
                round_has_ok = True
            if done["error"] == "INVALID_JSON_ARGS":
                round_had_json_err = True
        window.close(start, len(messages), notes)

        if round_had_json_err and not round_has_ok:
            consecutive_json_errors += 1
            if consecutive_json_errors >= 3:
                warn_note = (
                    "AI 连续多次生成的参数均因格式错误或截断未能解析，已保留已生成的提案。"
                    "建议分批提出需求或在流程图上手动添加。"
                )
                said.append(warn_note)
                yield {"kind": "delta", "text": f"\n\n{warn_note}"}
                ended = "json"
                break
        elif round_has_ok:
            consecutive_json_errors = 0

        # 空转检测：这一轮一次成功的工具调用都没有（全是报错 / 未知工具 / 换个 id 又错）。
        # 连着几轮都这样就是转不动了，别再让抬高了的天花板陪它空烧几十轮。
        if round_has_ok:
            consecutive_stalls = 0
        else:
            consecutive_stalls += 1
            if consecutive_stalls >= STALL_LIMIT:
                warn_note = (
                    f"AI 连续 {consecutive_stalls} 轮都没能成功执行任何一步（多为 id 用错或"
                    "反复重试同一个失败的调用），已停下并保留此前产出的提案。"
                    "建议把要求说得更具体，或直接在流程图上手动改。"
                )
                said.append(warn_note)
                yield {"kind": "delta", "text": f"\n\n{warn_note}"}
                ended = "stall"
                break
    yield {
        "kind": "result",
        "result": {
            "reply": "\n\n".join(said),
            "ops": ops,
            "rounds": rounds,
            "over_limit": ended == "limit",
            "ended": ended,
            "degraded": False,
            "retries": retries,
            "folded": window.folded,
        },
    }


async def _one_round(messages: list[dict[str, Any]], live: bool) -> AsyncIterator[dict[str, Any]]:
    """问一次模型。yield 若干 `delta`，最后必定 yield 一条 `final`。"""
    if not live:
        out = await llm.complete_tools(messages, tool_specs())
        yield {
            "kind": "final",
            "out": {"content": out.get("content"), "tool_calls": out.get("tool_calls") or []},
        }
        return
    out = {"content": "", "tool_calls": []}
    async for event in llm.stream_tools(messages, tool_specs()):
        if event["type"] == "delta":
            yield {"kind": "delta", "text": event["text"]}
        elif event["type"] == "final":
            out = {"content": event.get("content"), "tool_calls": event.get("tool_calls") or []}
    yield {"kind": "final", "out": out}


async def _run_one(
    pid: str, call: dict[str, Any], seq: int, looked: set[str] | None = None
) -> dict[str, Any]:
    """执行一次工具调用。返回 `{text, op, ok, error, brief}`——`text` 是回给模型看的那段，
    `brief` 是这一步的一句话账（上下文折叠成摘要时只剩它，见 `context.Window`）。

    工具报错**不中断整轮**：把错误原样回给模型，它常常能自己纠正（比如换个对的 id）。
    一路抛出去只会让用户看到一条「AI 失败了」，什么也没拿到。

    `looked` 是调用方（`collaborate`）攒着的「这一轮真看过图的素材」，**这里会往里加**：
    `look_at_image` 真看到图时把那个 asset_id 记下来，于是后面的 `set_description`
    提案能诚实地说清「这一句是不是看图看出来的」。
    """
    name = call["name"]
    args = call.get("arguments")
    if isinstance(args, str):
        args = protocols._tool_args(name, args)
    elif not isinstance(args, dict):
        args = {}
    brief = _brief(name, args)
    if name not in TOOLS:
        return {
            "text": (
                f"【未知工具】不存在名为「{name}」的工具。可用的工具包括：\n"
                f"{'、'.join(TOOLS.keys())}。\n"
                "请选用正确的工具重新发起调用。"
            ),
            "op": None,
            "ok": False,
            "error": "UNKNOWN_TOOL",
            "brief": f"{brief} ✗ 没有这个工具",
        }
    if isinstance(args, dict) and args.get("__incomplete__"):
        err_msg = args.get("__error__") or "参数不符合标准 JSON 格式或在生成中途被截断"
        raw_snippet = str(args.get("__raw__") or "")[:260]
        return {
            "text": (
                f"【参数不完整 / 格式损坏】调用工具「{name}」失败："
                "参数不符合标准 JSON 规范或输出中途被截断，该次损坏调用已直接丢弃（不予采纳）。\n"
                f"错误原因：{err_msg}\n"
                f"收到的残缺参数片段：{raw_snippet}\n"
                "处理指引：\n"
                f"1. 请直接为「{name}」重新生成完整且符合格式的参数，"
                "确保所有字段、引号和括号完整闭合；\n"
                "2. 若因镜头过多或提示词过长触发了模型输出 Token 截断，请拆分为小批量分批调用"
                "（如每次调用只添加 1~2 个分镜）。\n"
                "请根据上述原因重新生成完整调用，或说明情况。"
            ),
            "op": None,
            "ok": False,
            "error": "INVALID_JSON_ARGS",
            "brief": f"{name}(…) ✗ 参数损坏，已丢弃",
        }
    seen = looked if looked is not None else set()
    try:
        if name in WRITE_TOOLS:
            op = await to_op(pid, name, args, seq, looked_at=seen)
            note = "已记入提案，尚未写入数据库；用户会逐条审阅。"
            if op["warnings"]:
                note += " 注意：" + "；".join(op["warnings"])
            return {
                "text": note,
                "op": op,
                "ok": True,
                "error": "",
                "brief": f"{brief} → 提案 #{seq}",
            }
        out = await run_read(pid, name, args)
        if name == "look_at_image" and isinstance(out, dict) and out.get("looked_at_image"):
            seen.add(str(out.get("asset_id") or ""))
        payload = json.dumps(out, ensure_ascii=False)
        #: 读到哪儿了要留在账上：折进摘要之后模型靠它接着往下读，而不是从 offset=0 重来。
        where = (
            ", ".join(f"{k}={out[k]}" for k in _BRIEF_PROGRESS if k in out)
            if isinstance(out, dict)
            else ""
        )
        return {
            "text": payload,
            "op": None,
            "ok": True,
            "error": "",
            "brief": f"{brief} ✓" + (f" → {where}" if where else ""),
        }
    except Exception as exc:  # noqa: BLE001 —— 工具的任何失败都只是这一步失败
        log.info("director tool %s failed: %s", name, exc)
        title = str(getattr(exc, "title", type(exc).__name__))
        detail = str(getattr(exc, "detail", str(exc)))
        return {
            "text": f"这个工具失败了：{title}。{detail} 请换一种做法或先用读工具确认 id。",
            "op": None,
            "ok": False,
            "error": title,
            "brief": f"{brief} ✗ {title[:40]}",
        }


async def _without_tools(
    pid: str, message: str, scope: str = "flow", production_mode: str | None = None
) -> AsyncIterator[dict[str, Any]]:
    """不支持 function calling 的端：一次性产出 ops 数组，再走同一套翻译。

    它没有中途的文字增量（一次调用就出全部），但 `op` 事件照旧一条条给——
    协作栏那一侧于是不用为两条路各写一份渲染。
    """
    try:
        include_frames = (
            production_mode == "frames"
            or scope in ("frames", "frame-video")
            or any(word in message for word in ("制帧", "制作图片", "帧图"))
        )
        snapshot = await _snapshot(pid, include_frames=include_frames)
        system = _fallback_system(scope, production_mode)
        user = f"工程现状：\n{snapshot}\n\n用户的要求：{message}"
        # 这条路只调一次模型，但那一次同样可能撞上限流 / 断线：瞬时失败照样退避重试。
        data = await retry.call(lambda: llm.complete_json(system, user))
    except Exception as exc:  # noqa: BLE001
        log.warning("without_tools complete_json failed: %s", exc)
        err_title = getattr(exc, "title", type(exc).__name__)
        err_detail = getattr(exc, "detail", str(exc))
        # 「模型服务没应答」和「模型答了但不是合法 JSON」下一步完全不同，别混成一句话。
        if getattr(exc, "code", None) is ErrorCode.LLM_UNAVAILABLE:
            reply = (
                f"模型服务这一次没有应答（{err_title}：{err_detail}）。"
                "稍后再说一次，或直接在流程图上手动添加——手动路径不依赖 LLM。"
            )
        else:
            reply = (
                f"模型返回的 JSON 解析失败或因输出过长被截断（{err_title}："
                f"{err_detail}）。建议分批提出需求，或直接在流程图上手动添加。"
            )
        yield {"kind": "delta", "text": reply}
        yield {
            "kind": "result",
            "result": {
                "reply": reply,
                "ops": [],
                "rounds": 1,
                "over_limit": False,
                "ended": "done",
                "degraded": True,
            },
        }
        return
    ops: list[dict[str, Any]] = []
    notes: list[str] = []
    for raw in data.get("ops") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("tool") or "")
        args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        try:
            # `looked_at` 刻意不给：这条路一次调用就出全部 ops，**从来没有看过任何一张图**。
            # 于是素材描述那种提案会自带「这一句不是看图看出来的」那句警告——正是实话。
            op = await to_op(pid, name, args, len(ops) + 1)
        except Exception as exc:  # noqa: BLE001 —— 一条不成立不该毁掉其余几条
            notes.append(f"{name}：{getattr(exc, 'title', type(exc).__name__)}")
            continue
        ops.append(op)
        yield {"kind": "op", "op": op}
    reply = str(data.get("reply") or "").strip()
    if notes:
        tail = f"有 {len(notes)} 条没能成立：" + "；".join(notes)
        reply = f"{reply} {tail}" if reply else tail
    if reply:
        yield {"kind": "delta", "text": reply}
    yield {
        "kind": "result",
        "result": {
            "reply": reply,
            "ops": ops,
            "rounds": 1,
            "over_limit": False,
            "ended": "done",
            "degraded": True,
        },
    }
