"""模型视图：一个照 tela 的要求摆好的目录，里面的文件全是指向原模型的**硬链接**。

为什么要它——这三件事都是在这台机器上实测出来的：

  1. tela 只在一个「模型根」下面按固定目录名找模型：`diffusion_models` / `loras` /
     `text_encoders` / `vae` / `refmods`。StabilityMatrix 那套 `DiffusionModels` / `Lora` /
     `TextEncoders` / `VAE` 它不认；
  2. 它**不进子目录**：`DiffusionModels/minimax/int8/xxx.safetensors` 这种放法它看不见；
  3. HTTP 请求里的模型名只收**裸文件名**（"must be a bare checkpoint name without path
     separators"），没法在请求里传一个路径过去。

所以给它拼一个扁平的目录，启动时 `--models <视图目录>`，你所有的模型就都按文件名认得了。

**硬链接是什么**：同一份数据在磁盘上的第二个名字。视图里那个文件和你原来的模型是同一份数据，
不复制、不占额外空间；删掉视图里的链接不影响原文件。代价是**必须和模型在同一个盘**（同一个
NTFS 卷）；跨盘时退成符号链接（Windows 上要开「开发者模式」才建得了）。

三条规矩：

  · **先账单再动手**（`plan` → `apply`）：建几个、哪些重名、哪些跨盘，看过了再建；
  · **只动自己建的东西**：建过的链接记在视图目录里的 `aivs-tela-view.json`，视图里不是我们建的
    文件一个都不碰（与「绝不覆盖用户文件」同一条）；
  · **视图里那份可能是最后一份数据**：原文件被你删掉之后，视图里的硬链接就成了唯一的副本。
    这种不会自动删，要在账单里明确点头（`prune_orphans`）。

视图目录**不能放进任何一个模型目录里**（也不能反过来）：Windows 不分大小写，`Data/Models/vae`
就是 StabilityMatrix 的 `VAE` 目录，把视图建在那儿等于往你的模型目录里塞一堆重名文件。
"""

from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.generation.tela.library import TYPE_LABEL, TYPES
from app.persistence.models import utc_now

MANIFEST = "aivs-tela-view.json"

#: 非 ASCII 文件名为什么进不了视图——账单与界面共用这一句。
NON_ASCII_WHY = (
    "文件名里有中文等非英文字符，tela 在 Windows 上读不了这类文件名（实测体检会直接崩溃）。"
    "把原文件改成英文名后重新扫描，它就会进视图"
)

#: Windows 上「跨盘建硬链接」与「没有建符号链接的权限」的错误号。
_WIN_CROSS_DEVICE = 17
_WIN_NO_PRIVILEGE = 1314


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _within(child: Path | str, parent: Path | str) -> bool:
    child_n, parent_n = _norm(child), _norm(parent)
    return child_n == parent_n or child_n.startswith(parent_n.rstrip("\\/") + os.sep)


def _existing(path: Path) -> Path:
    """一路往上找到一个真实存在的目录（视图目录还没建时，用它的上级判断在哪个盘）。"""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


def _volume(path: Path) -> str:
    """这个路径在哪个卷上。Windows 先看卷序列号，拿不到再退回盘符。"""
    target = _existing(path)
    try:
        dev = target.stat().st_dev
    except OSError:
        dev = 0
    if dev:
        return str(dev)
    return os.path.splitdrive(_norm(target))[0]


def _key(name: str) -> str:
    return name.lower() if sys.platform == "win32" else name


def _read_manifest(view: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((view / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    links = data.get("links") if isinstance(data, dict) else None
    return {str(k): v for k, v in (links or {}).items() if isinstance(v, dict)}


def _write_manifest(view: Path, links: dict[str, dict[str, Any]]) -> None:
    target = view / MANIFEST
    tmp = target.with_suffix(".json.tmp")
    payload = {"kind": "aivs-tela-view", "version": 1, "saved_at": utc_now(), "links": links}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def _last_copy(path: Path) -> bool:
    """删掉它会不会丢数据：符号链接不会；硬链接只剩自己这一个名字时会。"""
    if path.is_symlink():
        return False
    try:
        return path.stat().st_nlink <= 1
    except OSError:
        return False


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _choose(cands: list[dict[str, Any]], wanted: str | None) -> tuple[dict[str, Any], bool]:
    """同名的几个文件里挑哪一个进视图。**大小都一样当成同一个文件的几份副本**，不算冲突。

    默认挑目录最浅的那个（`VAE/x.safetensors` 优先于 `VAE/量化/x.safetensors`），
    用户在账单里点过别的就按他点的。tela 按固定文件名认 VAE 与文本编码器，所以视图里
    **不能改名**来同时放下两个，只能二选一。
    """
    ordered = sorted(cands, key=lambda m: (m["rel"].count("/"), m["path"]))
    conflict = len({m["size"] for m in ordered}) > 1
    if wanted:
        for m in ordered:
            if _norm(m["path"]) == _norm(wanted):
                return m, conflict
    return ordered[0], conflict


def _blocking(view: Path, roots: list[str]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    if not str(view).strip() or not view.is_absolute():
        issues.append(
            AppError(
                ErrorCode.VALIDATION_ERROR,
                "模型视图目录必须是绝对路径",
                f"现在是 {str(view) or '（空）'}。",
                ["在「Tela 引擎」页用目录选择器选一个目录"],
            ).to_dict()
        )
        return issues
    for root in roots:
        if _within(view, root) or _within(root, view):
            issues.append(
                AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "模型视图不能和模型目录套在一起",
                    f"视图 {view.as_posix()} 与模型目录 {Path(root).as_posix()} 互相包含。",
                    [
                        "换一个和模型目录平级的位置，例如 StabilityMatrix 的 Data/tela-models",
                        "Windows 不分大小写：Data/Models/vae 就是 StabilityMatrix 的 VAE 目录",
                    ],
                    {"root": Path(root).as_posix()},
                ).to_dict()
            )
            break
    return issues


def plan(
    view_dir: str,
    models: list[dict[str, Any]],
    roots: list[str],
    choices: dict[str, str] | None = None,
) -> dict[str, Any]:
    """账单：视图要建成什么样、现在差什么。**只读，一个文件都不动。**

    `models` 是模型库扫出来的清单（`library.scan()["models"]`），`roots` 是扫过的那些目录
    （用来挡「视图套在模型目录里」），`choices` 是重名时用户点选的那一个（`{类型/文件名: 路径}`）。
    """
    view = Path(str(view_dir or "").strip())
    blocking = _blocking(view, roots)
    choices = choices or {}
    manifest = _read_manifest(view) if not blocking and view.is_dir() else {}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for model in models:
        if model.get("type") in TYPES:
            groups.setdefault((model["type"], _key(model["name"])), []).append(model)
    view_volume = _volume(view) if not blocking else ""
    entries: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    chosen_rels: set[str] = set()
    for (ttype, _), cands in sorted(
        groups.items(), key=lambda kv: (TYPES.index(kv[0][0]), kv[0][1])
    ):
        name = cands[0]["name"]
        rel = f"{ttype}/{name}"
        if not name.isascii():
            #: 实测：模型目录里只要有一个非 ASCII 文件名，`tela doctor --json` 就直接崩
            #: （"invalid UTF-8 byte"——它在 Windows 上按本地代码页读文件名）。所以这类文件
            #: 不进视图，并在账单里逐个说出来；以前建过的那条链接会出现在 `removals` 里。
            unsupported.append(
                {
                    "type": ttype,
                    "type_label": TYPE_LABEL[ttype],
                    "name": name,
                    "rel": rel,
                    "source": cands[0]["path"],
                    "why": NON_ASCII_WHY,
                }
            )
            continue
        chosen, conflict = _choose(cands, choices.get(rel))
        chosen_rels.add(_key(rel))
        source = Path(chosen["path"])
        target = view / ttype / name
        method = "hardlink" if _volume(source) == view_volume else "symlink"
        recorded = next((v for k, v in manifest.items() if _key(k) == _key(rel)), None)
        if blocking:
            status = "blocked"
        elif not os.path.lexists(target):
            status = "create"
        elif _same_file(target, source):
            status = "ok"
            method = "symlink" if target.is_symlink() else "hardlink"
        elif recorded is None:
            #: 视图里已经有一个同名文件，但不是我们建的：那是用户自己放的，一个字节都不碰。
            status = "foreign"
        else:
            status = "orphan" if _last_copy(target) else "replace"
        entries.append(
            {
                "type": ttype,
                "type_label": TYPE_LABEL[ttype],
                "name": name,
                "rel": rel,
                "source": chosen["path"],
                "size": chosen["size"],
                "status": status,
                "method": method,
                "conflict": conflict,
                "candidates": (
                    [{"path": m["path"], "rel": m["rel"], "size": m["size"]} for m in cands]
                    if len(cands) > 1
                    else []
                ),
            }
        )
    removals: list[dict[str, Any]] = []
    for rel, info in sorted(manifest.items()):
        if _key(rel) in chosen_rels:
            continue
        target = view / rel
        if not os.path.lexists(target):
            status = "gone"
        else:
            status = "orphan" if _last_copy(target) else "remove"
        removals.append({"rel": rel, "source": str(info.get("source") or ""), "status": status})
    counts: dict[str, int] = {}
    for row in [*entries, *removals]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    counts["conflict"] = sum(1 for e in entries if e["conflict"])
    counts["unsupported"] = len(unsupported)
    counts["symlink"] = sum(
        1 for e in entries if e["status"] == "create" and e["method"] == "symlink"
    )
    return {
        "view": view.as_posix() if str(view) else "",
        "exists": view.is_dir(),
        "ready": not blocking,
        "blocking": blocking,
        "entries": entries,
        #: 进不了视图的文件（现在只有一种：文件名含非 ASCII 字符），逐个带原因。
        "unsupported": unsupported,
        "removals": removals,
        "counts": counts,
        "bytes": sum(e["size"] for e in entries if e["status"] != "foreign"),
        "dirs": list(TYPES),
    }


def _link(source: Path, target: Path, method: str) -> str:
    """建一个链接，回实际用的方式。硬链接跨盘失败时退成符号链接。"""
    if method == "hardlink":
        try:
            os.link(source, target)
            return "hardlink"
        except OSError as exc:
            cross = exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == _WIN_CROSS_DEVICE
            if not cross:
                raise
    os.symlink(source, target)
    return "symlink"


def _link_error(exc: OSError) -> str:
    if getattr(exc, "winerror", None) == _WIN_NO_PRIVILEGE:
        return (
            "跨盘只能建符号链接，而 Windows 没给建符号链接的权限："
            "打开「设置 → 系统 → 开发者选项 → 开发人员模式」，或把视图放到和模型同一个盘"
        )
    return f"{type(exc).__name__}: {exc}"


def apply(
    view_dir: str,
    models: list[dict[str, Any]],
    roots: list[str],
    choices: dict[str, str] | None = None,
    *,
    prune_orphans: bool = False,
) -> dict[str, Any]:
    """照账单建视图。**一条失败不拖累别的**，失败的那几条逐条说清原因。"""
    bill = plan(view_dir, models, roots, choices)
    if bill["blocking"]:
        first = bill["blocking"][0]
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            first["title"],
            first["detail"],
            list(first["suggestions"]),
            dict(first.get("related_ids") or {}),
        )
    view = Path(bill["view"])
    for ttype in TYPES:
        (view / ttype).mkdir(parents=True, exist_ok=True)
    links = _read_manifest(view)
    done: list[str] = []
    failed: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for entry in bill["entries"]:
        rel, status = entry["rel"], entry["status"]
        target = view / rel
        if status == "ok":
            links[rel] = {
                "source": entry["source"],
                "size": entry["size"],
                "method": entry["method"],
            }
            continue
        if status == "foreign":
            skipped.append({"rel": rel, "why": "视图里已有一个同名文件，不是本工具建的，原样保留"})
            continue
        if status == "orphan" and not prune_orphans:
            skipped.append(
                {"rel": rel, "why": "视图里那份是最后一份数据（原文件已不在），没有替换"}
            )
            continue
        try:
            if status in ("replace", "orphan"):
                target.unlink()
            method = _link(Path(entry["source"]), target, entry["method"])
        except OSError as exc:
            failed.append({"rel": rel, "why": _link_error(exc)})
            continue
        links[rel] = {"source": entry["source"], "size": entry["size"], "method": method}
        done.append(rel)
    removed: list[str] = []
    for row in bill["removals"]:
        rel, status = row["rel"], row["status"]
        if status == "gone":
            links.pop(rel, None)
            continue
        if status == "orphan" and not prune_orphans:
            skipped.append({"rel": rel, "why": "原文件已不在，视图里这份是最后一份数据，没有删"})
            continue
        try:
            (view / rel).unlink()
        except OSError as exc:
            failed.append({"rel": rel, "why": _link_error(exc)})
            continue
        links.pop(rel, None)
        removed.append(rel)
    _write_manifest(view, links)
    return {
        "view": view.as_posix(),
        "done": done,
        "removed": removed,
        "skipped": skipped,
        "failed": failed,
        "plan": plan(view_dir, models, roots, choices),
    }


#: 「模型视图是什么」——界面上那段说明只有这一份（前端照抄会和这里的规矩分叉）。
EXPLAIN: tuple[str, ...] = (
    "tela 只在一个目录下按固定的子目录名找模型（diffusion_models / loras / text_encoders / vae），"
    "不认 StabilityMatrix 那套目录名，也不进子目录；请求里还只收裸文件名。",
    "模型视图就是照这个布局给它拼的一个目录：里面每个文件都是指向你原模型的硬链接——"
    "同一份数据的第二个名字，不复制、不占额外空间，删掉视图里的链接也不影响原文件。",
    "启动 tela 时用 --models 指向视图，你所有的模型它就都按文件名认得了。",
    "硬链接要求视图和模型在同一个盘；跨盘时会退成符号链接（Windows 要开开发者模式）。",
    "视图里不是本工具建的文件一个都不碰；原文件被删掉后视图里那份就是最后一份数据，不会自动删。",
    "文件名含中文等非英文字符的模型进不了视图（tela 读不了这类文件名），账单里会逐个列出来。",
)


def suggest(sources: list[dict[str, str]]) -> str:
    """建议的视图位置：和第一个来源**同一个盘、平级**的 `tela-models`（硬链接要同盘）。"""
    for source in sources:
        root = Path(str(source.get("root") or ""))
        if not str(root):
            continue
        if source.get("kind") == "stability_matrix":
            data = root / "Data" if (root / "Data").is_dir() else root
            return (data / "tela-models").as_posix()
        if source.get("kind") == "comfyui":
            return (
                (root.parent if root.name.lower() == "models" else root) / "tela-models"
            ).as_posix()
        return (root.parent / "tela-models").as_posix()
    return ""
