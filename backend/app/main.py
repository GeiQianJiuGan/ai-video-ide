"""FastAPI 装配与生命周期。

访问规则由统一中间件执行：回环直连免开放 Key，服务部署必须鉴权。
桌面壳的 X-AIVS-Token 握手独立保留。
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException

from app.api import assets as assets_api
from app.api import cast as cast_api
from app.api import context as context_api
from app.api import describe as describe_api
from app.api import director as director_api
from app.api import dub as dub_api
from app.api import files as files_api
from app.api import frames as frames_api
from app.api import fs as fs_api
from app.api import generation as generation_api
from app.api import images as images_api
from app.api import ingest as ingest_api
from app.api import integration as integration_api
from app.api import library as library_api
from app.api import onboarding as onboarding_api
from app.api import overview as overview_api
from app.api import packages as packages_api
from app.api import projects as projects_api
from app.api import refine as refine_api
from app.api import sequence as sequence_api
from app.api import settings as settings_api
from app.api import story as story_api
from app.api import system, ws
from app.api import tela as tela_api
from app.api import timeline as timeline_api
from app.api import workflows as workflows_api
from app.api import world as world_api
from app.core.access_middleware import AccessMiddleware
from app.core.config import settings
from app.core.errors import (
    AppError,
    app_error_handler,
    http_error_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.core.logging import get_logger, setup_logging
from app.core.openapi import install_openapi
from app.services.access import access, server_mode
from app.services.appsettings import app_settings
from app.services.global_registry import global_registry
from app.services.library import library
from app.services.projects import projects

log = get_logger("main")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logging()
    # 设置文件里的覆盖要在任何 service 读 settings 之前生效（顺序：文件 → 环境变量 → 默认）
    app_settings.apply()
    server_mode()  # 启动即校验部署模式，避免拼写错误导致降级。
    access.initialize()
    for entry in projects.recent():
        if entry.get("id") and not access.registered(entry["id"]):
            access.remember(entry["id"], entry["name"], entry["dir"])
    await global_registry.start()
    log.info(
        "backend.starting",
        version=settings.version,
        schema_version=settings.schema_version,
        runtime_dir=str(settings.runtime_dir),
        handshake=settings.require_handshake,
    )
    yield
    from app.services.creation import creation
    from app.services.director_runs import director_runs

    await creation.shutdown()
    # 协作栏在途的那一轮：停下并把已经产出的落成记录（库在下面那一步才关）。
    await director_runs.shutdown()
    # 关闭所有工程库：SQLite WAL 需要正常 dispose 才会把 -wal 合并回主文件
    await projects.close_all()
    await global_registry.close()
    # 素材库同理。shutdown 只 dispose，不忘记库的位置——下次启动还要打开它
    await library.shutdown()
    log.info("backend.stopped")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        description="AI Video Studio — 视频工程与编排器",
        lifespan=lifespan,
    )

    if settings.dev_cors:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "tauri://localhost"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(HTTPException, http_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    app.include_router(system.router, prefix=API_PREFIX)
    app.include_router(settings_api.router, prefix=API_PREFIX)
    app.include_router(tela_api.router, prefix=API_PREFIX)
    app.include_router(fs_api.router, prefix=API_PREFIX)
    app.include_router(onboarding_api.router, prefix=API_PREFIX)
    app.include_router(projects_api.router, prefix=API_PREFIX)
    app.include_router(cast_api.router, prefix=API_PREFIX)
    app.include_router(world_api.router, prefix=API_PREFIX)
    app.include_router(assets_api.router, prefix=API_PREFIX)
    app.include_router(files_api.router, prefix=API_PREFIX)
    app.include_router(library_api.router, prefix=API_PREFIX)
    app.include_router(workflows_api.router, prefix=API_PREFIX)
    app.include_router(story_api.router, prefix=API_PREFIX)
    app.include_router(context_api.router, prefix=API_PREFIX)
    app.include_router(generation_api.router, prefix=API_PREFIX)
    app.include_router(sequence_api.router, prefix=API_PREFIX)
    app.include_router(images_api.router, prefix=API_PREFIX)
    app.include_router(frames_api.router, prefix=API_PREFIX)
    app.include_router(describe_api.router, prefix=API_PREFIX)
    app.include_router(refine_api.router, prefix=API_PREFIX)
    app.include_router(dub_api.router, prefix=API_PREFIX)
    app.include_router(ingest_api.router, prefix=API_PREFIX)
    app.include_router(director_api.router, prefix=API_PREFIX)
    app.include_router(timeline_api.router, prefix=API_PREFIX)
    app.include_router(overview_api.router, prefix=API_PREFIX)
    app.include_router(packages_api.router, prefix=API_PREFIX)
    app.include_router(ws.router, prefix=API_PREFIX)
    # 原有静态子路径（如 assets/undescribed）优先于补齐的单资源 GET。
    app.include_router(integration_api.router, prefix=API_PREFIX)
    app.add_middleware(AccessMiddleware, router=app.router)
    install_openapi(app)
    return app


app = create_app()


def _write_endpoint(port: int) -> None:
    """把实际端口与 token 写给 Tauri / 前端读取。"""
    settings.runtime_dir.mkdir(parents=True, exist_ok=True)
    target = settings.runtime_dir / "endpoint.json"
    url_host = f"[{settings.host}]" if ":" in settings.host else settings.host
    target.write_text(
        json.dumps(
            {
                "host": settings.host,
                "port": port,
                "base_url": f"http://{url_host}:{port}{API_PREFIX}",
                "ws_url": f"ws://{url_host}:{port}{API_PREFIX}/ws",
                "token": settings.handshake_token,
                "version": settings.version,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    log.info("backend.endpoint_written", path=str(target), port=port)


def _utf8_console() -> None:
    """日志里有中文（工程路径、错误文案）：控制台编码不是 UTF-8 时（英文 Windows 是 cp1252，
    PyInstaller 打的 sidecar 又不认 PYTHONUTF8），第一条中文日志就会让后端崩掉。统一按 UTF-8 写，
    写不了的字符替换掉，绝不因为打日志退出。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    import socket

    import uvicorn

    _utf8_console()

    port = settings.port
    if port == 0:
        family = socket.AF_INET6 if ":" in settings.host else socket.AF_INET
        with socket.socket(family) as sock:
            sock.bind((settings.host, 0))
            port = sock.getsockname()[1]
    _write_endpoint(port)
    # 不让任意转发头把外部来源改写成本机；服务模式不使用来源 IP 免鉴权。
    uvicorn.run(
        app,
        host=settings.host,
        port=port,
        log_level=settings.log_level.lower(),
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
