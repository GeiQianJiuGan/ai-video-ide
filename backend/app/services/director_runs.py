"""AI 导演的后台运行：一轮协作不再绑在一条 HTTP 连接上。

以前 `POST /director/chat/stream` 那条 SSE 连接**就是**这一轮协作本身：刷新页面、网络抖一下、
反代掐掉一条安静太久的连接，agent 循环就跟着被取消，已经转了几十轮攒出来的提案一条都没落成
记录。而长任务恰恰最容易遇上这些事——它要跑几十分钟。

还有一件更隐蔽的事：访问中间件给每个**改写类请求**（非 GET）整程持有工程级的锁
（`core/access_middleware.py`）。那条 POST 流开着的几十分钟里，这个工程上任何别的改写请求
（手动改个镜头标题、入队生成）都排在它后面干等。

所以一轮协作现在是一个**后台 asyncio 任务**（照 `services/creation.py` 与生成队列 pump 的
老作风）：

  · `launch()` 起任务，**立刻返回**——发起它的那条 POST 只持锁一瞬间；
  · `follow()` 订阅它的事件。是只读的 GET 流，不持工程锁；断了随时带着 `after` 回来续看，
    一个字都不丢；没人看的时候任务照跑；
  · `stop()`   取消任务。**停不是失败**：已经说过的话与攒出的提案先落成记录再收尾
    （以前点「停」那一轮什么都不落，界面只能挂一句「刷新会丢」）。

三条边界：

  1. **一个工程同一时间只有一轮在跑**。两轮同时攒提案，待审列表就对不上是哪一轮的了。
  2. **事件日志只在内存里**，跟着这一轮活：它是「正在发生什么」的直播，不是档案。
     档案是收尾时落的 `DirectorTurn`（怎么收的尾也写在那条 assistant 记录里），所以
     「没人在看的时候它跑完了 / 断了」之后再打开，界面照历史就能说清发生过什么。
     进程被强杀时在途的这一轮会丢——正常退出、关工程都会先停下它并落记录。
  3. **这一层不知道协作怎么做**：事件由 `services/director.py::_drive()` 产出，这里只管
     「任务活着、事件存着、订阅者拿得到」。于是「提案不落库」「落库只走 `apply()`」那些
     边界一条都没有多出第二份实现。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.core.ids import new_id
from app.core.logging import get_logger
from app.persistence.models import utc_now

log = get_logger("director.runs")

#: 订阅者安静这么久就发一次心跳。长任务里模型一「想」就是几分钟，一个字节都不往外走的
#: 连接会被反代当成死连接掐掉（nginx 默认 60 秒）。
HEARTBEAT_SECONDS = 15.0

#: 收尾事件。**二者互斥且必有其一**——`follow()` 靠它知道这一轮讲完了。
TERMINAL = ("done", "error")

#: 一轮在界面上显示的那句话最多留多少字（「正在处理：……」）。
MESSAGE_PREVIEW = 80


@dataclass(eq=False, slots=True)
class Run:
    """一轮在跑（或刚跑完）的协作。"""

    id: str
    pid: str
    #: 用户那句话的开头，给界面的「正在处理：……」用。
    message: str
    scope: str
    started_at: str
    #: running / done / stopped / error
    status: str = "running"
    finished_at: str | None = None
    #: 走到第几轮往返、上限是几轮、已经攒了几条提案。从事件里顺手数出来的，不另算一遍。
    rounds: int = 0
    limit: int = 0
    ops: int = 0
    #: 线上形状的事件日志：`{"seq", "event", "data"}`，`seq` 从 1 起、连续。
    events: list[dict[str, Any]] = field(default_factory=list)
    task: asyncio.Task[None] | None = None
    #: 收尾那几步（落记录 / 免确认落库）已经开始。此后不再接受取消（见 `stop()`）：
    #: 写到一半被掐断，记录会只剩半截。
    finalizing: bool = False
    _waiters: set[asyncio.Future[None]] = field(default_factory=set)

    @property
    def running(self) -> bool:
        return self.status == "running"

    def push(self, event: str, data: dict[str, Any]) -> None:
        """追加一条事件并叫醒所有订阅者。**同步的**——日志的顺序就是调用的顺序。"""
        if not self.running:
            return  # 收尾事件之后不再有别的事件
        self.events.append({"seq": len(self.events) + 1, "event": event, "data": data})
        if event == "round":
            self.rounds = int(data.get("n") or self.rounds)
            self.limit = int(data.get("limit") or self.limit)
        elif event == "op":
            self.ops += 1
        elif event in TERMINAL:
            if event == "error":
                self.status = "error"
            else:
                self.status = "stopped" if data.get("stopped") else "done"
            self.finished_at = utc_now()
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)
        self._waiters.clear()

    async def wait(self, seconds: float) -> bool:
        """等下一条事件。回 `False` = 等满了 `seconds` 秒还没有（调用方该发心跳了）。"""
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            await asyncio.wait_for(waiter, seconds)
            return True
        except TimeoutError:
            return False
        finally:
            self._waiters.discard(waiter)

    def snapshot(self) -> dict[str, Any]:
        """对外的形状。**不带事件**——事件走 `follow()`。"""
        return {
            "id": self.id,
            "status": self.status,
            "message": self.message,
            "scope": self.scope,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "rounds": self.rounds,
            "limit": self.limit,
            "ops": self.ops,
            #: 日志现在有几条。续看时带着它当 `after`，就只收之后的。
            "seq": len(self.events),
        }


#: 事件源：给它这一轮的 `Run`，它一条条吐线上形状的事件（`{"event", "data"}`），
#: 以一条 `done` 或 `error` 收尾。实现在 `services/director.py::_drive()`。
Drive = Callable[[Run], AsyncIterator[dict[str, Any]]]


def _coalesce(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """回放积压的事件时，把连在一起的文字增量并成一条。

    模型写字是一个 token 一条 `delta`；晚来的订阅者（刷新页面、断线重连）不需要把那几千条
    原样再收一遍——并起来之后文字一个不少，`seq` 取最后那条的，续看的位置照旧对得上。
    **不改日志里的原条目**：别的订阅者可能正读到一半。
    """
    out: list[dict[str, Any]] = []
    for item in batch:
        last = out[-1] if out else None
        if item["event"] == "delta" and last is not None and last["event"] == "delta":
            text = str(last["data"].get("text") or "") + str(item["data"].get("text") or "")
            out[-1] = {"seq": item["seq"], "event": "delta", "data": {"text": text}}
        else:
            out.append(item)
    return out


class DirectorRunService:
    def __init__(self) -> None:
        #: pid → 最近那一轮：在跑的，或者刚收尾、日志还留着给晚到的订阅者。
        #: 下一轮开始、工程关闭时才换掉——所以每个打开的工程最多占一轮的内存。
        self._runs: dict[str, Run] = {}

    # --- 查询 ---

    def current(self, pid: str) -> Run | None:
        """这个工程**正在跑**的那一轮。跑完了的不算。"""
        run = self._runs.get(pid)
        return run if run is not None and run.running else None

    def snapshot(self, pid: str) -> dict[str, Any] | None:
        """`GET /director` 的 `run` 块：有一轮在跑就给它的进度，没有就是 `None`。

        只报在跑的：跑完的那一轮已经落成 `DirectorTurn` 了，历史才是它的真源。
        """
        run = self.current(pid)
        return run.snapshot() if run is not None else None

    def get(self, pid: str, rid: str) -> Run:
        run = self._runs.get(pid)
        if run is None or run.id != rid:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "这一轮协作已经不在了",
                f"run_id = {rid}。后端重启过，或者在它之后又开了新的一轮。",
                ["刷新协作栏：已经落成记录的对话与提案都还在", "需要的话把要求再说一次"],
                {"run_id": rid},
            )
        return run

    def require_idle(self, pid: str) -> None:
        """一个工程同一时间只跑一轮。有一轮在跑时说清它走到哪了、怎么办。"""
        run = self.current(pid)
        if run is None:
            return
        raise AppError(
            ErrorCode.CONFLICT,
            "AI 导演还在处理上一句话",
            f"这个工程有一轮协作正在后台跑（第 {run.rounds} 轮往返，已攒 {run.ops} 条提案）。"
            "同一时间只跑一轮——两轮一起攒提案，待审列表就对不上是哪一轮的了。",
            [
                "等它跑完：进度在协作栏里实时显示，刷新页面也接得上",
                "或先点「停」——已经产出的提案会保留下来",
                "手动编辑不受影响，流程图上随时可以改",
            ],
            {"run_id": run.id},
        )

    # --- 起 / 跟 / 停 ---

    def launch(self, pid: str, drive: Drive, *, message: str, scope: str) -> Run:
        """起一轮后台协作。**同步的**：查占用与登记之间没有 await，两个并发请求抢不到同一格。"""
        self.require_idle(pid)
        run = Run(
            id=new_id("director_run"),
            pid=pid,
            message=message[:MESSAGE_PREVIEW],
            scope=scope,
            started_at=utc_now(),
        )
        self._runs[pid] = run
        run.task = asyncio.create_task(self._work(run, drive), name=f"director-run-{run.id}")
        log.info("director.run_started", project_id=pid, run_id=run.id, scope=scope)
        return run

    async def _work(self, run: Run, drive: Drive) -> None:
        # 任务继承了发起它的那个请求的上下文；那条请求的 If-Match 不该跟到后台写入上
        # （照 `creation.spawn` 的老规矩）。
        from app.services.access import expected_revision

        expected_revision.set(None)
        try:
            async for event in drive(run):
                run.push(str(event["event"]), event["data"])
        except asyncio.CancelledError:
            # 事件源自己会接住取消并落记录（停不是失败）。走到这里说明连那几步收尾都被
            # 打断了——进程正在退出。
            log.warning("director.run_interrupted", project_id=run.pid, run_id=run.id)
        except Exception as exc:  # noqa: BLE001 —— 归一成四要素，绝不静默
            log.error(
                "director.run_crashed",
                project_id=run.pid,
                run_id=run.id,
                error=f"{type(exc).__name__}: {exc}",
            )
            run.push("error", {"error": _crashed(f"{type(exc).__name__}: {exc}").to_dict()})
        finally:
            if run.running:
                # 没有收尾事件就结束了：补一条。订阅者不能永远等下去。
                run.push("error", {"error": _crashed("这一轮没有等到收尾就结束了。").to_dict()})
            log.info(
                "director.run_finished",
                project_id=run.pid,
                run_id=run.id,
                status=run.status,
                rounds=run.rounds,
                ops=run.ops,
            )

    async def follow(self, pid: str, rid: str, after: int = 0) -> AsyncIterator[dict[str, Any]]:
        """订阅一轮的事件：先回放 `after` 之后已经发生的，再跟着直播，直到收尾事件。

        每条是 `{"seq", "event", "data"}`。安静太久时吐一条 `ping`（**不进日志**，只为了
        让这条连接上有字节在走）。断线重连时带上最后收到的 `seq` 当 `after`。

        `after` 已经越过收尾事件（那一轮早讲完了）时什么都不吐就结束——调用方照历史对齐即可。
        """
        run = self.get(pid, rid)
        # 序号比日志还长（调用方拿着别的一轮的序号来了）就从日志末尾算起——
        # 不夹住的话之后的新事件会一直落在它「已经看过」的那一段里，永远等不到。
        cursor = min(max(0, int(after)), len(run.events))
        replay = True
        while True:
            batch = run.events[cursor:]
            if batch:
                cursor += len(batch)
                # 只有第一批是「积压」：之后都是刚发生的，原样给。
                for item in _coalesce(batch) if replay else batch:
                    yield item
                replay = False
                if batch[-1]["event"] in TERMINAL:
                    return
                continue
            replay = False
            if not run.running:
                return
            if not await run.wait(HEARTBEAT_SECONDS):
                yield {"seq": cursor, "event": "ping", "data": {}}

    def cancel(self, pid: str, rid: str | None = None) -> bool:
        """请这一轮停下。**同步、不等它收尾**——给不能再 await 的地方用（断开的连接正在
        被取消的那个作用域里）。回 `True` = 真的发出了取消。

        收尾那几步已经开始时不取消（见 `Run.finalizing`）：它马上就自己讲完了。
        """
        run = self.current(pid)
        if run is None or (rid is not None and run.id != rid):
            return False
        if run.finalizing or run.task is None or run.task.done():
            return False
        run.task.cancel()
        return True

    async def stop(self, pid: str, rid: str | None = None) -> dict[str, Any] | None:
        """停下这一轮并等它把记录落完。回停下之后的快照；本来就没有在跑的回 `None`。

        用 `asyncio.wait` 而不是直接 await 那个任务：等的人（一条 HTTP 请求）自己被取消时，
        不该连带把正在落记录的任务再取消一次。
        """
        run = self._runs.get(pid)
        if run is None or (rid is not None and run.id != rid):
            return None
        self.cancel(pid, run.id)
        if run.task is not None and not run.task.done():
            await asyncio.wait({run.task})
        return run.snapshot()

    async def stop_project(self, pid: str) -> None:
        """工程要关了：先停下它那一轮（落记录要用的库这时还开着），再把日志放掉。"""
        await self.stop(pid)
        self._runs.pop(pid, None)

    async def shutdown(self) -> None:
        for pid in list(self._runs):
            await self.stop_project(pid)


def _crashed(detail: str) -> AppError:
    return AppError(
        ErrorCode.INTERNAL,
        "这一轮意外中断了",
        detail,
        [
            "刷新协作栏：已经落成记录的对话与提案都还在",
            "把要求再说一次；持续如此请查看后端日志 .runtime/logs",
            "手动路径不依赖 LLM，流程图上随时可以接着做",
        ],
    )


director_runs = DirectorRunService()
