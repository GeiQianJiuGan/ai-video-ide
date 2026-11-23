"""LLM 调用的瞬时失败：值不值得原样再试一次、等多久。

长任务绕不开这件事：一轮协作要和模型往返上百次，哪怕单次成功率 99%，一百轮下来也有
六成概率撞上一次限流 / 网关 502 / 半路断线。以前其中任何一次都会让整轮收成一条红色错误，
用户得自己再说一遍「继续」——那不是 AI 做不了，只是网络抖了一下。

**这一层只回答「再试吗、等多久」**：分类（`kind_of`）与计划（`plan`）都是纯函数，不发请求、
不 sleep。两种用法：

  · agent 的工具循环要在两次尝试之间往外吐一条 `retry` 事件（界面得说清「在等什么」），
    所以循环由它自己写，只问这里要 `plan()`；
  · 一次性的调用（创作任务的 `ask()`、不支持工具的退化路径）直接用 `call()`。

分类靠 `protocols.py` 在四要素错误的 `related_ids` 里打的标（`kind` / `status` /
`retry_after`），**不看标题里的字**——标题是给人看的，随时会改。

六种失败，下一步各不相同：

  · `busy`     429 / 5xx / 对面说 overloaded —— 等一会儿再来，对面给了 `Retry-After` 就照它等；
  · `dropped`  连上之后半路断了 —— 瞬时的，再来一次；
  · `empty`    HTTP 200 但流里一个事件都没有 —— 网关偶发，再来一次；
  · `timeout`  等满了 `TIMEOUT` —— **只再试一次**：真是模型太慢的话，陪它再等三个五分钟
               比直接说出来糟得多；
  · `connect`  一开始就没连上 —— 这一趟**已经成功往返过**才再试（那说明地址是对的，
               只是这一下没连上）；第一轮就连不上多半是地址写错，该立刻说，不该陪着干等；
  · `overflow` 对话超出了模型的上下文 —— 原样再试没有意义，得先收紧上下文
               （只有 agent 那个循环做得到，所以 `call()` 不重试它）。

401 / 403 / 404 这类「配置错了」的失败一律不重试：它们再试一百次也是同一个结果。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger

log = get_logger("llm.retry")

T = TypeVar("T")

#: 每次重试前等几秒。**长度就是最多重试几次**。总共最多多等 23 秒——够躲过一次限流窗口，
#: 又不至于让一个真坏掉的端把用户晾上几分钟。测试里把它换成全 0（`conftest.py`）。
BACKOFF: tuple[float, ...] = (2.0, 6.0, 15.0)

#: 对面给的 `Retry-After` 最多照它等这么久。再长就不是「瞬时」了，如实报错更好。
#: 测试里同样换成 0，不然一条带 `Retry-After: 30` 的假响应会让用例真等半分钟。
RETRY_AFTER_CAP = 60.0

#: 某一种失败比 `BACKOFF` 更早放弃。超时只再试一次，理由见模块 docstring。
LIMITS: dict[str, int] = {"timeout": 1}

#: 算「对面这会儿忙」的状态码。529 是 Anthropic 的 overloaded，52x 是 Cloudflare 那一族。
BUSY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529})

#: 「上下文超长」各家用的状态码不一样（OpenAI / DeepSeek / Anthropic / Gemini 是 400，
#: 个别网关给 413 / 422），所以还得看报错正文里有没有那几个词。
OVERFLOW_STATUS = frozenset({400, 413, 422})
_OVERFLOW = re.compile(
    r"context[ _-]?(length|window|size)|maximum context|context.{0,24}exceed|"
    r"too many (input )?tokens|token limit|tokens? (exceeds?|limit)|"
    r"exceed\w*.{0,40}tokens?|too (long|large)|input length|"
    r"input token count|reduce the length|"
    r"超长|过长|长度超|超出.{0,12}(长度|上限|限制|窗口)",
    re.IGNORECASE,
)

#: Anthropic 那种「200 之后才来的 error 事件」里，哪几种类型是瞬时的。
_MIDSTREAM_TRANSIENT = frozenset(
    {"overloaded_error", "api_error", "rate_limit_error", "timeout_error"}
)

#: 每一种失败在界面上叫什么（`retry` 事件带的那句话）。口径只有这一处。
LABEL: dict[str, str] = {
    "busy": "模型服务繁忙或被限流",
    "dropped": "和模型服务的连接中断了",
    "empty": "模型服务这一次没有返回内容",
    "timeout": "模型服务响应超时",
    "connect": "暂时连不上模型服务",
    "overflow": "对话超出了模型的上下文长度，正在收紧后重试",
}


@dataclass(frozen=True, slots=True)
class Step:
    """一次重试的安排。"""

    kind: str
    #: 重试前等几秒。
    wait: float
    #: 这是第几次重试（1 起）。
    attempt: int
    #: 这一种失败最多重试几次。
    of: int

    @property
    def label(self) -> str:
        return LABEL.get(self.kind, "模型服务暂时不可用")


def kind_of(exc: BaseException) -> str:
    """这个失败是哪一种瞬时失败。空串 = 不是瞬时的，原样再试没有意义。"""
    if not isinstance(exc, AppError):
        return ""
    ids = exc.related_ids
    tag = str(ids.get("kind") or "")
    if exc.code is ErrorCode.LLM_INVALID_OUTPUT:
        return "empty" if tag == "empty_stream" else ""
    if exc.code is not ErrorCode.LLM_UNAVAILABLE:
        return ""
    if tag == "timeout":
        return "timeout"
    if tag in ("connect", "dropped"):
        return tag
    if tag == "midstream":
        return "busy" if str(ids.get("error_type") or "") in _MIDSTREAM_TRANSIENT else ""
    status = ids.get("status")
    if isinstance(status, int):
        if status in OVERFLOW_STATUS and _OVERFLOW.search(exc.detail or ""):
            return "overflow"
        if status in BUSY_STATUS:
            return "busy"
    return ""


def plan(exc: BaseException, tried: int, *, progressed: bool = True) -> Step | None:
    """已经重试过 `tried` 次之后，这个失败还要不要再试。`None` = 到此为止，原样抛。

    `progressed` 是「这一趟已经成功和模型往返过」：只影响 `connect` 那一种
    （第一轮就连不上多半是地址写错，见模块 docstring）。
    """
    kind = kind_of(exc)
    if not kind:
        return None
    if kind == "connect" and not progressed:
        return None
    limit = min(LIMITS.get(kind, len(BACKOFF)), len(BACKOFF))
    if tried >= limit:
        return None
    wait = 0.0 if kind == "overflow" else BACKOFF[tried]
    hinted = exc.related_ids.get("retry_after") if isinstance(exc, AppError) else None
    if kind != "overflow" and isinstance(hinted, int | float) and hinted > 0:
        wait = max(wait, min(float(hinted), RETRY_AFTER_CAP))
    return Step(kind=kind, wait=wait, attempt=tried + 1, of=limit)


async def call(
    fn: Callable[[], Awaitable[T]],
    *,
    progressed: bool = True,
    on_retry: Callable[[Step, AppError], Awaitable[Any]] | None = None,
) -> T:
    """调一次 `fn()`，瞬时失败按 `plan()` 退避重试。**`overflow` 不在这里重试**——
    这一层没有可以收紧的上下文，再发一遍只会得到同一个 400。

    `on_retry` 在每次等待之前被调用（创作任务用它把「正在重试」写进任务状态）。
    重试用尽后抛的是**最后那一次**的错误，四要素原样保留。
    """
    tried = 0
    while True:
        try:
            return await fn()
        except AppError as exc:
            step = plan(exc, tried, progressed=progressed)
            if step is None or step.kind == "overflow":
                raise
            tried += 1
            log.info("llm.retry", kind=step.kind, attempt=step.attempt, of=step.of, wait=step.wait)
            if on_retry is not None:
                await on_retry(step, exc)
            await asyncio.sleep(step.wait)
