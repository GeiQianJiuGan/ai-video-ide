"""AI 导演的后台运行：一轮协作不绑在一条 HTTP 连接上（`services/director_runs.py`）。

这个文件盯的是**长任务那几条边界**，不是「AI 说得好不好」：

  1. **没人在看它也跑得完**：`POST /director/runs` 立刻返回，那一轮在后台跑完、
     落成和以前一模一样的记录——从头到尾没有一条连接跟着它；
  2. **断了能续看**：`GET …/events?after=N` 先回放 N 之后已经发生的，再跟到收尾；
     每帧带 `id:` 序号，文字增量在回放时并成一条但一个字不少；
  3. **停不是失败**：`POST …/stop` 之后已经攒出的提案照旧落成记录（以前点「停」什么都不落）；
     免确认模式开着也**不**顺手落库——喊停的意思就是别再往下写了；
  4. **一个工程同一时间只跑一轮**：第二轮是 `CONFLICT` 四要素，不是两轮搅在一起；
  5. **怎么收的尾写进记录**：停下 / 出错都记在那条 assistant 记录上，没人看的时候它结束了，
     再打开照历史也说得清；
  6. **关工程 / 清空记录都先停下在途的那一轮**，不留一个往已关的库里写东西的任务。

LLM 一律 monkeypatch 掉。「模型正在想」用一个 `asyncio.Event` 卡住某一轮来模拟。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai.llm import client as llm
from app.ai.llm import protocols
from app.core.config import settings
from app.services import director_runs as runs_module
from app.services.director_runs import Run, director_runs
from tests.conftest import error_of
from tests.test_director_agent import call, scene, use_fake_llm

API = "/api/v1"

#: 两轮就讲完的一段：先提一条，再收尾。
TWO_ROUNDS: list[dict[str, Any]] = [
    {"content": "先加一幕。", "tool_calls": [call("add_scene", title="雨夜追车", why="缺动作戏")]},
    {"content": "提了一条：加一幕雨夜追车。", "tool_calls": []},
]


def use_gated_llm(
    monkeypatch: pytest.MonkeyPatch, rounds: list[dict[str, Any]], hold_at: int = 2
) -> asyncio.Event:
    """把两条路一起换掉，并让第 `hold_at` 次问模型卡在一个事件上——模拟「模型正在想」。

    回那个事件：测试用 `client.portal.call(gate.set)` 放行（任务跑在 TestClient 的事件循环里）。
    """
    use_fake_llm(monkeypatch, rounds)
    real = llm.complete_tools
    gate = asyncio.Event()
    asked: list[int] = []

    async def held(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        asked.append(1)
        if len(asked) == hold_at:
            await gate.wait()
        return await real(messages, tools)

    async def fake_stream(
        messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        for event in protocols.one_chunk(await llm.complete_tools(messages, tools)):
            yield event

    monkeypatch.setattr(llm, "complete_tools", held)
    monkeypatch.setattr(llm, "stream_tools", fake_stream)
    return gate


def use_instant_llm(monkeypatch: pytest.MonkeyPatch, rounds: list[dict[str, Any]]) -> None:
    """不卡任何一轮：`hold_at=0` 永远对不上。"""
    use_gated_llm(monkeypatch, rounds, hold_at=0)


def start(client: TestClient, pid: str, message: str = "加一幕雨夜追车") -> dict[str, Any]:
    resp = client.post(f"{API}/projects/{pid}/director/runs", json={"message": message})
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


def follow(client: TestClient, pid: str, rid: str, after: int = 0) -> list[tuple[int, str, Any]]:
    """把一轮的事件按 `(seq, event, data)` 收下来。TestClient 等流收尾才返回。"""
    url = f"{API}/projects/{pid}/director/runs/{rid}/events"
    with client.stream("GET", url, params={"after": after}) as resp:
        assert resp.status_code == 200, resp.read()
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers.get("x-accel-buffering") == "no"
        out: list[tuple[int, str, Any]] = []
        seq, name = 0, ""
        for raw in resp.iter_lines():
            line = raw.rstrip("\r")
            if line.startswith("id:"):
                seq = int(line[3:].strip())
            elif line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                out.append((seq, name, json.loads(line[5:].strip())))
    return out


def history(client: TestClient, pid: str) -> dict[str, Any]:
    resp = client.get(f"{API}/projects/{pid}/director")
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def until(
    client: TestClient, pid: str, ready: Callable[[dict[str, Any] | None], bool]
) -> dict[str, Any]:
    """轮询 `GET /director` 直到 `run` 块满足条件。回那一刻的整份历史。"""
    body: dict[str, Any] = {}
    for _ in range(1000):
        body = history(client, pid)
        if ready(body["run"]):
            return body
        time.sleep(0.01)
    pytest.fail(f"等不到想要的运行状态：{body.get('run')}")


def settle(client: TestClient, pid: str) -> dict[str, Any]:
    """等后台那一轮讲完（`run` 块归零）。"""
    return until(client, pid, lambda run: run is None)


def test_a_run_finishes_with_nobody_watching(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """起一轮之后**一条连接都不跟**：它照样跑完，落的记录和以前流式那条一模一样。"""
    scene(client, pid, "第一幕")
    use_instant_llm(monkeypatch, TWO_ROUNDS)

    started = start(client, pid)
    # 立刻返回：那一轮的 id + 刚落下的那条 user 记录（界面不用为了画出自己那句话再拉一遍）
    assert started["run"]["id"].startswith("drn_")
    assert started["run"]["status"] == "running"
    assert started["turn"]["role"] == "user"
    assert started["turn"]["content"]["text"] == "加一幕雨夜追车"

    body = settle(client, pid)
    assert [t["role"] for t in body["turns"]] == ["user", "assistant", "proposal"]
    said = body["turns"][1]["content"]
    assert "先加一幕。" in said["text"] and "提了一条" in said["text"]
    assert "ended" not in said, "正常说完不写 ended——没什么要交代的"
    assert len(body["turns"][2]["content"]["ops"]) == 1
    # 提案照旧一行库都不改
    assert len(client.get(f"{API}/projects/{pid}/scenes").json()) == 1


def test_events_can_be_replayed_and_resumed(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """晚到的订阅者从头回放、带着 `after` 的只收之后的；序号连续，收尾事件必有其一。"""
    use_instant_llm(monkeypatch, TWO_ROUNDS)
    rid = start(client, pid)["run"]["id"]
    settle(client, pid)

    events = follow(client, pid, rid)
    kinds = [name for _, name, _ in events]
    assert kinds == ["round", "delta", "tool", "op", "tool", "round", "delta", "done"], kinds
    seqs = [seq for seq, _, _ in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "序号必须严格递增"
    done = events[-1][2]
    assert done["ended"] == "done" and done["rounds"] == 2 and len(done["ops"]) == 1
    assert [t["role"] for t in done["turns"]] == ["assistant", "proposal"]

    # 从第一条提案之后续看：只收之后的，一条不重复
    after = next(seq for seq, name, _ in events if name == "op")
    tail = follow(client, pid, rid, after=after)
    assert [seq for seq, _, _ in tail] == [seq for seq in seqs if seq > after]
    assert tail[-1][1] == "done"

    # 已经越过收尾事件：什么都不吐就结束（照历史对齐即可），不报错、也不挂住
    assert follow(client, pid, rid, after=seqs[-1]) == []


def test_reattaching_mid_run_sees_what_already_happened(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刷新页面那一下：`GET /director` 的 `run` 块说「有一轮在跑、走到哪了」，接回去不丢东西。"""
    gate = use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    rid = start(client, pid)["run"]["id"]

    # 第二轮卡在「模型正在想」。这时刷新页面：历史里只有那句 user，但 run 块说得清在跑什么
    body = until(client, pid, lambda run: bool(run) and run["rounds"] == 2)
    run = body["run"]
    assert run["id"] == rid and run["status"] == "running"
    assert run["ops"] == 1 and run["limit"] == settings.director_max_rounds
    assert run["message"] == "加一幕雨夜追车"
    assert [t["role"] for t in body["turns"]] == ["user"], "在途的那一轮还没落成记录"

    client.portal.call(gate.set)
    events = follow(client, pid, rid)  # 接回去：从头回放，第一轮攒的那条提案还在
    assert [name for _, name, _ in events if name in ("op", "done")] == ["op", "done"]
    assert settle(client, pid)["turns"][-1]["role"] == "proposal"


def test_stop_keeps_what_it_already_proposed(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点「停」：已经说过的话与攒出的提案**落成记录**——以前这一轮什么都不落。"""
    scene(client, pid, "第一幕")
    use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    rid = start(client, pid)["run"]["id"]
    until(client, pid, lambda run: bool(run) and run["rounds"] == 2)

    resp = client.post(f"{API}/projects/{pid}/director/runs/{rid}/stop")
    assert resp.status_code == 200, resp.text
    assert resp.json()["run"]["status"] == "stopped"

    body = history(client, pid)
    assert body["run"] is None
    assert [t["role"] for t in body["turns"]] == ["user", "assistant", "proposal"]
    assert body["turns"][1]["content"]["ended"] == "stopped", "怎么收的尾要写进记录"
    assert "先加一幕。" in body["turns"][1]["content"]["text"]
    assert len(body["turns"][2]["content"]["ops"]) == 1
    assert len(client.get(f"{API}/projects/{pid}/scenes").json()) == 1

    # 订阅者看到的收尾是 done（停不是失败），不是 error
    events = follow(client, pid, rid)
    assert events[-1][1] == "done" and events[-1][2]["stopped"] is True
    assert events[-1][2]["ended"] == "stopped"
    assert not [1 for _, name, _ in events if name == "error"]

    # 幂等：它已经停了再停一次、或者拿一个不认识的 id，都不是报错
    again = client.post(f"{API}/projects/{pid}/director/runs/{rid}/stop")
    assert again.status_code == 200 and again.json()["run"]["status"] == "stopped"
    ghost = client.post(f"{API}/projects/{pid}/director/runs/drn_nope/stop")
    assert ghost.status_code == 200 and ghost.json()["run"] is None


def test_stop_does_not_auto_apply(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """免确认模式开着，被停下的那一轮也**不**顺手落库：喊停的意思就是别再往下写了。"""
    monkeypatch.setattr(settings, "director_auto_apply", True)
    use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    rid = start(client, pid)["run"]["id"]
    until(client, pid, lambda run: bool(run) and run["rounds"] == 2)
    assert client.post(f"{API}/projects/{pid}/director/runs/{rid}/stop").status_code == 200

    body = history(client, pid)
    assert [t["role"] for t in body["turns"]] == ["user", "assistant", "proposal"]
    assert client.get(f"{API}/projects/{pid}/scenes").json() == [], "停下的那几条只是提案"
    assert follow(client, pid, rid)[-1][2]["auto_applied"] is False


def test_only_one_run_per_project(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有一轮在跑时再起一轮：四要素 `CONFLICT`，说清它走到哪了、怎么办——不是两轮搅在一起。"""
    gate = use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    rid = start(client, pid)["run"]["id"]
    until(client, pid, lambda run: bool(run) and run["rounds"] == 2)

    for path in ("runs", "chat", "chat/stream"):
        resp = client.post(f"{API}/projects/{pid}/director/{path}", json={"message": "再加一幕"})
        assert resp.status_code == 409, f"{path}: {resp.text}"
        err = error_of(resp)
        assert err["code"] == "CONFLICT" and err["related_ids"]["run_id"] == rid
        assert any("停" in s for s in err["suggestions"])
    # 被拒的那几次一条 user 记录都没多落
    assert [t["role"] for t in history(client, pid)["turns"]] == ["user"]

    client.portal.call(gate.set)
    settle(client, pid)
    # 跑完之后就能起下一轮了
    assert start(client, pid, "再加一幕")["run"]["id"] != rid
    settle(client, pid)


def test_unknown_run_is_a_structured_error_before_the_stream_opens(
    client: TestClient, pid: str
) -> None:
    """不认识的 run id：开流之前给四要素（不是一个 200 然后挂住）。"""
    resp = client.get(f"{API}/projects/{pid}/director/runs/drn_nope/events")
    assert resp.status_code == 404
    assert not resp.headers["content-type"].startswith("text/event-stream")
    assert error_of(resp)["related_ids"]["run_id"] == "drn_nope"


def test_start_checks_come_before_the_task(client: TestClient, pid: str) -> None:
    """能先报的错在任务起来之前报：空消息 422、没配 LLM 503，都不留下一条 user 记录。"""
    empty = client.post(f"{API}/projects/{pid}/director/runs", json={"message": "  "})
    assert empty.status_code == 422 and error_of(empty)["title"] == "说点什么"
    no_llm = client.post(f"{API}/projects/{pid}/director/runs", json={"message": "加一幕"})
    assert no_llm.status_code == 503
    assert any("手动" in s for s in error_of(no_llm)["suggestions"])
    body = history(client, pid)
    assert body["turns"] == [] and body["run"] is None


def test_closing_the_project_stops_the_run_and_keeps_its_record(
    client: TestClient, pid: str, project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关工程时在途的那一轮先停下并落记录——不留一个往已关的库里写东西的任务。"""
    use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    start(client, pid)
    until(client, pid, lambda run: bool(run) and run["rounds"] == 2)

    assert client.post(f"{API}/projects/{pid}/close").status_code == 204
    assert director_runs.current(pid) is None

    reopened = client.post(f"{API}/projects/open", json={"dir": str(project_dir)})
    assert reopened.status_code == 200, reopened.text
    body = history(client, pid)
    assert body["run"] is None
    assert [t["role"] for t in body["turns"]] == ["user", "assistant", "proposal"]
    assert body["turns"][1]["content"]["ended"] == "stopped"


def test_clearing_stops_the_run_first(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清空记录时有一轮在跑：先停下它，不然它收尾时会往刚清空的记录里再写两条。"""
    use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)
    start(client, pid)
    until(client, pid, lambda run: bool(run) and run["rounds"] == 2)

    assert client.delete(f"{API}/projects/{pid}/director").status_code == 204
    body = history(client, pid)
    assert body["turns"] == [] and body["run"] is None


def test_the_compat_stream_stops_its_run_when_the_connection_drops(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /chat/stream` 那条连接就是那一轮的命：连接断了它停下，但已经产出的照旧落成记录。

    TestClient 模拟不了「读到一半断开」，所以直接在应用的事件循环里把那个生成器关掉。
    """
    from app.services.director import director

    use_gated_llm(monkeypatch, TWO_ROUNDS, hold_at=2)

    async def drop_midway() -> str:
        started = await director.start_run(pid, "加一幕雨夜追车")
        rid = str(started["run"]["id"])
        stream = director.chat_stream(pid, rid)
        async for item in stream:
            if item["event"] == "op":  # 第一条提案到了，然后连接断了
                break
        await stream.aclose()
        run = director_runs.get(pid, rid)
        assert run.task is not None
        await asyncio.wait({run.task})
        return rid

    rid = client.portal.call(drop_midway)
    body = history(client, pid)
    assert body["run"] is None
    assert [t["role"] for t in body["turns"]] == ["user", "assistant", "proposal"]
    assert body["turns"][1]["content"]["ended"] == "stopped"
    assert follow(client, pid, rid)[-1][2]["stopped"] is True


async def test_a_quiet_run_sends_heartbeats(monkeypatch: pytest.MonkeyPatch) -> None:
    """模型一「想」就是几分钟：订阅者那条连接上得有字节在走，不然反代会把它当死连接掐掉。

    心跳**不进日志**（它不是事件），所以续看的序号不受它影响。
    """
    monkeypatch.setattr(runs_module, "HEARTBEAT_SECONDS", 0.01)
    release = asyncio.Event()

    async def drive(_run: Run) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "round", "data": {"n": 1, "limit": 3}}
        await release.wait()
        yield {"event": "done", "data": {"turns": [], "ops": []}}

    run = director_runs.launch("prj_quiet", drive, message="想很久", scope="flow")
    try:
        seen: list[str] = []
        async for item in director_runs.follow("prj_quiet", run.id):
            seen.append(item["event"])
            if seen.count("ping") == 2:
                release.set()
        # 心跳夹在哪儿看时钟（Windows 的定时器粒度有十几毫秒），所以只盯真正的事件顺序
        assert [name for name in seen if name != "ping"] == ["round", "done"]
        assert seen.count("ping") >= 2
        assert [e["event"] for e in run.events] == ["round", "done"], "心跳不进日志"
        assert run.status == "done" and run.rounds == 1 and run.limit == 3
    finally:
        await director_runs.stop_project("prj_quiet")


async def test_a_crashing_run_still_ends_with_an_error_event() -> None:
    """事件源自己炸了：订阅者拿到一条四要素 `error` 收尾，不会永远等下去。"""

    async def drive(_run: Run) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "round", "data": {"n": 1, "limit": 3}}
        raise RuntimeError("炸了")

    run = director_runs.launch("prj_crash", drive, message="x", scope="flow")
    try:
        events = [item async for item in director_runs.follow("prj_crash", run.id)]
        assert [e["event"] for e in events] == ["round", "error"]
        err = events[-1]["data"]["error"]
        assert {"code", "title", "detail", "suggestions"} <= set(err) and err["suggestions"]
        assert run.status == "error"
    finally:
        await director_runs.stop_project("prj_crash")


async def test_a_cursor_past_the_end_still_sees_what_happens_next() -> None:
    """拿着一个比日志还长的序号来续看（比如上一轮的序号）：从日志末尾算起，之后的事件照收。

    不夹住的话新事件会一直落在它「已经看过」的那一段里——订阅者永远等不到收尾。
    """
    release = asyncio.Event()

    async def drive(_run: Run) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "round", "data": {"n": 1, "limit": 3}}
        await release.wait()
        yield {"event": "done", "data": {"turns": [], "ops": []}}

    run = director_runs.launch("prj_cursor", drive, message="x", scope="flow")
    try:
        await asyncio.sleep(0)  # 让任务先把第一条事件吐出来
        stream = director_runs.follow("prj_cursor", run.id, after=999)
        release.set()
        events = [item["event"] async for item in stream if item["event"] != "ping"]
        assert events == ["done"]
    finally:
        await director_runs.stop_project("prj_cursor")
