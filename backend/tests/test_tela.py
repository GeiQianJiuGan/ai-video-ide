"""Tela 那条路：适配器、模型库、模型视图、本地目录与「Tela 引擎」页的接口。

tela 本身要一张显卡和二十来 GB 权重，测试里一律用内存 stub 顶替它（`httpx.MockTransport`），
测的是「我们发了什么、它回什么时我们怎么说」，不是 tela 出不出得了片。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.errors import AppError
from app.generation.providers import registry
from app.generation.providers.base import RefAsset, VideoRequest
from app.generation.providers.tela import TelaVideoProvider, binding_of, size_of
from app.generation.tela import client as tela_client
from app.generation.tela import library, local, recipes, view
from app.services import route
from tests.conftest import error_of

BASE = "http://127.0.0.1:8190"
#: 真正的 AsyncClient。同一个测试里换第二个 stub 时要从它包起，而不是包住上一个 stub。
REAL_CLIENT = httpx.AsyncClient


def stub(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    """把新建的 AsyncClient 都挂到内存 stub 上，并记下发出去的每一个请求。"""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(record)
        return REAL_CLIENT(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return seen


def happy(request: httpx.Request) -> httpx.Response:
    """照 tela 0.5.18 实测的响应形状回（`gpu` 是字符串、提交回 202 并带上它真正要用的模型）。"""
    path, method = request.url.path, request.method
    if path == "/health":
        return httpx.Response(
            200,
            json={
                "ok": True,
                "ready": True,
                "status": "ok",
                "version": "0.5.18",
                "gpu": "RTX 4070",
            },
        )
    if path == "/v1/models":
        row = {"id": "h3.safetensors", "family": "h3", "format": "INT8", "bytes": 21}
        return httpx.Response(200, json={"object": "list", "data": [row]})
    if path == "/v1/videos" and method == "POST":
        body = json.loads(request.content)
        return httpx.Response(
            202,
            json={
                "id": "vid_1",
                "object": "video",
                "status": "queued",
                "model": body.get("model") or "loaded.safetensors",
                "size": body.get("size") or "1280x704",
                "frames": 24,
            },
        )
    if path == "/v1/videos/vid_1" and method == "GET":
        return httpx.Response(200, json={"id": "vid_1", "status": "in_progress", "progress": 42})
    if path == "/v1/videos/vid_1/content":
        return httpx.Response(
            200,
            content=b"MP4",
            headers={"content-disposition": 'inline; filename="vid_1.mp4"'},
        )
    if path == "/v1/videos/vid_1" and method == "DELETE":
        return httpx.Response(200, json={"id": "vid_1", "object": "video.deleted", "deleted": True})
    return httpx.Response(404, json={"error": {"message": "no route", "code": "not_found"}})


def _png(tmp: Path, name: str) -> Path:
    path = tmp / name
    path.write_bytes(b"\x89PNG fake")
    return path


async def test_round_trip_sends_intent_not_a_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = stub(monkeypatch, happy)
    monkeypatch.setattr(settings, "tela_base_url", BASE + "/")
    provider = TelaVideoProvider()
    detail = (await provider.probe())["detail"]
    assert detail.startswith("Tela 已连接") and "RTX 4070" in detail and "就绪" in detail

    first = _png(tmp_path, "first.png")
    hero = _png(tmp_path, "hero.png")
    req = VideoRequest(
        mode="i2v",
        prompt="雨夜，阿岚回头",
        first_frame=first,
        refs=[RefAsset(path=hero, label="阿岚", kind="character_sheet", name="阿岚")],
        duration=5.0,
        seed=42,
        extra={
            "binding": {
                "label": "Eros 8 步",
                "model": "h3.safetensors",
                "options": ["steps=6"],
                "canvas": {"width": 1080, "height": 1920},
            }
        },
    )
    assert await provider.submit(req, client_id="aivs-test") == "vid_1"
    body = json.loads(seen[-1].content)
    assert body["model"] == "h3.safetensors", "冻结进任务的模型名原样交给 tela"
    assert body["options"] == ["steps=6"]
    assert body["size"] == "704x1280", "竖屏工程按工程画幅出，不是 tela 默认的横屏"
    assert body["seconds"] == 5.0 and body["seed"] == 42
    assert body["first_frame"].startswith("data:image/png;base64,"), "图在我们这边，只能带过去"
    assert len(body["refs"]) == 1 and body["refs"][0].startswith("data:image/png;base64,")
    # tela 的编号：参考图在前、首末帧在后（对过源码，与 ComfyUI 官方节点相反）。
    assert req.book is not None
    assert [(p.index, p.role) for p in req.book.items] == [(1, "reference"), (2, "first_frame")]
    assert "<Subject 1> is the visible subject shown in <Picture 1>" in body["prompt"]
    assert "<Picture 2> (from [Shot 1]) is fully referenced" in body["prompt"]
    assert any("h3.safetensors" in n and "Eros 8 步" in n for n in req.notes), "实际用的模型要留档"

    state = await provider.poll("vid_1")
    assert (state.status, state.progress) == ("running", 0.42)
    name, data = await provider.fetch("vid_1")
    assert (name, data) == ("vid_1.mp4", b"MP4")
    assert seen[-1].method == "DELETE", "取回成片后删掉 tela 那边的临时文件"


async def test_refs_over_the_h3_limit_are_dropped_and_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = stub(monkeypatch, happy)
    monkeypatch.setattr(settings, "tela_base_url", BASE)
    refs = [
        RefAsset(path=_png(tmp_path, f"r{i}.png"), label=f"角色{i}", kind="manual")
        for i in range(11)
    ]
    req = VideoRequest(mode="i2v", prompt="群像", refs=refs)
    await TelaVideoProvider().submit(req, client_id="x")
    assert len(json.loads(seen[-1].content)["refs"]) == 9
    assert any("最多收 9 个参考图" in n and "角色10" in n for n in req.notes)


async def test_errors_say_where_to_fix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tela_base_url", "")
    with pytest.raises(AppError) as caught:
        await TelaVideoProvider().probe()
    assert caught.value.title == "还没有配置 Tela 的地址"
    assert any("Tela 引擎" in s for s in caught.value.suggestions)

    monkeypatch.setattr(settings, "tela_base_url", BASE)
    cases = {
        401: (
            {"error": {"message": "missing or invalid API key", "code": "invalid_api_key"}},
            "Tela 拒绝了密钥",
        ),
        503: ({"error": {"message": "server is still loading weights"}}, "Tela 还没准备好"),
        404: (
            {"error": {"message": "model not found: x", "code": "model_not_found"}},
            "Tela 找不到这个模型",
        ),
    }
    for status, (payload, title) in cases.items():
        stub(monkeypatch, lambda _r, s=status, p=payload: httpx.Response(s, json=p))
        with pytest.raises(AppError) as caught:
            await TelaVideoProvider().submit(VideoRequest(mode="i2v", prompt="x"), client_id="x")
        assert caught.value.title == title
        assert caught.value.suggestions and caught.value.detail
        assert caught.value.code != "UNAUTHORIZED", "那个码会把人带去本工具的登录页"

    with pytest.raises(AppError) as caught:
        await TelaVideoProvider().submit(VideoRequest(mode="refine"), client_id="x")
    assert caught.value.code == "MISSING_CAPABILITY"


async def test_failed_and_cancelled_jobs_always_have_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tela_base_url", BASE)
    stub(monkeypatch, lambda _r: httpx.Response(200, json={"status": "cancelled"}))
    state = await TelaVideoProvider().poll("vid_9")
    assert state.status == "failed" and "取消" in state.detail
    stub(monkeypatch, lambda _r: httpx.Response(200, json={"status": "weird"}))
    with pytest.raises(AppError):
        await TelaVideoProvider().poll("vid_9")


def test_size_follows_the_project_canvas_unless_the_recipe_says_otherwise() -> None:
    landscape = {"canvas": {"width": 1920, "height": 1080}}
    assert size_of(landscape, ["steps=4"]) == ("1280x704", ["steps=4"])
    # 配方里的像素预算用来算尺寸，算完就不再重复发出去。
    assert size_of(landscape, ["megapixels=0.57", "steps=4"]) == ("992x576", ["steps=4"])
    # 配方明说了尺寸：原样交给 tela，这里不插手。
    assert size_of(landscape, ["size=512x288"]) == (None, ["size=512x288"])
    assert size_of({}, ["steps=4"]) == (None, ["steps=4"]), "没有工程画幅就让 tela 用默认的"


def test_health_and_error_shapes_match_the_real_server() -> None:
    summary = tela_client.summarize_health(
        {"gpu": "RTX 4070 SUPER", "ready": False, "version": "0.5.18", "vram_free_mb": 1898}
    )
    assert summary["gpu"] == "RTX 4070 SUPER" and summary["ready"] is False
    denied = httpx.Response(
        400,
        json={
            "error": {
                "code": "invalid_value",
                "message": "option 'lora' is not allowed over HTTP",
                "param": "options",
            }
        },
    )
    err = tela_client.error_of(denied, "POST /v1/videos")
    assert err.title == "Tela 不接受这次请求里的参数" and "options" in err.detail
    assert any("启动 tela 时" in s for s in err.suggestions)
    big = tela_client.error_of(httpx.Response(413, text="request payload too large"), "POST")
    assert big.title == "这次要送给 Tela 的素材太大了"


async def test_project_route_binds_a_service_and_freezes_the_recipe(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = client.put(f"/api/v1/projects/{pid}/workflow-bindings", json={"generation_mode": "tela"})
    assert resp.status_code == 200, resp.text
    body = client.get(f"/api/v1/projects/{pid}/route").json()
    assert (body["provider"], body["binds"]) == ("tela", "service")
    r2v = body["capabilities"][0]
    assert r2v["ready"] is False and r2v["issues"][0]["title"] == "还没有配置 Tela 的地址"
    assert r2v["slots"]["image"] == 9 and r2v["slots"]["audio"] == 3

    monkeypatch.setattr(settings, "tela_base_url", BASE)
    monkeypatch.setattr(settings, "tela_r2v_recipe", "turbo-8step")
    monkeypatch.setattr(settings, "tela_flf_recipe", "fl2va-8step")
    resolved = await route.resolve(pid, "image2video")
    assert resolved.ready and resolved.base_url == BASE
    frozen = resolved.frozen()["binding"]
    assert frozen["recipe"] == "turbo-8step" and "steps=8" in frozen["options"]
    assert frozen["canvas"] == {"width": 1920, "height": 1080}, "工程画幅一起冻结"
    flf = await route.resolve(pid, "first_last_frame")
    assert flf.binding["recipe"] == "fl2va-8step", "首尾帧按自己那一格"
    assert registry.ref_capacity("tela").video == 3

    # 选的配方后来没了：入队那道门槛要说出来，不能悄悄退回「不用配方」。
    monkeypatch.setattr(settings, "tela_r2v_recipe", "gone-recipe")
    broken = await route.resolve(pid, "image2video")
    assert not broken.ready and broken.issues[0]["title"] == "选的 Tela 配方不在了"
    assert binding_of("r2v")[0]["recipe"] == "gone-recipe"


def test_settings_offer_tela_but_leave_its_fields_to_the_tela_page(client: TestClient) -> None:
    snap = client.get("/api/v1/settings").json()
    fields = {f["key"]: f for f in snap["fields"]}
    assert "tela" in fields["video.provider"]["choices"]
    assert fields["tela.base_url"]["managed"] == "tela"
    assert fields["tela.r2v_recipe"]["managed"] == "tela"
    assert fields["tela.api_key"]["value"] is None, "密钥永不回明文"


# --- 模型库 ---


def _model(path: Path, size: int = 8) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _stability_matrix(root: Path) -> Path:
    models = root / "Data" / "Models"
    _model(models / "DiffusionModels" / "minimax" / "int8" / "h3_int8.safetensors", 30)
    (models / "DiffusionModels" / "minimax" / "int8" / "h3_int8.metadata.json").write_text(
        json.dumps({"model_name": "H3 INT8", "base_model": "Unknown"}), encoding="utf-8"
    )
    _model(models / "Lora" / "minimax" / "turbo.safetensors")
    _model(models / "TextEncoders" / "qwen3vl.safetensors")
    _model(models / "VAE" / "minimax_h3_audio_vae_fp32.safetensors", 12)
    _model(models / "VAE" / "量化" / "minimax_h3_audio_vae_fp32.safetensors", 12)
    _model(models / "StableDiffusion" / ".tmp" / "half.safetensors")
    (models / "VAE" / "notes.txt").write_text("not a model", encoding="utf-8")
    return root


def test_stability_matrix_template_reads_nested_folders(tmp_path: Path) -> None:
    root = _stability_matrix(tmp_path / "SM")
    result = library.scan([{"kind": "stability_matrix", "root": root.as_posix()}])
    assert result["counts"] == {
        "diffusion_models": 1,
        "loras": 1,
        "text_encoders": 1,
        "vae": 2,
        "refmods": 0,
    }
    h3 = next(m for m in result["models"] if m["type"] == "diffusion_models")
    assert h3["rel"] == "minimax/int8/h3_int8.safetensors", "子目录里的模型也要列出来"
    assert h3["title"] == "H3 INT8" and h3["base_model"] == ""


def test_comfyui_template_follows_extra_paths_and_reports_stale_ones(tmp_path: Path) -> None:
    sm = _stability_matrix(tmp_path / "SM")
    comfy = tmp_path / "ComfyUI"
    _model(comfy / "models" / "loras" / "local.safetensors")
    (comfy / "extra_model_paths.yaml").write_text(
        "stability_matrix:\n"
        f"  loras: |-\n    {(sm / 'Data' / 'Models' / 'Lora').as_posix()}\n"
        f"  diffusion_models: {(sm / 'Data' / 'Models' / 'DiffusionModels').as_posix()}\n"
        f"  latent_upscale_models: |-\n    {(tmp_path / 'gone').as_posix()}\n"
        f"  vae: |-\n    {(tmp_path / 'old-drive' / 'VAE').as_posix()}\n",
        encoding="utf-8",
    )
    sources = [
        {"kind": "comfyui", "root": comfy.as_posix()},
        {"kind": "stability_matrix", "root": sm.as_posix()},
    ]
    result = library.scan(sources)
    names = sorted(m["name"] for m in result["models"])
    assert names.count("turbo.safetensors") == 1, "两个来源指到同一个文件，只列一次"
    assert "local.safetensors" in names and "h3_int8.safetensors" in names
    stale = [i for i in result["issues"] if i["title"] == "登记的模型目录不存在"]
    assert len(stale) == 1 and "old-drive" in stale[0]["detail"]


def test_sources_are_checked_before_they_are_saved(client: TestClient, tmp_path: Path) -> None:
    resp = client.put(
        "/api/v1/tela/sources",
        json={"sources": [{"kind": "stability_matrix", "root": tmp_path.as_posix()}]},
    )
    assert resp.status_code == 422
    assert error_of(resp)["title"] == "这里不像 StabilityMatrix 的目录"

    sm = _stability_matrix(tmp_path / "SM")
    resp = client.put(
        "/api/v1/tela/sources",
        json={"sources": [{"kind": "stability_matrix", "root": sm.as_posix()}]},
    )
    assert resp.status_code == 200
    assert resp.json()["suggested_view"].endswith("SM/Data/tela-models")
    scanned = client.post("/api/v1/tela/library/scan").json()
    assert scanned["counts"]["vae"] == 2


# --- 模型视图 ---


def test_view_links_flat_and_only_touches_what_it_built(tmp_path: Path) -> None:
    sm = _stability_matrix(tmp_path / "SM")
    scanned = library.scan([{"kind": "stability_matrix", "root": sm.as_posix()}])
    models, roots = scanned["models"], [r["path"] for r in scanned["roots"]]
    target = tmp_path / "SM" / "Data" / "tela-models"

    bill = view.plan(target.as_posix(), models, roots)
    assert bill["ready"] and bill["counts"]["create"] == 4
    vae = next(e for e in bill["entries"] if e["type"] == "vae")
    assert vae["conflict"] is False and len(vae["candidates"]) == 2, "大小一样只是同一个文件的副本"
    assert vae["source"].endswith("VAE/minimax_h3_audio_vae_fp32.safetensors"), "默认挑目录最浅的"
    assert not target.exists(), "账单不动任何文件"

    (target / "loras").mkdir(parents=True)
    (target / "loras" / "turbo.safetensors").write_bytes(b"mine")
    done = view.apply(target.as_posix(), models, roots)
    assert sorted(done["done"]) == [
        "diffusion_models/h3_int8.safetensors",
        "text_encoders/qwen3vl.safetensors",
        "vae/minimax_h3_audio_vae_fp32.safetensors",
    ]
    assert (target / "loras" / "turbo.safetensors").read_bytes() == b"mine", "不是我们建的不碰"
    linked = target / "diffusion_models" / "h3_int8.safetensors"
    assert os.path.samefile(
        linked, sm / "Data/Models/DiffusionModels/minimax/int8/h3_int8.safetensors"
    )
    assert view.plan(target.as_posix(), models, roots)["counts"].get("ok") == 3

    gone = [m for m in models if m["name"] != "qwen3vl.safetensors"]
    again = view.apply(target.as_posix(), gone, roots)
    assert again["removed"] == ["text_encoders/qwen3vl.safetensors"], "没选的旧链接安全时才删"
    assert (sm / "Data/Models/TextEncoders/qwen3vl.safetensors").is_file(), "原文件毫发无损"


def test_view_never_deletes_the_last_copy_without_consent(tmp_path: Path) -> None:
    sm = _stability_matrix(tmp_path / "SM")
    scanned = library.scan([{"kind": "stability_matrix", "root": sm.as_posix()}])
    roots = [r["path"] for r in scanned["roots"]]
    target = tmp_path / "view"
    view.apply(target.as_posix(), scanned["models"], roots)
    (sm / "Data/Models/TextEncoders/qwen3vl.safetensors").unlink()
    rescanned = library.scan([{"kind": "stability_matrix", "root": sm.as_posix()}])
    bill = view.plan(target.as_posix(), rescanned["models"], roots)
    orphan = next(r for r in bill["removals"] if r["rel"] == "text_encoders/qwen3vl.safetensors")
    assert orphan["status"] == "orphan", "原文件没了，视图里那份就是最后一份数据"
    view.apply(target.as_posix(), rescanned["models"], roots)
    assert (target / "text_encoders" / "qwen3vl.safetensors").is_file()
    view.apply(target.as_posix(), rescanned["models"], roots, prune_orphans=True)
    assert not (target / "text_encoders" / "qwen3vl.safetensors").exists()


def test_view_cannot_live_inside_a_model_folder(tmp_path: Path) -> None:
    sm = _stability_matrix(tmp_path / "SM")
    scanned = library.scan([{"kind": "stability_matrix", "root": sm.as_posix()}])
    roots = [r["path"] for r in scanned["roots"]]
    inside = (sm / "Data" / "Models" / "VAE" / "view").as_posix()
    bill = view.plan(inside, scanned["models"], roots)
    assert not bill["ready"] and bill["blocking"][0]["title"] == "模型视图不能和模型目录套在一起"
    with pytest.raises(AppError):
        view.apply(inside, scanned["models"], roots)


# --- 本地 tela 目录与启动命令 ---


def test_local_home_reads_presets_and_builds_a_start_command(tmp_path: Path) -> None:
    home = tmp_path / "tela"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "tela.exe").write_bytes(b"")
    (home / "presets").mkdir()
    (home / "presets" / "anyflow2-ref2va.txt").write_text(
        "# demo\ncheckpoint=h3.safetensors\nlora=anyflow2.safetensors:1.0:fold\nsteps=4\n",
        encoding="utf-8",
    )
    rows = local.presets_of(home)
    assert rows[0]["checkpoint"] == "h3.safetensors"
    assert rows[0]["loras"] == ["anyflow2.safetensors:1.0:fold"]

    cmd = local.start_command(
        home=home.as_posix(),
        models_dir=(tmp_path / "my view").as_posix(),
        port=8765,
        checkpoint="h3.safetensors",
        has_key=True,
    )
    assert cmd["base_url"] == "http://127.0.0.1:8765"
    assert "--checkpoint" in cmd["args"] and "--models" in cmd["args"]
    assert "TELA_API_KEY" in cmd["powershell"] and "<填在配置页里的那把 Key>" in cmd["cmd"]
    assert any("8765" in n for n in cmd["notes"]), "撞本工具开发期端口要提醒"
    with pytest.raises(AppError):
        local.start_command(home="", models_dir="", port=0)


def test_tela_page_endpoints_speak_four_elements(client: TestClient) -> None:
    resp = client.post("/api/v1/tela/probe", json={})
    assert resp.status_code == 400
    assert error_of(resp)["title"] == "还没有配置 Tela 的地址"
    resp = client.post("/api/v1/tela/local", json={"home": ""})
    assert error_of(resp)["title"] == "还没有选本地 tela 目录"
    state = client.get("/api/v1/tela/state").json()
    assert state["default_port"] == 8190 and state["view_explain"]


# --- 配方 ---


def test_builtin_recipes_name_no_files_and_split_startup_from_request() -> None:
    rows = {r.name: r for r in recipes.all_recipes()}
    assert {"turbo-4step", "turbo-6step", "turbo-8step", "fl2va-8step", "base-25step"} <= set(rows)
    for recipe in recipes.BUILTIN:
        assert recipe.model == "", "内置配方不点名文件：你库里的模型名各不相同"
        assert not {o.partition("=")[0] for o in recipe.options} & recipes.STARTUP_ONLY
    assert rows["fl2va-8step"].roles == ("flf",)


def test_recipe_validation_says_where_each_line_belongs(client: TestClient) -> None:
    def put(name: str, **over: Any) -> Any:
        body = {"label": "我的 8 步", "model": "h3.safetensors", "options": ["steps=8"], **over}
        return client.put(f"/api/v1/tela/recipes/{name}", json=body)

    assert error_of(put("My Recipe"))["title"] == "配方名不合法"
    assert error_of(put("turbo-4step"))["title"] == "这个名字是内置配方"
    assert error_of(put("a", options=["lora=x.safetensors:1.0"]))["title"] == (
        "lora 只能在启动 tela 时给"
    )
    assert error_of(put("a", options=["seed=1"]))["title"] == "seed 由镜头自己填"
    assert error_of(put("a", model="C:/x/h3.safetensors"))["title"] == "主模型要写文件名，不是路径"
    assert error_of(put("a", options=["steps 8"]))["title"] == "采样选项要写成 key=value"

    saved = put("eros-8step", loras=["turbo.safetensors:1.0"], startup=["quant=dit=int8"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["editable"] is True and saved.json()["missing"] is None, (
        "没建视图就不判缺文件"
    )
    listed = client.get("/api/v1/tela/recipes").json()
    assert any(r["name"] == "eros-8step" and r["source"] == "user" for r in listed["recipes"])
    assert "lora" in listed["startup_only"]

    cmd = client.post("/api/v1/tela/command", json={"port": 8190, "recipe": "eros-8step"}).json()
    args = cmd["args"]
    assert args[args.index("--checkpoint") + 1] == "h3.safetensors"
    assert args[args.index("--lora") + 1] == "turbo.safetensors:1.0"
    assert args[args.index("--quant") + 1] == "dit=int8", "启动参数写进启动命令"

    assert client.delete("/api/v1/tela/recipes/eros-8step").status_code == 200
    assert error_of(client.delete("/api/v1/tela/recipes/turbo-4step"))["title"] == "没有这份配方"


def test_tela_presets_become_read_only_recipes_and_report_missing_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "tela"
    (home / "presets").mkdir(parents=True)
    (home / "presets" / "anyflow2.txt").write_text(
        "checkpoint=h3.safetensors\nlora=anyflow2.safetensors:1.0:fold\nsteps=4\nquant=dit=int8\n",
        encoding="utf-8",
    )
    target = tmp_path / "view"
    (target / "diffusion_models").mkdir(parents=True)
    (target / "diffusion_models" / "H3.safetensors").write_bytes(b"x")
    (target / "loras").mkdir()
    monkeypatch.setattr(settings, "tela_home", home.as_posix())
    monkeypatch.setattr(settings, "tela_models_view", target.as_posix())

    recipe = recipes.find("tela.anyflow2")
    assert recipe is not None and recipe.source == "tela"
    assert (recipe.model, recipe.loras) == ("h3.safetensors", ("anyflow2.safetensors:1.0:fold",))
    assert recipe.options == ("steps=4",) and recipe.startup == ("quant=dit=int8",)
    assert recipes.missing_of(recipe) == {"model": False, "loras": ["anyflow2.safetensors"]}
    assert recipe.to_dict()["editable"] is False


# --- 视图：非 ASCII 文件名 ---


def test_view_leaves_non_ascii_names_out_and_says_so(tmp_path: Path) -> None:
    """实测：模型目录里只要有一个中文文件名，`tela doctor --json` 就直接崩。"""
    sm = _stability_matrix(tmp_path / "SM")
    _model(sm / "Data/Models/Lora/室内设计 lora.safetensors")
    scanned = library.scan([{"kind": "stability_matrix", "root": sm.as_posix()}])
    roots = [r["path"] for r in scanned["roots"]]
    target = tmp_path / "view"
    bill = view.plan(target.as_posix(), scanned["models"], roots)
    assert bill["counts"]["unsupported"] == 1
    assert bill["unsupported"][0]["name"] == "室内设计 lora.safetensors"
    assert "英文名" in bill["unsupported"][0]["why"]
    done = view.apply(target.as_posix(), scanned["models"], roots)
    assert "loras/室内设计 lora.safetensors" not in done["done"]
    assert all(name.isascii() for name in os.listdir(target / "loras"))


def test_model_and_loras_are_picked_once_and_shared_by_every_recipe(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """主模型与 LoRA 在页面上用下拉框选一次；配方只管怎么采样，换配方不用重选。"""
    target = tmp_path / "view"
    _model(target / "diffusion_models" / "h3.safetensors")
    _model(target / "loras" / "turbo.safetensors")
    (target / "loras" / "notes.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(settings, "tela_models_view", target.as_posix())
    monkeypatch.setattr(settings, "tela_model", "h3.safetensors")
    monkeypatch.setattr(settings, "tela_loras", "turbo.safetensors:0.8\n")

    listing = client.get("/api/v1/tela/recipes").json()
    assert listing["choices"] == {"models": ["h3.safetensors"], "loras": ["turbo.safetensors"]}
    assert listing["defaults"] == {"model": "h3.safetensors", "loras": ["turbo.safetensors:0.8"]}

    monkeypatch.setattr(settings, "tela_r2v_recipe", "turbo-8step")
    binding, issues = binding_of("r2v")
    assert not issues and binding["model"] == "h3.safetensors", "内置配方不点名文件，跟随共用的"
    assert binding["loras"] == ["turbo.safetensors:0.8"] and "steps=8" in binding["options"]
    monkeypatch.setattr(settings, "tela_r2v_recipe", "")
    assert binding_of("r2v")[0]["model"] == "h3.safetensors", "不用配方时也跟随"

    args = client.post("/api/v1/tela/command", json={"port": 8190}).json()["args"]
    assert args[args.index("--checkpoint") + 1] == "h3.safetensors"
    assert args[args.index("--lora") + 1] == "turbo.safetensors:0.8"


# --- 云端开关：AIVS_TELA_ENABLED=false ---


def test_tela_disabled_hides_options_and_rejects_endpoints(
    client: TestClient, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配置关闭 Tela 时，选项全面隐藏、接口明确拒绝，且旧配置文件不会拖垮启动或只读页面。"""
    monkeypatch.setattr(settings, "tela_enabled", False)

    caps = client.get("/api/v1/integration/capabilities").json()
    assert caps["profile"]["can"]["settings"] is True
    assert caps["profile"]["can"]["tela"] is False

    snap = client.get("/api/v1/settings").json()
    assert "tela" not in [p["name"] for p in snap["providers"]]
    assert "tela" not in [g["id"] for g in snap["groups"]]
    assert all(not f["key"].startswith("tela.") for f in snap["fields"])
    video_field = next(f for f in snap["fields"] if f["key"] == "video.provider")
    assert "tela" not in video_field["choices"]
    assert "tela" not in video_field["impact"]

    route_body = client.get(f"/api/v1/projects/{pid}/route").json()
    assert "tela" not in [o["name"] for o in route_body["options"]]

    assert error_of(client.get("/api/v1/tela/state"))["code"] == "MISSING_CAPABILITY"
    assert error_of(client.get("/api/v1/tela/recipes"))["code"] == "MISSING_CAPABILITY"
    assert (
        error_of(client.patch("/api/v1/settings", json={"video.provider": "tela"}))["code"]
        == "VALIDATION_ERROR"
    )
    assert (
        error_of(client.patch("/api/v1/settings", json={"tela.base_url": BASE}))["code"]
        == "MISSING_CAPABILITY"
    )
    assert (
        error_of(
            client.put(
                f"/api/v1/projects/{pid}/workflow-bindings",
                json={"generation_mode": "tela"},
            )
        )["code"]
        == "VALIDATION_ERROR"
    )

    ops = client.get("/api/v1/integration/operations").json()
    assert all(not op["path"].startswith("/api/v1/tela") for op in ops)
    openapi_paths = client.get("/api/v1/integration/openapi.json").json()["paths"]
    assert all(not p.startswith("/api/v1/tela") for p in openapi_paths)

    # 即使旧 settings.json 里留着 tela，状态条不出现、当前生效页不崩溃且指回设置页
    monkeypatch.setattr(settings, "tela_base_url", BASE)
    monkeypatch.setattr(settings, "video_provider", "tela")
    deps = [d["name"] for d in client.get("/api/v1/system/deps").json()]
    assert "tela" not in deps

    eff = client.get("/api/v1/settings/effective").json()
    video_row = next(r for r in eff["rows"] if r["id"] == "video.image2video")
    assert video_row["ready"] is False
    assert video_row["issue"] and "未启用 Tela" in video_row["issue"]["title"]
    assert video_row["where"]["page"] == "settings"

    with pytest.raises(AppError) as caught:
        registry.provider("tela")
    assert caught.value.code.value == "MISSING_CAPABILITY"
