"""本机上的 tela 安装目录：读版本、读它自带的 presets、跑一次 `tela doctor`、拼启动命令。

**这里不起任何常驻进程**（「只连外部地址」是定下来的口径）：`--version` 与 `doctor --json`
是两条秒级返回、跑完就退出的只读命令。真正出片的 `tela serve` 由用户自己在终端里启动——
`start_command()` 只是照着模型视图把那条命令拼好，复制过去就能跑。

为什么还要「选本地 tela 目录」：出片只认地址，但下面三件事只有这台机器上的 tela 答得了——
它是哪个版本、它自带哪几份 preset（`presets/*.txt`，key=value）、它在这个模型目录里
**认得**哪些 checkpoint（`doctor` 会读文件头判 family / 量化格式，比我们按文件名猜可靠）。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.core.errors import AppError, ErrorCode

#: 建议的端口。**不用 tela 自己的默认 8765**：那正是本工具开发期后端的固定端口，
#: 两边一起开时后起的那个会绑不上（实测 `tela serve` 不带参数就监听 127.0.0.1:8765）。
DEFAULT_PORT = 8190
TAKEN_PORT = 8765

#: 可执行文件在安装目录里的几种摆法（官方 Windows 包是 bin/tela.exe）。
EXE_CANDIDATES = ("bin/tela.exe", "tela.exe", "bin/tela", "tela")

VERSION_TIMEOUT = 20.0
DOCTOR_TIMEOUT = 90.0


def exe_of(home: str | Path) -> Path | None:
    root = Path(home)
    for rel in EXE_CANDIDATES:
        path = root / rel
        if path.is_file():
            return path
    return None


def _home_or_raise(home: str) -> Path:
    raw = str(home or "").strip()
    if not raw:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "还没有选本地 tela 目录",
            "读版本、读自带 preset、跑体检都要知道 tela 装在哪儿。",
            ["在「Tela 引擎」页的「本地 tela」里选一下安装目录（含 bin/tela.exe 的那一层）"],
        )
    root = Path(raw)
    if not root.is_dir():
        raise AppError(
            ErrorCode.NOT_FOUND,
            "本地 tela 目录不存在",
            f"{raw} 不是一个目录。",
            ["重新选一下 tela 的安装目录", "目录挪过位置的话，以新位置为准"],
            {"home": raw},
        )
    return root


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """跑一条秒级返回的只读命令。Windows 上不弹黑框。"""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(  # noqa: S603 - 参数是列表，exe 来自用户自己选的目录
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=flags,
        check=False,
    )


def parse_preset(text: str) -> list[tuple[str, str]]:
    """tela 的 preset 文件：每行 `key=value`，`#` 开头是注释。顺序与重复键都保留。"""
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        pairs.append((key.strip(), value.strip()))
    return pairs


def presets_of(root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    folder = root / "presets"
    for path in sorted(folder.glob("*.txt")) if folder.is_dir() else []:
        try:
            pairs = parse_preset(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        values = dict(pairs)
        rows.append(
            {
                "name": path.stem,
                "path": path.as_posix(),
                "options": [f"{k}={v}" for k, v in pairs],
                "checkpoint": values.get("checkpoint", ""),
                "loras": [v for k, v in pairs if k == "lora" and v and v != "none"],
            }
        )
    return rows


def _inspect(home: str) -> dict[str, Any]:
    root = _home_or_raise(home)
    exe = exe_of(root)
    issues: list[dict[str, Any]] = []
    version = ""
    if exe is None:
        issues.append(
            AppError(
                ErrorCode.NOT_FOUND,
                "这个目录里找不到 tela 可执行文件",
                f"在 {root} 下找过：{'、'.join(EXE_CANDIDATES)}。",
                ["选 tela 安装包解压出来的那一层目录（里面有 bin/ 与 presets/）"],
            ).to_dict()
        )
    else:
        try:
            done = _run([str(exe), "--version"], VERSION_TIMEOUT)
            version = (
                (done.stdout or done.stderr).strip().splitlines()[0]
                if done.stdout or done.stderr
                else ""
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            issues.append(
                AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "tela 跑不起来",
                    f"{exe} --version：{type(exc).__name__}: {exc}",
                    [
                        "在终端里手动运行一次 tela.exe --version 看看报什么",
                        "确认显卡驱动支持这个包的 CUDA 版本（包名里的 cuXXX）",
                    ],
                ).to_dict()
            )
    return {
        "home": root.as_posix(),
        "exe": exe.as_posix() if exe else None,
        "version": version,
        "presets": presets_of(root),
        "issues": issues,
    }


async def inspect(home: str) -> dict[str, Any]:
    return await asyncio.to_thread(_inspect, home)


def _doctor(home: str, models_dir: str) -> dict[str, Any]:
    root = _home_or_raise(home)
    exe = exe_of(root)
    if exe is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "这个目录里找不到 tela 可执行文件",
            f"在 {root} 下找过：{'、'.join(EXE_CANDIDATES)}。",
            ["选 tela 安装包解压出来的那一层目录（里面有 bin/ 与 presets/）"],
        )
    args = [str(exe), "doctor", "--json"]
    view = str(models_dir or "").strip()
    if view and Path(view).is_dir():
        args += ["--models", view]
    try:
        done = _run(args, DOCTOR_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "tela 体检没有跑完",
            f"{' '.join(args)}：{type(exc).__name__}: {exc}",
            ["在终端里手动运行同一条命令看看卡在哪儿"],
        ) from exc
    text = done.stdout or ""
    start = text.find("{")
    try:
        data = json.loads(text[start:]) if start >= 0 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) and "invalid UTF-8" in (done.stderr or ""):
        #: 实测到的一种：模型目录里有非 ASCII 文件名时 tela 自己序列化 JSON 就崩了。
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "tela 读不了模型目录里的非英文文件名",
            f"{' '.join(args)} 退出码 {done.returncode}：{(done.stderr or '').strip()[:300]}",
            [
                "模型目录里有文件名带中文等非英文字符——tela 在 Windows 上读不了这类文件名",
                "在「模型视图」里重新生成账单并同步：这类文件会被留在视图之外",
                "或把那几个文件改成英文名",
            ],
        )
    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "读不懂 tela 体检的输出",
            f"退出码 {done.returncode}：{(done.stderr or text)[:600]}",
            [
                "在终端里手动运行 tela doctor --json 看看输出",
                "tela 版本太老的话先升级到 0.5 及以上",
            ],
        )
    return summarize_doctor(data, args)


def summarize_doctor(data: dict[str, Any], args: list[str]) -> dict[str, Any]:
    """把 `doctor --json` 收成界面要画的那几块，原文留在 `raw` 里给人对照。"""
    gpu = data.get("gpu") if isinstance(data.get("gpu"), dict) else {}
    models = data.get("models") if isinstance(data.get("models"), dict) else {}
    checkpoints = [
        {
            "name": str(c.get("name") or ""),
            "family": str(c.get("family") or ""),
            "format": str(c.get("format") or ""),
            "bytes": int(c.get("bytes") or 0),
            "capabilities": sorted(k for k, v in (c.get("capabilities") or {}).items() if v),
        }
        for c in models.get("checkpoints") or []
        if isinstance(c, dict)
    ]
    roots = [r for r in models.get("roots") or [] if isinstance(r, dict)]
    return {
        "ok": bool(data.get("ok")),
        "version": str(data.get("version") or ""),
        "command": " ".join(args),
        "gpu": {
            "name": str(gpu.get("name") or ""),
            "ok": bool(gpu.get("ok")),
            "vram_free_mb": gpu.get("vram_free_mb"),
            "vram_total_mb": gpu.get("vram_total_mb"),
            "support": str(gpu.get("support") or ""),
        },
        "models_dir": str(models.get("dir") or ""),
        "roots": [
            {
                "path": str(r.get("path") or ""),
                "source": str(r.get("source") or ""),
                "exists": bool(r.get("exists")),
            }
            for r in roots
        ],
        "checkpoints": checkpoints,
        "loras": [str(x) for x in models.get("loras") or []],
        "text_encoders": [str(x) for x in models.get("text_encoders") or []],
        "vaes": [str(x) for x in models.get("vaes") or []],
        "missing": [str(x) for x in models.get("missing_components") or []],
        "raw": data,
    }


async def doctor(home: str, models_dir: str) -> dict[str, Any]:
    return await asyncio.to_thread(_doctor, home, models_dir)


def _quote_ps(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _quote_cmd(text: str) -> str:
    return f'"{text}"' if any(c in text for c in " &()^%!") or not text else text


def start_command(
    *,
    home: str,
    models_dir: str,
    port: int,
    checkpoint: str = "",
    loras: list[str] | None = None,
    preset: str = "",
    startup: list[str] | None = None,
    has_key: bool = False,
) -> dict[str, Any]:
    """拼一条启动 `tela serve` 的命令（PowerShell 与 cmd 各一份）。**不执行**，只给人复制。

    密钥**不进命令文本**：命令会被随手复制、贴进聊天框，那把 Key 写在配置页里就够了，
    这里只留一个占位，让人知道启动时要带上同一把。
    """
    if not 1 <= int(port) <= 65535:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "端口不合法",
            f"port={port}，只能是 1~65535。",
            [f"用默认的 {DEFAULT_PORT} 就行"],
        )
    exe = exe_of(home) if str(home or "").strip() else None
    program = (
        exe.as_posix().replace("/", "\\")
        if exe and sys.platform == "win32"
        else (exe.as_posix() if exe else "tela")
    )
    args: list[str] = ["serve", "--listen", f"127.0.0.1:{int(port)}"]
    view = str(models_dir or "").strip()
    if view:
        args += ["--models", view.replace("/", "\\") if sys.platform == "win32" else view]
    if preset.strip():
        args += ["--preset", preset.strip()]
    if checkpoint.strip():
        args += ["--checkpoint", checkpoint.strip()]
    for lora in loras or []:
        if lora.strip():
            args += ["--lora", lora.strip()]
    #: 配方里「只能在启动时给」的那几项（`quant=dit=w4a8` → `--quant dit=w4a8`）。
    for line in startup or []:
        key, sep, value = line.strip().partition("=")
        if sep and key.strip():
            args += [f"--{key.strip().lstrip('-')}", value.strip()]
    key_hint = "<填在配置页里的那把 Key>"
    powershell = "& " + " ".join(
        _quote_ps(a) if i == 0 else (_quote_ps(a) if " " in a else a)
        for i, a in enumerate([program, *args])
    )
    cmd = " ".join(_quote_cmd(a) for a in [program, *args])
    if has_key:
        powershell = f"$env:TELA_API_KEY = {_quote_ps(key_hint)}; {powershell}"
        cmd = f'set "TELA_API_KEY={key_hint}" && {cmd}'
    notes = [
        "这条命令要在你自己的终端里运行，窗口开着 tela 才在；本工具只连它的地址，不负责启动和关闭。",
        "第一次启动要加载二十来 GB 权重，终端里出现 ready 之后再回来点「测试连接」。",
    ]
    if int(port) == TAKEN_PORT:
        notes.append(
            f"{TAKEN_PORT} 是本工具开发期后端的固定端口，两边一起开会抢端口，建议换成 {DEFAULT_PORT}。"
        )
    if not view:
        notes.append(
            "没有指定模型视图：tela 只会去 TELA_MODELS 与 ComfyUI 默认目录里找模型，"
            "StabilityMatrix 那种目录布局它看不见。"
        )
    if not checkpoint.strip() and not preset.strip():
        notes.append(
            "没有指定 checkpoint 也没有指定 preset：tela 会按它自带的 default.txt 去找"
            " Singularity v1.3 + pika LoRA，这两个文件不在模型视图里就起不来。"
        )
    if exe is None:
        notes.append(
            "还没有选本地 tela 目录，命令里先写成了 tela，运行前换成 tela.exe 的完整路径。"
        )
    if has_key:
        notes.append("命令里的 Key 是占位：换成配置页里填的那一把（配置页不回显明文）。")
    return {
        "base_url": f"http://127.0.0.1:{int(port)}",
        "powershell": powershell,
        "cmd": cmd,
        "args": [program, *args],
        "notes": notes,
    }
