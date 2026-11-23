"""AI 导演的长任务韧性：瞬时失败退避重试、上下文超了就折成进度摘要。

上百轮往返里总会撞上一次限流 / 网关 502 / 半路断线，对话也一定越攒越长。以前前一种让
整轮收成一条红色错误，后一种让第三四十轮直接 400。这个文件盯四件事：

  1. **分类看标不看字**（`ai/llm/retry.py`）：429 / 5xx / 断线 / 空流值得再试，
     401 / 404 这类「配置错了」的再试一百次也一样，所以一次都不试；
  2. **重试对用户是一句「在等什么」，不是一条错误**：`retry` 事件带原因与等多久；
     失败那次已经写出去的半句话要拿掉，落进记录的不能是两份；
  3. **上下文按整轮折**（`ai/director/context.py`）：工具调用与它的结果永远成对，
     提案一条不丢，模型看得到「前面做过什么」的那份账；
  4. **模型端说超长时自动收紧再试**，收到底了还不行才报错——而且报的是人话。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.director import context
from app.ai.llm import client as llm
from app.ai.llm import protocols, retry
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from tests.test_director_agent import call, scene, use_fake_llm
from tests.test_director_stream import stream, use_fake_stream
from tests.test_llm_protocols import CONVERSATION, cfg, fake_http, replies

API = "/api/v1"


def refused(status: int, detail: str = "rate limited", **ids: Any) -> AppError:
    """模型端拒了这一次。形状照 `protocols._http_error` 给的那份。"""
    return AppError(
        ErrorCode.LLM_UNAVAILABLE,
        f"LLM 服务拒绝了这次请求（HTTP {status}）",
        f"http://llm.test/v1/chat/completions：{detail}",
        ["稍后重试"],
        {"status": status, "kind": "http", **ids},
    )


def tagged(kind: str, code: ErrorCode = ErrorCode.LLM_UNAVAILABLE, **ids: Any) -> AppError:
    return AppError(code, "出错了", "细节", ["重试"], {"kind": kind, **ids})


# --- 1. 分类与计划 ---


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (refused(429), "busy"),
        (refused(500), "busy"),
        (refused(503), "busy"),
        (refused(529), "busy"),
        (refused(401), ""),
        (refused(403), ""),
        (refused(404), ""),
        (refused(400, "invalid request: bad tool schema"), ""),
        (refused(400, "This model's maximum context length is 65536 tokens"), "overflow"),
        (refused(400, "prompt is too long: 210000 tokens > 200000 maximum"), "overflow"),
        (refused(400, "The input token count (1200000) exceeds the maximum"), "overflow"),
        (refused(413, "输入超长，请缩短后重试"), "overflow"),
        (refused(413, "Request Entity Too Large"), "overflow"),
        (refused(400, "Prompt tokens too long"), "overflow"),
        (refused(400, "the request exceeds the available context size"), "overflow"),
        (refused(400, "模型输入长度超过限制"), "overflow"),
        (refused(400, "Your request exceeded model token limit: 8192"), "overflow"),
        (refused(500, "maximum context length exceeded"), "busy"),
        (tagged("timeout"), "timeout"),
        (tagged("connect"), "connect"),
        (tagged("dropped"), "dropped"),
        (tagged("midstream", error_type="overloaded_error"), "busy"),
        (tagged("midstream", error_type="invalid_request_error"), ""),
        (tagged("empty_stream", ErrorCode.LLM_INVALID_OUTPUT), "empty"),
        (tagged("", ErrorCode.LLM_INVALID_OUTPUT), ""),
        (tagged("timeout", ErrorCode.VALIDATION_ERROR), ""),
        (RuntimeError("不是四要素错误"), ""),
    ],
)
def test_only_transient_failures_are_worth_retrying(exc: BaseException, kind: str) -> None:
    assert retry.kind_of(exc) == kind


def test_the_plan_backs_off_and_then_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """等的时间一次比一次长，用尽了就是 `None`——调用方原样把错误抛出去。"""
    monkeypatch.setattr(retry, "BACKOFF", (2.0, 6.0, 15.0))
    monkeypatch.setattr(retry, "RETRY_AFTER_CAP", 60.0)
    waits = [retry.plan(refused(429), tried) for tried in range(4)]
    assert [w.wait if w else None for w in waits] == [2.0, 6.0, 15.0, None]
    assert [w.attempt for w in waits if w] == [1, 2, 3] and waits[0] is not None
    assert waits[0].of == 3 and "限流" in waits[0].label

    # 对面说了过多久再来：照它等，但封顶——再长就不是「瞬时」了
    assert retry.plan(refused(429, retry_after=30), 0).wait == 30.0  # type: ignore[union-attr]
    assert retry.plan(refused(429, retry_after=600), 0).wait == 60.0  # type: ignore[union-attr]

    # 超时只再试一次：真是模型太慢，陪它再等三个五分钟比直接说出来糟得多
    assert retry.plan(tagged("timeout"), 0) is not None
    assert retry.plan(tagged("timeout"), 1) is None

    # 第一轮就连不上多半是地址写错：立刻说。已经往返成功过才值得再试
    assert retry.plan(tagged("connect"), 0, progressed=False) is None
    assert retry.plan(tagged("connect"), 0, progressed=True) is not None
    # 半路断线不看这个：那一定是连上过的
    assert retry.plan(tagged("dropped"), 0, progressed=False) is not None

    # 上下文超长不用等——等多久它都一样长
    assert retry.plan(refused(400, "maximum context length"), 0).wait == 0.0  # type: ignore[union-attr]
    assert retry.plan(refused(401), 0) is None


async def test_the_protocol_layer_tags_what_the_retry_layer_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """分类靠的那几个标是 `protocols.py` 打的：两头对不上，重试就悄悄失效了。"""
    proto = protocols.BY_NAME["openai_compatible"]

    def limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "slow down"}, headers={"Retry-After": "7"})

    fake_http(monkeypatch, limited)
    with pytest.raises(AppError) as caught:
        await proto.complete_tools(cfg("openai_compatible"), CONVERSATION, [])
    assert caught.value.related_ids["retry_after"] == 7.0
    assert retry.kind_of(caught.value) == "busy"

    fake_http(monkeypatch, replies({"error": "bad key"}, 401))
    with pytest.raises(AppError) as caught:
        await proto.complete_tools(cfg("openai_compatible"), CONVERSATION, [])
    assert retry.kind_of(caught.value) == ""

    def dropped(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("peer closed connection", request=request)

    fake_http(monkeypatch, dropped)
    with pytest.raises(AppError) as caught:
        await proto.complete_tools(cfg("openai_compatible"), CONVERSATION, [])
    assert retry.kind_of(caught.value) == "dropped"

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    fake_http(monkeypatch, unreachable)
    with pytest.raises(AppError) as caught:
        await proto.complete_tools(cfg("openai_compatible"), CONVERSATION, [])
    assert retry.kind_of(caught.value) == "connect"

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timeout", request=request)

    fake_http(monkeypatch, slow)
    with pytest.raises(AppError) as caught:
        await proto.complete_tools(cfg("openai_compatible"), CONVERSATION, [])
    assert retry.kind_of(caught.value) == "timeout"

    fake_http(monkeypatch, lambda _r: httpx.Response(200, content=b": nothing\n\n"))
    with pytest.raises(AppError) as caught:
        async for _ in proto.stream_tools(cfg("openai_compatible"), CONVERSATION, []):
            pass
    assert retry.kind_of(caught.value) == "empty"


async def test_call_retries_then_reraises_the_last_error() -> None:
    """一次性调用用的那个小助手：瞬时失败重试，用尽之后抛的是最后那一次的四要素。"""
    asked: list[int] = []
    told: list[tuple[str, int]] = []

    async def flaky() -> str:
        asked.append(1)
        if len(asked) < 3:
            raise refused(503)
        return "好了"

    async def note(step: retry.Step, _exc: AppError) -> None:
        told.append((step.kind, step.attempt))

    assert await retry.call(flaky, on_retry=note) == "好了"
    assert len(asked) == 3 and told == [("busy", 1), ("busy", 2)]

    async def always() -> str:
        asked.append(1)
        raise refused(502)

    asked.clear()
    with pytest.raises(AppError) as caught:
        await retry.call(always)
    assert len(asked) == 1 + len(retry.BACKOFF), "一次正常问 + 用尽全部重试"
    assert caught.value.related_ids["status"] == 502

    async def wrong_key() -> str:
        asked.append(1)
        raise refused(401)

    asked.clear()
    with pytest.raises(AppError):
        await retry.call(wrong_key)
    assert len(asked) == 1, "配置错了的失败一次都不重试"


# --- 2. 循环里的重试：一句「在等什么」，不是一条错误 ---


def flaky_stream(
    monkeypatch: pytest.MonkeyPatch, fail_on: set[int], exc: AppError, partial: str = ""
) -> list[int]:
    """让第几次问模型失败（1 起）。`partial` 是失败之前已经写出去的半句话。回调用计数。"""
    real = llm.stream_tools
    asked: list[int] = []

    async def flaky(
        messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        asked.append(1)
        if len(asked) in fail_on:
            if partial:
                yield {"type": "delta", "text": partial}
            raise exc
        async for event in real(messages, tools):
            yield event

    monkeypatch.setattr(llm, "stream_tools", flaky)
    return asked


TWO_ROUNDS: list[dict[str, Any]] = [
    {"content": "先加一幕。", "tool_calls": [call("add_scene", title="雨夜追车", why="缺动作戏")]},
    {"content": "提了一条。", "tool_calls": []},
]


def test_a_transient_failure_is_retried_not_surfaced(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二轮被限流了一下：等一会儿重试，这一轮照常讲完——用户看到的不是一条红色错误。"""
    scene(client, pid, "第一幕")
    use_fake_stream(monkeypatch, TWO_ROUNDS)
    asked = flaky_stream(monkeypatch, {2}, refused(429), partial="半句")

    events = stream(client, pid, "加一幕雨夜追车")
    kinds = [name for name, _ in events]
    assert kinds[-1] == "done" and "error" not in kinds
    assert len(asked) == 3, "两轮 + 重试的那一次"

    again = [d for name, d in events if name == "retry"]
    assert len(again) == 1
    assert again[0]["attempt"] == 1 and again[0]["of"] == len(retry.BACKOFF)
    assert "限流" in again[0]["reason"], "得说清在等什么"
    assert again[0]["discard"] == len("半句"), "失败那次已经写出去的字，接收方要拿掉"

    # 落进记录的那段话里没有那半句：重试把这一轮重写了一遍，不能是两份
    said = client.get(f"{API}/projects/{pid}/director").json()["turns"][1]["content"]
    assert "半句" not in said["text"] and "提了一条。" in said["text"]
    assert "ended" not in said


def test_a_misconfiguration_is_not_retried(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """401 再试一百次也是 401：一次都不重试，立刻如实报出来；已经攒出的提案照旧落成记录。"""
    use_fake_stream(monkeypatch, TWO_ROUNDS)
    asked = flaky_stream(monkeypatch, {2}, refused(401, "invalid api key"))

    events = stream(client, pid, "加一幕雨夜追车")
    kinds = [name for name, _ in events]
    assert kinds[-1] == "error" and "retry" not in kinds and "done" not in kinds
    assert len(asked) == 2
    turns = client.get(f"{API}/projects/{pid}/director").json()["turns"]
    assert [t["role"] for t in turns] == ["user", "assistant", "proposal"]
    # 没人在看的时候它断了，再打开也得说得清：收尾方式与四要素都在那条记录上
    assert turns[1]["content"]["ended"] == "error"
    assert turns[1]["content"]["error"]["suggestions"]


def test_retries_run_out_and_then_it_is_an_honest_error(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对面一直 503：重试用尽才报错，报的还是那条四要素，前面攒的提案一条没丢。"""
    use_fake_stream(monkeypatch, TWO_ROUNDS)
    asked = flaky_stream(monkeypatch, set(range(2, 99)), refused(503, "upstream down"))

    events = stream(client, pid, "加一幕雨夜追车")
    assert [name for name, _ in events][-1] == "error"
    assert len([1 for name, _ in events if name == "retry"]) == len(retry.BACKOFF)
    assert len(asked) == 2 + len(retry.BACKOFF)
    err = [d for name, d in events if name == "error"][0]["error"]
    assert "503" in err["title"] and err["suggestions"]
    turns = client.get(f"{API}/projects/{pid}/director").json()["turns"]
    assert len(turns[2]["content"]["ops"]) == 1


def test_the_history_fed_back_always_starts_with_the_user(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回喂给模型的往期对话必须以 user 起头：Anthropic / Gemini 遇到 assistant 打头直接 400。

    截「最近 N 条」时完全可能正好从一句 AI 的话开始切。
    """
    from app.services import director as director_module

    monkeypatch.setattr(director_module, "HISTORY_TURNS", 2)
    seen: list[list[dict[str, Any]]] = []
    use_fake_llm(monkeypatch, [{"content": "好。", "tool_calls": []}])
    real = llm.complete_tools

    async def spy(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        seen.append([dict(m) for m in messages])
        return await real(messages, tools)

    monkeypatch.setattr(llm, "complete_tools", spy)
    for text in ("第一句", "第二句"):
        resp = client.post(f"{API}/projects/{pid}/director/chat", json={"message": text})
        assert resp.status_code == 201, resp.text
    # 第二次调用时，最近 2 条是 [assistant「好。」, user「第二句」]：那句 assistant 不能打头
    roles = [m["role"] for m in seen[-1]]
    assert roles == ["system", "user"], roles
    assert seen[-1][-1]["content"] == "第二句"


# --- 3. 上下文：超了预算按整轮折成进度摘要 ---


def paired(messages: list[dict[str, Any]]) -> bool:
    """每条 tool 结果前面都有带着同一个 id 的 assistant，每个 tool_call 后面也都有结果。

    各家协议都要求这两者成对：拆开折，那一轮直接 400。
    """
    owed: list[str] = []
    for msg in messages:
        if msg.get("role") == "assistant":
            if owed:
                return False
            owed = [str(c["id"]) for c in msg.get("tool_calls") or []]
        elif msg.get("role") == "tool":
            if str(msg.get("tool_call_id")) not in owed:
                return False
            owed.remove(str(msg.get("tool_call_id")))
    return not owed


def a_round(n: int, size: int) -> list[dict[str, Any]]:
    """一轮：一条带 tool_call 的 assistant + 它的结果。参数里塞 `size` 个字撑体积。"""
    args = json.dumps({"title": f"第{n}幕", "summary": "长" * size}, ensure_ascii=False)
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": f"c{n}",
                    "type": "function",
                    "function": {"name": "add_scene", "arguments": args},
                }
            ],
        },
        {"role": "tool", "tool_call_id": f"c{n}", "content": "已记入提案"},
    ]


def test_size_counts_tool_call_arguments() -> None:
    """长任务里涨得最快的是 `tool_calls` 的参数——以前那道折叠只数 `content`，所以挡不住。"""
    msg = a_round(1, 500)[0]
    assert context.size_of({"role": "assistant", "content": ""}) == 0
    assert context.size_of(msg) > 500


def test_the_window_folds_whole_rounds_into_a_digest() -> None:
    head = [
        {"role": "system", "content": "系统提示词"},
        {"role": "user", "content": "把这部长剧本拆成幕"},
    ]
    messages = list(head)
    window = context.Window(context.MIN_BUDGET, head=len(head))
    assert window.view(messages) is messages, "没超预算时原样返回，连副本都不做"

    for n in range(1, 13):
        start = len(messages)
        messages.extend(a_round(n, 3000))
        window.close(start, len(messages), [f"add_scene(title=第{n}幕) → 提案 #{n}"])
        view = window.view(messages)
        assert sum(context.size_of(m) for m in view) <= window.budget
        assert paired(view), f"第 {n} 轮之后工具调用与结果对不上了"

    assert window.folded >= 8, "十二轮各三千字，一万六的预算留不下几轮"
    view = window.view(messages)
    assert len(messages) == 2 + 12 * 2, "完整记录一直留在调用方手里，折叠只发生在副本上"
    assert view[0] == head[0]
    # 摘要并进开场那句 user 消息里——不另插一条消息，三家协议都认
    anchor = view[1]
    assert anchor["role"] == "user" and anchor["content"].startswith("把这部长剧本拆成幕")
    assert "进度摘要" in anchor["content"] and "提案 #1" in anchor["content"]
    assert "不要重复提" in anchor["content"]
    # 最近两轮原样保留
    assert view[-1] == messages[-1] and view[-2] == messages[-2]
    assert [m.get("tool_call_id") for m in view if m["role"] == "tool"][-2:] == ["c11", "c12"]

    # 两次折叠之间开场白逐字不变：模型端的提示词缓存还用得上
    again = window.view(messages)
    assert again[1]["content"] == anchor["content"]


def test_an_oversized_result_is_trimmed_and_shrinking_goes_further() -> None:
    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "读一下"}]
    messages = [
        *head,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_skill", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "文" * 40_000},
    ]
    window = context.Window(context.MIN_BUDGET, head=2)
    window.close(2, 4, ["read_skill() ✓"])
    view = window.view(messages)
    kept = view[-1]["content"]
    assert len(kept) < 40_000 and "只留了开头" in kept and "40000" in kept
    assert len(messages[-1]["content"]) == 40_000, "原记录不动"
    assert paired(view)

    big = context.Window(64_000, head=2)
    assert big.shrink() and big.budget == 32_000
    assert big.shrink() and big.budget == context.MIN_BUDGET
    assert not big.shrink(), "收到底了要如实说，不能假装还能再收"


def test_old_chat_history_gives_way_but_never_leaves_an_assistant_in_front() -> None:
    """轮次折到只剩最近两轮还是超：往期对话也让出来——但剩下的必须以 user 起头。"""
    head = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "旧" * 9000},
        {"role": "assistant", "content": "答" * 9000},
        {"role": "user", "content": "再旧" * 100},
        {"role": "assistant", "content": "好"},
        {"role": "user", "content": "这一趟的要求"},
    ]
    window = context.Window(context.MIN_BUDGET, head=len(head))
    view = window.view(list(head))
    assert sum(context.size_of(m) for m in view) <= window.budget
    assert view[0]["role"] == "system" and view[1]["role"] == "user"
    assert view[-1]["content"] == "这一趟的要求"
    assert "旧" * 9000 not in [m["content"] for m in view]


def test_a_long_run_stays_within_budget_and_loses_no_proposal(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """走一遍真的循环：十几轮大参数的提案，发给模型的对话始终在预算内，提案一条不丢。"""
    monkeypatch.setattr(settings, "director_context_chars", context.MIN_BUDGET)
    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_model", "fake-model")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:9/v1")
    seen: list[list[dict[str, Any]]] = []

    async def fake(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        seen.append([dict(m) for m in messages])
        n = len(seen)
        if n > 14:
            return {"content": "十四幕都提完了。", "tool_calls": []}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": f"c{n}",
                    "name": "add_scene",
                    "arguments": {"title": f"第{n}幕", "summary": "长" * 2500, "why": "逐幕拆"},
                }
            ],
        }

    monkeypatch.setattr(llm, "complete_tools", fake)
    resp = client.post(f"{API}/projects/{pid}/director/chat", json={"message": "把长剧本拆成幕"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["ended"] == "done"
    assert [o["after"]["title"] for o in body["ops"]] == [f"第{n}幕" for n in range(1, 15)]

    for messages in seen:
        assert sum(context.size_of(m) for m in messages) <= context.MIN_BUDGET
        assert paired(messages)
        assert messages[0]["role"] == "system" and messages[1]["role"] == "user"
    # 折过之后，模型在开场那句话后面看得到「前面做过什么」，而且知道别重复提
    last = seen[-1][1]["content"]
    assert last.startswith("把长剧本拆成幕") and "进度摘要" in last
    assert "add_scene(title=第1幕) → 提案 #1" in last
    assert "进度摘要" not in seen[0][1]["content"], "没超预算之前一个字都不加"


# --- 4. 模型端说超长：自动收紧再试，收到底了才报错 ---


def overflowing_llm(monkeypatch: pytest.MonkeyPatch, model_limit: int) -> list[int]:
    """一个上下文只有 `model_limit` 字符的假模型：超了就照 OpenAI 的样子回 400。回每次的体积。"""
    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_model", "small-context-model")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:9/v1")
    sizes: list[int] = []
    answered: list[int] = []

    async def fake(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        total = sum(context.size_of(m) for m in messages)
        sizes.append(total)
        if total > model_limit:
            raise refused(400, "This model's maximum context length is 8192 tokens.")
        answered.append(1)
        if len(answered) > 10:
            return {"content": "拆完了。", "tool_calls": []}
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": f"c{len(answered)}",
                    "name": "add_scene",
                    "arguments": {
                        "title": f"第{len(answered)}幕",
                        "summary": "长" * 2500,
                        "why": "逐幕拆",
                    },
                }
            ],
        }

    monkeypatch.setattr(llm, "complete_tools", fake)

    async def fake_stream(
        messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        for event in protocols.one_chunk(await llm.complete_tools(messages, tools)):
            yield event

    monkeypatch.setattr(llm, "stream_tools", fake_stream)
    return sizes


def test_context_overflow_shrinks_the_budget_and_carries_on(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """预算配大了、模型其实装不下：撞一次 400 就把预算减半再试，长任务不断在这里。"""
    monkeypatch.setattr(settings, "director_context_chars", 64_000)
    sizes = overflowing_llm(monkeypatch, model_limit=20_000)

    events = stream(client, pid, "把长剧本拆成幕")
    kinds = [name for name, _ in events]
    assert kinds[-1] == "done" and "error" not in kinds, [d for n, d in events if n == "error"]
    done = events[-1][1]
    assert done["ended"] == "done" and len(done["ops"]) == 10, "十条提案一条没丢"

    again = [d for name, d in events if name == "retry"]
    # 64000 → 32000 还是装不下那一份（没到 32000 就不会折）→ 16000 才折下来：两次
    assert len(again) == 2 and all("上下文" in d["reason"] for d in again)
    assert all(d["wait"] == 0 for d in again), "超长不用等——等多久它都一样长"
    # 收紧之后的每一轮都装得下，不会再撞第三次
    rejected = [i for i, size in enumerate(sizes) if size > 20_000]
    assert len(rejected) == 2
    assert all(size <= context.MIN_BUDGET for size in sizes[rejected[-1] + 1 :])


def test_a_context_that_cannot_fit_is_reported_in_plain_words(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """收到底了模型端还是拒收：报的是「对话超出了上下文」和怎么办，不是一条裸的 HTTP 400。"""
    overflowing_llm(monkeypatch, model_limit=1_000)  # 连系统提示词都装不下

    events = stream(client, pid, "把长剧本拆成幕")
    assert [name for name, _ in events][-1] == "error"
    err = [d for name, d in events if name == "error"][0]["error"]
    assert err["title"] == "对话超出了这个模型的上下文长度"
    assert "maximum context length" in err["detail"], "原始报错要留着，排查用"
    assert any("上下文更大的模型" in s for s in err["suggestions"])
    assert any("手动" in s for s in err["suggestions"])
