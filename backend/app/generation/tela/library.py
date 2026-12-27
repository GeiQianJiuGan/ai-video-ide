"""模型库：把这台机器上散落各处的模型文件列成一张清单（tela 要的那五类）。

模型从哪来是「这台机器怎么摆的」，所以按**来源模板**读，而不是要用户手抄路径：

  · `stability_matrix` —— StabilityMatrix 的共享模型目录 `Data/Models`。目录名是它自己那套
    （`DiffusionModels` / `Lora` / `LyCORIS` / `TextEncoders` / `VAE`），模型常常放在
    `minimax/int8/` 这样的子目录里；旁边的 `*.metadata.json` 里有显示名与基模；
  · `comfyui` —— ComfyUI 根目录下的 `models/`（`diffusion_models` / `unet` / `loras` /
    `text_encoders` / `clip` / `vae`），**加上 `extra_model_paths.yaml` 里登记的那些目录**——
    用 StabilityMatrix 装的 ComfyUI 正是靠这份文件指到 `Data/Models` 去的；
  · `folder` —— 任意一个已经按 tela 标准目录名摆好的模型根。

**只列、不动**：这里一个文件都不改，只 `stat`。读不到的、配置了却不存在的目录照样列出来并
说明（`issues`）——`extra_model_paths.yaml` 里还指着旧盘符的那种路径，静默跳过的话用户
只会觉得「怎么少了几个模型」。

只认 `.safetensors`：tela 只加载这一种（gguf / ckpt 列出来也用不上）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.errors import AppError, ErrorCode

#: tela 认的五类目录。**顺序就是界面上的顺序**。
TYPES: tuple[str, ...] = ("diffusion_models", "loras", "text_encoders", "vae", "refmods")
TYPE_LABEL: dict[str, str] = {
    "diffusion_models": "主模型",
    "loras": "LoRA",
    "text_encoders": "文本编码器",
    "vae": "VAE",
    "refmods": "RefMod",
}

KINDS: tuple[str, ...] = ("stability_matrix", "comfyui", "folder")
KIND_LABEL: dict[str, str] = {
    "stability_matrix": "StabilityMatrix",
    "comfyui": "ComfyUI",
    "folder": "自定义目录",
}

#: StabilityMatrix 的共享目录名 → tela 的目录名。
SM_FOLDERS: dict[str, str] = {
    "DiffusionModels": "diffusion_models",
    "Lora": "loras",
    "LyCORIS": "loras",
    "TextEncoders": "text_encoders",
    "VAE": "vae",
}
#: ComfyUI 的目录名（含老名字 unet / clip）→ tela 的目录名。`folder` 模板也按这张表认。
STANDARD_FOLDERS: dict[str, str] = {
    "diffusion_models": "diffusion_models",
    "unet": "diffusion_models",
    "loras": "loras",
    "text_encoders": "text_encoders",
    "clip": "text_encoders",
    "vae": "vae",
    "refmods": "refmods",
}

SUFFIX = ".safetensors"
#: 一次扫描最多列多少个文件。到顶就停并说明——一棵误选的整盘目录树不该把界面拖死。
MAX_FILES = 20000


@dataclass(frozen=True, slots=True)
class Root:
    """一个「这类模型放在这儿」的目录。"""

    type: str
    path: Path
    #: 这个目录是怎么来的（给人看）：`StabilityMatrix · DiffusionModels`、
    #: `extra_model_paths.yaml · stability_matrix.loras`。
    origin: str


def _bad_source(title: str, detail: str, root: str) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        title,
        detail,
        [
            "StabilityMatrix 选它的安装目录（StabilityMatrix.exe 所在那一层）",
            "ComfyUI 选它的根目录（里面有 models/ 与 main.py）",
            "或改用「自定义目录」，选一个已经按 diffusion_models / loras / vae 摆好的目录",
        ],
        {"root": root},
    )


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _dedupe(roots: list[Root]) -> list[Root]:
    """Windows 不分大小写：`VAE` 与 `vae` 是同一个目录，扫两遍会把每个文件列两次。"""
    seen: set[tuple[str, str]] = set()
    out: list[Root] = []
    for root in roots:
        key = (root.type, _norm(root.path))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


def _sm_models_dir(root: Path) -> Path | None:
    for candidate in (root / "Data" / "Models", root / "Models", root):
        if candidate.is_dir() and any((candidate / name).is_dir() for name in SM_FOLDERS):
            return candidate
    return None


def _yaml_roots(path: Path) -> tuple[list[Root], list[dict[str, Any]]]:
    """`extra_model_paths.yaml` 里登记的目录。每节可有 `base_path`，值可以是多行路径。"""
    try:
        import yaml  # uvicorn[standard] 带进来的依赖；只在读这份文件时才需要
    except ImportError:  # pragma: no cover - 打包漏了 PyYAML 时才会走到
        return [], [
            AppError(
                ErrorCode.VALIDATION_ERROR,
                "读不了 extra_model_paths.yaml",
                "后端缺少 PyYAML。",
                ["重新安装后端依赖：pip install -e backend"],
            ).to_dict()
        ]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return [], [
            AppError(
                ErrorCode.VALIDATION_ERROR,
                "extra_model_paths.yaml 读不出来",
                f"{path}：{type(exc).__name__}: {exc}",
                ["用文本编辑器打开确认格式没坏", "或改用 StabilityMatrix 模板直接读 Data/Models"],
            ).to_dict()
        ]
    roots: list[Root] = []
    for section, conf in data.items() if isinstance(data, dict) else []:
        if not isinstance(conf, dict):
            continue
        base_raw = str(conf.get("base_path") or "").strip()
        base = Path(os.path.expandvars(os.path.expanduser(base_raw))) if base_raw else path.parent
        if not base.is_absolute():
            base = path.parent / base
        for key, value in conf.items():
            ttype = STANDARD_FOLDERS.get(str(key))
            if ttype is None or value is None:
                continue
            for line in str(value).splitlines():
                line = line.strip()
                if not line:
                    continue
                target = Path(os.path.expandvars(os.path.expanduser(line)))
                if not target.is_absolute():
                    target = base / target
                roots.append(Root(ttype, target, f"extra_model_paths.yaml · {section}.{key}"))
    return roots, []


def roots_of(kind: str, root: str) -> tuple[list[Root], list[dict[str, Any]]]:
    """一个来源对应哪些目录，以及认来源时遇到的问题。**来源本身认不出时抛**（那是选错了目录）。"""
    raw = str(root or "").strip()
    base = Path(raw)
    if not raw or not base.is_dir():
        raise _bad_source("模型来源目录不存在", f"{raw or '（空）'} 不是一个目录。", raw)
    label = KIND_LABEL.get(kind, kind)
    if kind == "stability_matrix":
        models = _sm_models_dir(base)
        if models is None:
            raise _bad_source(
                "这里不像 StabilityMatrix 的目录",
                f"{raw} 下面没有找到 Data/Models（以及 DiffusionModels / Lora / VAE 这些共享目录）。",
                raw,
            )
        roots = [Root(t, models / name, f"{label} · {name}") for name, t in SM_FOLDERS.items()]
        #: tela 的标准目录名也认一遍：有人照 tela 的说明在 Data/Models 下面建过它们。
        roots += [
            Root(t, models / name, f"{label} · {name}") for name, t in STANDARD_FOLDERS.items()
        ]
        return _dedupe([r for r in roots if r.path.is_dir()]), []
    if kind == "comfyui":
        if (base / "models").is_dir():
            comfy_root, models = base, base / "models"
        elif base.name.lower() == "models":
            comfy_root, models = base.parent, base
        else:
            raise _bad_source(
                "这里不像 ComfyUI 的目录",
                f"{raw} 下面没有 models/ 目录。",
                raw,
            )
        roots = [
            Root(t, models / name, f"{label} · models/{name}")
            for name, t in STANDARD_FOLDERS.items()
        ]
        roots = [r for r in roots if r.path.is_dir()]
        issues: list[dict[str, Any]] = []
        extra = comfy_root / "extra_model_paths.yaml"
        if extra.is_file():
            more, issues = _yaml_roots(extra)
            roots += more
        return _dedupe(roots), issues
    if kind == "folder":
        roots = [Root(t, base / name, f"{label} · {name}") for name, t in STANDARD_FOLDERS.items()]
        roots = [r for r in roots if r.path.is_dir()]
        if not roots:
            raise _bad_source(
                "这个目录里没有 tela 认的子目录",
                f"{raw} 下面没有 diffusion_models / loras / text_encoders / vae / refmods 中的任何一个。",
                raw,
            )
        return _dedupe(roots), []
    raise AppError(
        ErrorCode.VALIDATION_ERROR,
        "不认识的模型来源",
        f"kind={kind!r}。",
        [f"可选：{'、'.join(f'{k}（{KIND_LABEL[k]}）' for k in KINDS)}"],
    )


def _sidecar(path: Path) -> dict[str, str]:
    """StabilityMatrix 放在模型旁边的 `<名字>.metadata.json`：显示名与基模。读不到就算了。"""
    meta = path.with_name(path.name[: -len(SUFFIX)] + ".metadata.json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    base_model = str(data.get("base_model") or "")
    return {
        "title": str(data.get("model_name") or ""),
        "base_model": "" if base_model.lower() == "unknown" else base_model,
    }


def scan(sources: list[dict[str, str]]) -> dict[str, Any]:
    """扫一遍所有来源。**同一个物理文件只列一次**（ComfyUI 的 yaml 本来就指到 SM 那几个目录）。"""
    models: list[dict[str, Any]] = []
    root_rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    for index, source in enumerate(sources):
        kind, raw = str(source.get("kind") or ""), str(source.get("root") or "")
        try:
            roots, found = roots_of(kind, raw)
        except AppError as exc:
            issues.append({**exc.to_dict(), "source": index})
            continue
        issues += [{**issue, "source": index} for issue in found]
        for root in roots:
            exists = root.path.is_dir()
            row = {
                "source": index,
                "type": root.type,
                "path": root.path.as_posix(),
                "origin": root.origin,
                "exists": exists,
                "count": 0,
            }
            root_rows.append(row)
            if not exists:
                issues.append(
                    {
                        **AppError(
                            ErrorCode.NOT_FOUND,
                            "登记的模型目录不存在",
                            f"{root.origin} 指向 {root.path.as_posix()}，这个目录不在。",
                            [
                                "目录挪过位置（换过盘符）的话，到对应的软件里改一下这条路径",
                                "不用它就可以忽略——其余目录照常列出",
                            ],
                            {"path": root.path.as_posix()},
                        ).to_dict(),
                        "source": index,
                    }
                )
                continue
            for folder, dirs, files in os.walk(root.path):
                #: 点开头的是临时目录（StabilityMatrix 下载时的 `._____temp`），里面是半截文件。
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(files):
                    if not name.lower().endswith(SUFFIX):
                        continue
                    path = Path(folder) / name
                    key = _norm(path)
                    if key in seen:
                        continue
                    if len(models) >= MAX_FILES:
                        truncated = True
                        break
                    seen.add(key)
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    models.append(
                        {
                            "type": root.type,
                            "name": name,
                            "rel": path.relative_to(root.path).as_posix(),
                            "path": path.as_posix(),
                            "size": size,
                            "source": index,
                            "origin": root.origin,
                            **_sidecar(path),
                        }
                    )
                    row["count"] += 1
                if truncated:
                    break
    if truncated:
        issues.append(
            AppError(
                ErrorCode.VALIDATION_ERROR,
                "模型太多，只列了前一部分",
                f"一次最多列 {MAX_FILES} 个文件。",
                ["确认没有把整个磁盘当成模型来源选进来"],
            ).to_dict()
        )
    counts = {t: sum(1 for m in models if m["type"] == t) for t in TYPES}
    return {
        "sources": sources,
        "roots": root_rows,
        "models": models,
        "counts": counts,
        "issues": issues,
        "types": [{"id": t, "label": TYPE_LABEL[t]} for t in TYPES],
    }


# --- 来源清单：应用级状态，与 recent.json / library.json 同级 ---


def sources_path() -> Path:
    return settings.runtime_dir / "tela" / "sources.json"


def load_sources() -> list[dict[str, str]]:
    path = sources_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("sources") if isinstance(data, dict) else None
    return [
        {"kind": str(r.get("kind")), "root": str(r.get("root"))}
        for r in rows or []
        if isinstance(r, dict) and r.get("kind") in KINDS and r.get("root")
    ]


def save_sources(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """存来源清单。**存之前每一条都认一遍**——认不出的目录不该悄悄留在清单里。"""
    clean: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        kind = str(row.get("kind") or "").strip()
        root = str(row.get("root") or "").strip()
        roots_of(kind, root)
        key = (kind, _norm(root))
        if key not in seen:
            seen.add(key)
            clean.append({"kind": kind, "root": Path(root).as_posix()})
    path = sources_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps({"kind": "aivs-tela-sources", "sources": clean}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tmp.replace(path)
    return clean
