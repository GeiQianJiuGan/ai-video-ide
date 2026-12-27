"""「当前生效」那张表：把散在各处的配置合起来说一遍（`GET /settings/effective`）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings


def rows_of(client: TestClient) -> dict[str, dict]:
    resp = client.get("/api/v1/settings/effective")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["note"], "要说清这张表说的是「没单独选过的工程」"
    return {row["id"]: row for row in body["rows"]}


def test_a_bare_machine_says_what_is_missing_without_failing(client: TestClient) -> None:
    rows = rows_of(client)
    assert list(rows) == ["video.image2video", "video.first_last_frame", "image", "audio", "llm"]
    r2v = rows["video.image2video"]
    assert r2v["provider"] and r2v["bound_label"] == "预设" and r2v["ready"] is False
    assert r2v["issue"]["title"] == "还没有选生成预设" and r2v["issue"]["suggestions"]
    assert r2v["where"]["page"] == "presets"
    for optional in ("image", "audio", "llm"):
        assert rows[optional]["optional"] is True, "没配这几条不是故障：手动那条路走得通"
        assert rows[optional]["issue"]["suggestions"]


def test_each_route_shows_what_it_binds(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "video_provider", "http_api")
    monkeypatch.setattr(settings, "video_base_url", "http://127.0.0.1:9100/")
    row = rows_of(client)["video.image2video"]
    assert (row["bound_label"], row["target"], row["ready"]) == (
        "地址",
        "http://127.0.0.1:9100",
        True,
    )
    assert row["provider_source"] == "settings" and row["slots"]["image"] is None

    monkeypatch.setattr(settings, "video_provider", "tela")
    monkeypatch.setattr(settings, "tela_base_url", "http://127.0.0.1:8190")
    monkeypatch.setattr(settings, "tela_flf_recipe", "fl2va-8step")
    rows = rows_of(client)
    r2v, flf = rows["video.image2video"], rows["video.first_last_frame"]
    assert r2v["bound_label"] == "配方" and r2v["bound"].startswith("不用配方") and r2v["ready"]
    assert flf["bound"] == "首尾帧 8 步（FL2VA）" and "shift=6/3" in flf["bound_detail"]
    assert flf["where"]["page"] == "tela" and flf["slots"]["video"] == 3


def test_status_bar_shows_tela_only_when_it_is_in_use(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [d["name"] for d in client.get("/api/v1/system/deps").json()]
    assert "tela" not in names, "没配 tela 的机器上状态条一个字不变"
    monkeypatch.setattr(settings, "video_provider", "tela")
    deps = {d["name"]: d for d in client.get("/api/v1/system/deps").json()}
    assert deps["tela"]["ok"] is False and "地址" in deps["tela"]["detail"]
