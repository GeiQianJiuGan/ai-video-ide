"""「默认预设」那张表（`presets.purposes()`，`GET /settings/presets` 的 `purposes`）。

应用级「每种用途用哪一份图」以前有三个入口、六个格子，视频那一族还分「共用 / R2V / 首尾帧」
三格互相覆盖。现在界面上只有这一张表：每种用途一行、一个下拉。这个文件盯三件事：

  1. **表说的就是解析出来的事实**：`effective` 与路由层 / 二次处理真正提交的那一份逐格相同；
  2. **留空沿用谁、沿用的那份干不干得了这件事，都说出来**（硬约束 4）；
  3. **老配置不坏**：旧版的「R2V 单独默认」照旧排在前面生效，表上如实显示并指路。
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.generation.providers import presets
from app.services import refine, route
from tests.conftest import write_preset
from tests.test_route import API, patch_settings, preset_graph


def rows_of(client: TestClient) -> dict[str, dict[str, Any]]:
    resp = client.get(f"{API}/settings/presets")
    assert resp.status_code == 200, resp.text
    return {row["id"]: row for row in resp.json()["purposes"]["rows"]}


def test_one_row_per_purpose_and_blank_rows_inherit(client: TestClient) -> None:
    full = write_preset("首尾帧都标了", preset_graph())
    plain = write_preset("只有提示词", preset_graph(flf=False))

    rows = rows_of(client)
    assert list(rows) == ["r2v", "flf", "refine", "image", "audio"]
    assert [rows[k]["key"] for k in rows] == [
        "video.preset",
        "video.flf_preset",
        "refine.preset",
        "image.preset",
        "audio.preset",
    ]
    assert not rows["r2v"]["ready"] and "还没选" in rows["r2v"]["issue"]
    # 候选只列干得了这件事的图：就绪判断来自 inspect()，这里不另算
    assert set(rows["r2v"]["options"]) == {full, plain}
    assert rows["flf"]["options"] == [full]
    assert [rows[k]["inherits"] for k in rows] == [False, True, True, False, False]

    # 只填「普通镜头」一行：衔接与转场沿用它，而且真能用
    patch_settings(client, {"video.preset": full})
    rows = rows_of(client)
    assert (rows["r2v"]["value"], rows["r2v"]["ready"]) == (full, True)
    flf = rows["flf"]
    assert (flf["value"], flf["fallback"], flf["effective"], flf["ready"]) == ("", full, full, True)
    assert flf["issue"] == ""
    # 表说的就是事实：与路由层、二次处理真正提交的那一份逐格相同
    assert rows["r2v"]["effective"] == route.app_preset_of("image2video")
    assert flf["effective"] == route.app_preset_of("first_last_frame")
    assert rows["refine"]["effective"] == refine.preset_of("upscale") == full
    # 沿用得到一份图，但那份图没有源视频入口：说清缺什么、怎么办
    assert not rows["refine"]["ready"]
    assert (
        "AIVS_SOURCE_VIDEO" in rows["refine"]["issue"] and "单独选一份" in rows["refine"]["issue"]
    )

    # 沿用的那份干不了衔接：不是「没选」，是「这份不行」
    patch_settings(client, {"video.preset": plain})
    flf = rows_of(client)["flf"]
    assert (flf["effective"], flf["ready"]) == (plain, False)
    assert "AIVS_FIRST_FRAME" in flf["issue"] and "单独选一份" in flf["issue"]


def test_legacy_role_default_still_wins_and_the_table_says_so(client: TestClient) -> None:
    """旧版的 `video.r2v_preset` 排在共用那一格前面——解析顺序一个字没改，表上如实显示。"""
    old = write_preset("旧的 R2V 默认", preset_graph())
    new = write_preset("共用那份", preset_graph())
    patch_settings(client, {"video.preset": new, "video.r2v_preset": old})

    resp = client.get(f"{API}/settings/presets").json()
    r2v = next(r for r in resp["purposes"]["rows"] if r["id"] == "r2v")
    assert r2v["value"] == old == route.app_preset_of("image2video")
    assert r2v["clears"] == ["video.r2v_preset"], "在这一行重选时要顺手清掉的老格子"
    assert any("旧版" in note for note in resp["purposes"]["notes"])

    # 界面在这一行重选 = 写共用那一格 + 清掉老格子：之后只剩一格，提示也没了
    patch_settings(client, {"video.preset": new, "video.r2v_preset": None})
    resp = client.get(f"{API}/settings/presets").json()
    assert resp["purposes"]["notes"] == []
    assert presets.purpose_preset("r2v") == new


def test_a_deleted_preset_is_named_not_hidden(client: TestClient) -> None:
    patch_settings(client, {"image.preset": "已经删掉的那份"})
    image = rows_of(client)["image"]
    assert (image["value"], image["ready"]) == ("已经删掉的那份", False)
    assert "不在预设目录里" in image["issue"]


def test_preset_keys_are_marked_as_managed_by_the_table(client: TestClient) -> None:
    """六个「用哪一份预设」的键不再画成手填文本框：设置页照 `managed` 把它们交给那张表。"""
    fields = {f["key"]: f for f in client.get(f"{API}/settings").json()["fields"]}
    managed = sorted(k for k, f in fields.items() if f["managed"] == "presets")
    assert managed == [
        "audio.preset",
        "image.preset",
        "refine.preset",
        "video.flf_preset",
        "video.preset",
        "video.r2v_preset",
    ]
    assert fields["video.provider"]["managed"] == ""
