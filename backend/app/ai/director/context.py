"""长任务的上下文窗口：超了预算，就把最旧的几轮折成一份进度摘要。

为什么要有它：协作栏一轮对话可以和模型往返上百次（`agent.max_rounds()`），而每一轮都会往
`messages` 里追加一条带 `tool_calls` 的 assistant 消息 + 若干条工具结果。读工具的结果动辄
上万字（一份 SKILL 全文两万多、剧本原文一段 6000 字），写工具的参数也不小（一个镜头的
剧情 + 意图上千字）。不收的话，拆到三四十轮对话就超出模型的上下文，那一轮直接 400，
整趟长任务断在半路。

以前只有一道「把早先的读工具结果截成 200 字」的折叠，毛病有两个：**只数 `content`、不数
`tool_calls` 里的参数**——恰恰是长任务里涨得最快的那一块，所以它挡不住超长；而它的门槛
又只有 24000 字，一份 SKILL 读完三轮就被截掉，模型只好再读一遍。

四条规矩：

  1. **按整轮折，不拆开**。一轮 = 一条 assistant（带 tool_calls）+ 它的全部 tool 结果。
     各家协议都要求两者成对出现（OpenAI 要 `tool_call_id` 对得上，Anthropic 要
     `tool_use` / `tool_result` 相邻，Gemini 的 `functionResponse` 要找得到函数名），
     拆开折必然 400。
  2. **摘要并进这一趟的那句 user 消息里**，不另插一条消息：三家适配器对「连续同角色消息」
     的处理各不相同，而「开场那句 user 消息后面多一段」在哪一家都合法。
  3. **折过的不再展开，折的时候多折一点**（降到预算的 `TARGET` 以下）：两次折叠之间
     开场白逐字不变，模型端的提示词缓存还用得上——每一轮都挪一下边界的话，
     每一轮都是一次全量计费。
  4. **摘要是确定性地拼出来的**（每一轮留的那句一句话账，`Round.notes`），不为它多调一次
     模型：多一次调用就多一个会失败的环节，而长任务最不缺的就是失败的机会。

这个模块**只有纯函数与一个小状态机**，不碰数据库、不调模型，所以能单独测。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

#: 预算的上下界（字符）。下界保证「系统提示词 + 最近两轮」装得下；上界只是防误配。
MIN_BUDGET = 16_000
MAX_BUDGET = 800_000
#: 默认预算。字符只是 token 的粗略替身（中文约一字一 token，英文与 JSON 约四字一 token），
#: 六万多字符的混合内容大致是三到五万 token，再加上工具清单本身的一万多 token——
#: 128K 上下文的模型绰绰有余，64K 的也装得下。模型端仍然报超长时由 `shrink()` 自动减半。
DEFAULT_BUDGET = 64_000

#: 超了预算之后一口气折到预算的这个比例以下（见规矩 3）。
TARGET = 0.7
#: 最近这么多轮永远原样保留：模型得看得见自己刚做了什么、刚读到了什么。
KEEP_ROUNDS = 2
#: 单条工具结果最短也给这么多字。再短连一页清单都装不下。
MIN_RESULT = 4_000
#: 摘要本身的下限（字符）。摘要太长时，最旧的那几轮只留计数（见 `_build_digest`）。
MIN_DIGEST = 1_200

DIGEST_HEAD = (
    "【进度摘要 · 系统整理，不是用户说的话】\n"
    "这一趟任务还在进行中。为了不超出上下文，最早 {folded} 轮的原始记录已经折叠，只留下面这份账："
)
DIGEST_TAIL = (
    "规矩：上面写着「→ 提案 #n」的改动都已经记下了，**不要重复提**；"
    "需要原文或细节就用读工具重新读一遍；接着没做完的部分往下做，不要从头再来。"
)
TRIM_NOTE = "\n…（这条结果共 {total} 字，为节省上下文只留了开头；要看其余部分请缩小范围重新读）"


def size_of(msg: dict[str, Any]) -> int:
    """一条消息占多少字符。**`tool_calls` 里的函数名与参数也算**——长任务里它们才是大头。"""
    total = len(str(msg.get("content") or ""))
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        total += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or ""))
    return total


@dataclass(slots=True)
class Round:
    """一轮工具调用在 `messages` 里的位置，和它留给摘要的那句账。"""

    #: `messages[start:end]` 是这一轮：assistant 那一条 + 它的全部 tool 结果。
    start: int
    end: int
    #: 这一轮每一步的一句话（`agent._run_one` 给的 `brief`）。
    notes: list[str]


class Window:
    """一趟协作的上下文窗口。`view()` 给出这一轮真正发给模型的那份 `messages`。

    `messages[:head]` 是开场白：`[system, *往期对话, 这一趟的 user 消息]`；之后每一轮
    追加完由 `close()` 登记。`view()` **从不改动传进来的列表**——完整记录一直留在调用方手里，
    折叠只发生在发给模型的那份副本上。
    """

    def __init__(self, budget: int, head: int) -> None:
        self.budget = max(MIN_BUDGET, min(MAX_BUDGET, int(budget)))
        self.head = head
        self.rounds: list[Round] = []
        #: 已经折进摘要的轮数。只增不减（规矩 3）。
        self.folded = 0
        #: 开场白里被让出来的往期对话条数（最旧的先让）。只增不减。
        self.dropped = 0
        self._digest: str | None = None

    @property
    def result_cap(self) -> int:
        """单条工具结果最多留多少字。跟着预算走：预算被 `shrink()` 减半时它也跟着收。"""
        return max(MIN_RESULT, self.budget // 2)

    def close(self, start: int, end: int, notes: list[str]) -> None:
        """登记刚追加完的这一轮。"""
        self.rounds.append(Round(start, end, list(notes)))

    def shrink(self) -> bool:
        """模型端说对话超长了：预算减半，下一次 `view()` 照新预算重排。

        回 `False` = 已经收到底了，再收也装不下——调用方该把这件事如实报出来。
        """
        if self.budget <= MIN_BUDGET:
            return False
        self.budget = max(MIN_BUDGET, self.budget // 2)
        self._digest = None
        return True

    def view(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """这一轮发给模型的那份。没超预算时原样返回（连副本都不做）。"""
        if self._measure(messages) > self.budget:
            self._refold(messages)
        if not self.folded and not self.dropped and not self._oversized(messages):
            return messages
        return self._compose(messages)

    # --- 内部 ---

    def _oversized(self, messages: list[dict[str, Any]]) -> bool:
        cap = self.result_cap
        return any(
            m.get("role") == "tool" and len(str(m.get("content") or "")) > cap
            for m in messages[self.head :]
        )

    def _trim(self, msg: dict[str, Any]) -> dict[str, Any]:
        """过长的单条工具结果只留开头。一条结果比整个预算还大时，折多少轮都救不回来。"""
        if msg.get("role") != "tool":
            return msg
        text = str(msg.get("content") or "")
        cap = self.result_cap
        if len(text) <= cap:
            return msg
        return {**msg, "content": text[:cap] + TRIM_NOTE.format(total=len(text))}

    def _compose(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        anchor = messages[self.head - 1]
        if self.folded:
            anchor = {**anchor, "content": f"{anchor.get('content') or ''}\n\n{self.digest()}"}
        tail = self.rounds[self.folded - 1].end if self.folded else self.head
        return [
            *messages[:1],
            *messages[1 + self.dropped : self.head - 1],
            anchor,
            *(self._trim(m) for m in messages[tail:]),
        ]

    def _measure(self, messages: list[dict[str, Any]]) -> int:
        return sum(size_of(m) for m in self._compose(messages))

    def _refold(self, messages: list[dict[str, Any]]) -> None:
        goal = int(self.budget * TARGET)
        while len(self.rounds) - self.folded > KEEP_ROUNDS and self._measure(messages) > goal:
            self.folded += 1
            self._digest = None
        # 轮次已经折到只剩最近两轮还是超：开场白里最旧的往期对话也让出来。
        # 它们只是聊天记录——现状靠读工具查，不靠它们记着（见 `services/director.py`）。
        history_end = self.head - 1
        while self.dropped < history_end - 1 and self._measure(messages) > self.budget:
            self.dropped += 1
            # 让出一句 user 之后别把它的那句回答留成开头：Anthropic / Gemini 都要求
            # 对话以 user 起头，剩一条孤零零的 assistant 在最前面那一轮直接 400。
            while (
                self.dropped < history_end - 1
                and messages[1 + self.dropped].get("role") == "assistant"
            ):
                self.dropped += 1

    def digest(self) -> str:
        """折掉的那几轮留下的账。`folded` 不变时逐字不变（规矩 3）。"""
        if self._digest is None:
            self._digest = self._build_digest()
        return self._digest

    def _build_digest(self) -> str:
        rows = [r.notes for r in self.rounds[: self.folded]]
        lines = [
            f"第 {i + 1} 轮：{'；'.join(notes) or '（这一轮没有调用工具）'}"
            for i, notes in enumerate(rows)
        ]
        # 摘要自己也不能无限长：最旧的那几轮只留「哪个工具用了几次」。
        cap = max(MIN_DIGEST, self.budget // 6)
        older: Counter[str] = Counter()
        merged = 0
        while len(lines) > 1 and sum(len(line) + 1 for line in lines) > cap:
            for note in rows[merged]:
                older[note.split("(", 1)[0].strip() or "（未知工具）"] += 1
            merged += 1
            lines.pop(0)
        parts = [DIGEST_HEAD.format(folded=self.folded)]
        if merged:
            tally = "、".join(f"{name} ×{count}" for name, count in older.most_common())
            parts.append(f"最早的 {merged} 轮合计：{tally}")
        parts.extend(lines)
        parts.append(DIGEST_TAIL)
        return "\n".join(parts)
