"""「Tela 引擎」页的接口：测试连接、本地 tela 目录、模型库、模型视图、启动命令。

极薄：Pydantic body + 转调 `app/generation/tela/*`。这些接口会读写这台机器上的目录、跑本地
程序，所以全部只给管理员（`core/access_policy.py` 的默认分支）——与设置页同一道门。

地址 / 密钥 / 本地目录 / 视图目录 / 两种镜头的模型与选项**存在应用级设置里**
（`tela.*`，`PATCH /settings`），这里不另存一份；这里只存设置装不下的那张「模型来源清单」。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.generation.tela import client, library, local, recipes, view


def _require_enabled() -> None:
    if not settings.tela_enabled:
        raise AppError(
            ErrorCode.MISSING_CAPABILITY,
            "当前部署未启用 Tela",
            "服务端配置了 AIVS_TELA_ENABLED=false，已关闭 Tela 本地引擎接口。",
            ["如需启用 Tela，请在服务端环境变量中设置 AIVS_TELA_ENABLED=true 并重启"],
        )


router = APIRouter(tags=["tela"], dependencies=[Depends(_require_enabled)])


class ProbeIn(BaseModel):
    """可以带上**还没保存**的地址 / 密钥，先试再存。密钥空串 = 沿用已保存的那把。"""

    base_url: str | None = None
    api_key: str | None = None


class LocalIn(BaseModel):
    home: str | None = Field(None, description="留空 = 用设置里的 tela.home")


class DoctorIn(BaseModel):
    home: str | None = None
    models_view: str | None = None


class SourceIn(BaseModel):
    kind: str
    root: str


class SourcesIn(BaseModel):
    sources: list[SourceIn]


class ViewIn(BaseModel):
    view: str | None = Field(None, description="留空 = 用设置里的 tela.models_view")
    #: 重名时选哪一个：`{"vae/x.safetensors": "<那个文件的完整路径>"}`。
    choices: dict[str, str] = Field(default_factory=dict)
    prune_orphans: bool = False


class CommandIn(BaseModel):
    port: int = local.DEFAULT_PORT
    #: 照哪份配方拼：主模型、LoRA、启动参数都从它来。下面三项给了就盖掉配方里的那一项。
    recipe: str = ""
    checkpoint: str = ""
    loras: list[str] | None = None
    preset: str = ""


class RecipeIn(BaseModel):
    label: str
    description: str = ""
    roles: list[str] = Field(default_factory=lambda: list(recipes.ROLES))
    model: str = ""
    loras: list[str] = Field(default_factory=list)
    startup: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


@router.get("/tela/state")
async def state() -> dict[str, Any]:
    sources = library.load_sources()
    return {
        "sources": sources,
        "kinds": [{"id": k, "label": library.KIND_LABEL[k]} for k in library.KINDS],
        "types": [{"id": t, "label": library.TYPE_LABEL[t]} for t in library.TYPES],
        "default_port": local.DEFAULT_PORT,
        "suggested_view": view.suggest(sources),
        "view_explain": list(view.EXPLAIN),
    }


@router.post("/tela/probe")
async def probe(payload: ProbeIn) -> dict[str, Any]:
    """健康检查 + 它认得的模型。模型列表拿不到不算连接失败，只说一句。"""
    cfg = client.config(payload.base_url, payload.api_key or None)
    info = await client.health(client.require(cfg))
    try:
        models = await client.models(cfg)
        models_error = None
    except AppError as exc:
        models, models_error = [], exc.to_dict()
    return {
        "ok": True,
        "target": cfg.base_url,
        #: 界面读 `summary`（形状稳定的那几项），`health` 是原文，留给人对照。
        "summary": client.summarize_health(info),
        "health": info,
        "models": models,
        "models_error": models_error,
    }


@router.post("/tela/local")
async def inspect_local(payload: LocalIn) -> dict[str, Any]:
    return await local.inspect(payload.home if payload.home is not None else settings.tela_home)


@router.post("/tela/doctor")
async def doctor(payload: DoctorIn) -> dict[str, Any]:
    home = payload.home if payload.home is not None else settings.tela_home
    models = payload.models_view if payload.models_view is not None else settings.tela_models_view
    return await local.doctor(home, models)


@router.put("/tela/sources")
async def save_sources(payload: SourcesIn) -> dict[str, Any]:
    sources = library.save_sources([s.model_dump() for s in payload.sources])
    return {"sources": sources, "suggested_view": view.suggest(sources)}


@router.post("/tela/library/scan")
async def scan() -> dict[str, Any]:
    return library.scan(library.load_sources())


def _scan_for_view() -> tuple[list[dict[str, Any]], list[str]]:
    result = library.scan(library.load_sources())
    return result["models"], [r["path"] for r in result["roots"]]


@router.post("/tela/view/plan")
async def view_plan(payload: ViewIn) -> dict[str, Any]:
    models, roots = _scan_for_view()
    target = payload.view if payload.view is not None else settings.tela_models_view
    return view.plan(target, models, roots, payload.choices)


@router.post("/tela/view/apply")
async def view_apply(payload: ViewIn) -> dict[str, Any]:
    models, roots = _scan_for_view()
    target = payload.view if payload.view is not None else settings.tela_models_view
    return view.apply(target, models, roots, payload.choices, prune_orphans=payload.prune_orphans)


@router.post("/tela/command")
async def command(payload: CommandIn) -> dict[str, Any]:
    recipe = None
    if payload.recipe.strip():
        recipe = recipes.find(payload.recipe)
        if recipe is None:
            raise recipes.missing_error(payload.recipe, "r2v")
    result = local.start_command(
        home=settings.tela_home,
        models_dir=settings.tela_models_view,
        port=payload.port,
        checkpoint=payload.checkpoint or recipes.model_of(recipe),
        loras=payload.loras if payload.loras is not None else recipes.loras_of(recipe),
        preset=payload.preset,
        startup=list(recipe.startup) if recipe else [],
        has_key=bool(settings.tela_api_key),
    )
    result["recipe"] = recipe.name if recipe else ""
    return result


@router.get("/tela/recipes")
async def list_recipes() -> dict[str, Any]:
    return recipes.listing()


@router.put("/tela/recipes/{name}")
async def save_recipe(name: str, payload: RecipeIn) -> dict[str, Any]:
    recipe = recipes.save(name, payload.model_dump())
    return {**recipe.to_dict(), "missing": recipes.missing_of(recipe)}


@router.delete("/tela/recipes/{name}")
async def delete_recipe(name: str) -> dict[str, str]:
    recipes.delete(name)
    return {"deleted": name}
