"""配方：Tela 这条路上的「内置工作流」。

ComfyUI 那条路上「怎么出片」写在一份图里；tela 自己实现了 H3 的整条管线，没有图可言，
剩下要定的只有三样：**用哪个主模型、带哪几个 LoRA、怎么采样**。一份配方就是把这三样起个名字
存下来，镜头照名字用——换一套出片方式不用回任何地方改图。

**一份配方分两半，因为 tela 的接口就分两半**（0.5.18 实测）：

  · **启动时定的**（`model` 作为启动 checkpoint、`loras`、`startup`）：LoRA、量化、显存预算在
    HTTP 上是拒收的（`option 'lora' is not allowed over HTTP`），只能写进 `tela serve` 的启动
    命令。「Tela 引擎」页照配方把那条命令拼好；
  · **每次请求带的**（`model`、`options`）：采样器、步数、cfg、shift、knots、spark、audio 这些
    可以按请求给。`model` 与启动时加载的不一样时 tela 会重新加载权重（慢，但能用）。

三种来源：

  · `builtin` —— 本工具内置的几档采样方式，**不绑定具体文件**（主模型留空 = 用 tela 启动时
    加载的那个），措辞与取值来自 tela 官方文档；
  · `tela` —— 本地 tela 目录里它自带的 `presets/*.txt`，原样读出来（只读）。它们点名了具体
    文件，文件在不在模型视图里会逐个标出来；
  · `user` —— 你自己存的，放在 `runtime_dir/tela/recipes.json`。

配方**不是工程数据**：它属于「这台机器怎么调模型」，与预设图同一个位置。入队时解析出来的
那一份（模型名 + 选项）冻进任务参数，之后改配方不影响重试（硬约束 3）。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.generation.tela import local

ROLES: tuple[str, ...] = ("r2v", "flf")
ROLE_LABEL: dict[str, str] = {"r2v": "普通镜头", "flf": "衔接与转场"}

SOURCE_LABEL: dict[str, str] = {"builtin": "内置", "tela": "tela 自带", "user": "我的"}

#: 只能在启动 tela 时给的参数（tela 0.5.18 源码里 `HttpPolicy::deny` 的那一批）。
#: 写进「采样选项」会让每个请求都被 400 拒掉，所以保存时就挡下来并说清该写到哪儿。
STARTUP_ONLY: frozenset[str] = frozenset(
    {
        "lora",
        "quant",
        "preset",
        "models",
        "text-encoder",
        "tokenizer",
        "video-vae",
        "video-vae-decode",
        "image-vae",
        "audio-vae",
        "dwd-adapter",
        "vram-budget",
        "ram-budget",
        "spill-dir",
        "gpu-limit",
        "device",
        "preview",
        "cuda-graph",
        "qkv-chunk",
        "preload-codecs",
        "residency",
    }
)
#: 由本工具按镜头填的字段：写进配方只会和镜头自己的值打架。
RESERVED: frozenset[str] = frozenset(
    {
        "prompt",
        "prompt-neg",
        "model",
        "checkpoint",
        "ref",
        "refs",
        "first-frame",
        "last-frame",
        "seed",
        "seconds",
        "frames",
        "out",
    }
)

NAME_OK = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
TELA_PREFIX = "tela."


@dataclass(frozen=True, slots=True)
class Recipe:
    name: str
    label: str
    description: str = ""
    roles: tuple[str, ...] = ROLES
    #: 主模型（裸文件名）。空 = 用 tela 启动时加载的那个。
    model: str = ""
    #: 启动时带的 LoRA：`文件名[:强度[:fold|branch|ref]]`。
    loras: tuple[str, ...] = ()
    #: 其它只能在启动时给的参数，`key=value`（例如 `quant=dit=w4a8`、`vram-budget=12gb`）。
    startup: tuple[str, ...] = ()
    #: 每次请求都带的采样选项，`key=value`。
    options: tuple[str, ...] = ()
    source: str = "user"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("roles", "loras", "startup", "options"):
            data[key] = list(data[key])
        data["source_label"] = SOURCE_LABEL.get(self.source, self.source)
        data["editable"] = self.source == "user"
        return data


#: 内置的几档。**不点名文件**：你库里的模型名各不相同，点了名的配方在你机器上只会是一排
#: 「缺文件」。取值照 tela 官方文档（docs/cli.md 的 CLI Recipes 与 Samplers 两节）。
BUILTIN: tuple[Recipe, ...] = (
    Recipe(
        name="turbo-4step",
        label="4 步极速",
        description=(
            "给 4 步蒸馏的模型或 LoRA（AnyFlow2、turbo 4step 那一类）。最快，适合先看构图与动作，"
            "细节会比 8 步糙一些。"
        ),
        options=("steps=4", "sampler=euler", "cfg=1.0", "shift=12/3"),
        source="builtin",
    ),
    Recipe(
        name="turbo-6step",
        label="6 步均衡",
        description=(
            "tela 的默认档位（6 步、shift 12/3）。pika 这类 6 步 LoRA 和多数 turbo 合并模型用它"
            "就能出不错的结果。"
        ),
        options=("steps=6", "cfg=1.0", "shift=12/3"),
        source="builtin",
    ),
    Recipe(
        name="turbo-8step",
        label="8 步高质",
        description=(
            "给 8 步蒸馏的模型或 LoRA（名字里带 8step 的那一类）。比 4 步慢一倍，"
            "人物细节与动作更稳，适合出正片。"
        ),
        options=("steps=8", "sampler=euler", "cfg=1.0", "shift=12/3"),
        source="builtin",
    ),
    Recipe(
        name="fl2va-8step",
        label="首尾帧 8 步（FL2VA）",
        description=(
            "给 FL2VA 模型配 LightX2V 8 步 LoRA 的那套采样（shift 6/3 + 官方 8 步阶梯）。"
            "补转场、首尾帧衔接用它；主模型要选 fl2va 那一类。"
        ),
        roles=("flf",),
        options=(
            "sampler=euler",
            "cfg=1.0",
            "shift=6/3",
            "knots=1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0",
        ),
        source="builtin",
    ),
    Recipe(
        name="base-25step",
        label="25 步原生",
        description=(
            "不带任何加速 LoRA 的原生采样（25 步 euler），配稀疏注意力与步间缓存提速。"
            "最慢也最稳，用来对照「是不是加速 LoRA 把画面带偏了」。启动 tela 时要带 --lora none。"
        ),
        loras=("none",),
        options=(
            "steps=25",
            "sampler=euler",
            "cfg=1.0",
            "spark=on",
            "step-cache=tea",
            "step-cache-thresh=0.30",
        ),
        source="builtin",
    ),
)


def _path() -> Path:
    return settings.runtime_dir / "tela" / "recipes.json"


def _clean_lines(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = raw.splitlines()
    return [
        str(x).strip() for x in raw or [] if str(x).strip() and not str(x).strip().startswith("#")
    ]


def _key_of(line: str) -> str:
    return line.partition("=")[0].strip().lower().replace("_", "-").lstrip("-")


def _bare(name: str) -> bool:
    return bool(name) and not any(c in name for c in "/\\") and ".." not in name


def _invalid(title: str, detail: str, hints: list[str]) -> AppError:
    return AppError(ErrorCode.VALIDATION_ERROR, title, detail, hints)


def validate(data: dict[str, Any], name: str) -> Recipe:
    """把一份提交上来的配方收紧成 `Recipe`。写错了当场说清，绝不悄悄存一份发出去必被拒的。"""
    name = str(name or "").strip()
    if not NAME_OK.match(name) or name.startswith(TELA_PREFIX):
        raise _invalid(
            "配方名不合法",
            f"{name!r}：只能用小写字母、数字、点、短横线和下划线，且不能以 {TELA_PREFIX} 开头。",
            ["例如 my-eros-8step", "给人看的名字写在「显示名」里，可以用中文"],
        )
    if any(r.name == name for r in BUILTIN):
        raise _invalid(
            "这个名字是内置配方",
            f"{name} 是内置的，不能覆盖。",
            ["换一个名字保存——内置配方可以「复制为我的配方」再改"],
        )
    label = str(data.get("label") or "").strip()
    if not label:
        raise _invalid(
            "配方还没有显示名", "显示名是界面上认它的那个名字。", ["填一个，例如「Eros 8 步」"]
        )
    roles = tuple(r for r in ROLES if r in (data.get("roles") or ROLES))
    if not roles:
        raise _invalid(
            "配方没有适用的镜头",
            "至少要适用于普通镜头或衔接与转场之一。",
            ["勾上至少一种"],
        )
    model = str(data.get("model") or "").strip()
    if model and not _bare(model):
        raise _invalid(
            "主模型要写文件名，不是路径",
            f"{model!r}：tela 在请求里只收裸文件名。",
            [
                "从下拉里选一个（它们来自模型视图 / tela 认得的模型）",
                "留空 = 用 tela 启动时加载的那个",
            ],
        )
    loras = _clean_lines(data.get("loras"))
    for lora in loras:
        if not _bare(lora.split(":", 1)[0]):
            raise _invalid(
                "LoRA 要写文件名，不是路径",
                f"{lora!r}：写成 文件名:强度，例如 turbo.safetensors:1.0。",
                ["文件要先在模型视图的 loras 里", "不带任何 LoRA 写 none"],
            )
    options = _clean_lines(data.get("options"))
    for line in options:
        key = _key_of(line)
        if "=" not in line or not key or not line.partition("=")[2].strip():
            raise _invalid(
                "采样选项要写成 key=value",
                f"{line!r} 不是 key=value。",
                ["每行一个，例如 steps=6、sampler=euler、cfg=1.0"],
            )
        if key in STARTUP_ONLY:
            raise _invalid(
                f"{key} 只能在启动 tela 时给",
                f"tela 在 HTTP 上拒收 {key}（每个请求都会被 400 挡回来）。",
                [
                    "LoRA 写到「启动时带的 LoRA」里，其余写到「启动参数」里",
                    "它们会出现在这份配方的启动命令上",
                ],
            )
        if key in RESERVED:
            raise _invalid(
                f"{key} 由镜头自己填",
                f"{key} 是本工具按每个镜头填的字段，写进配方会和镜头自己的值打架。",
                ["从采样选项里删掉这一行", "主模型写在上面的「主模型」里"],
            )
    startup = _clean_lines(data.get("startup"))
    for line in startup:
        if "=" not in line or not _key_of(line):
            raise _invalid(
                "启动参数要写成 key=value",
                f"{line!r} 不是 key=value。",
                ["每行一个，例如 quant=dit=w4a8、vram-budget=12gb"],
            )
    return Recipe(
        name=name,
        label=label[:40],
        description=str(data.get("description") or "").strip()[:400],
        roles=roles,
        model=model,
        loras=tuple(loras),
        startup=tuple(startup),
        options=tuple(options),
        source="user",
    )


def _user() -> list[Recipe]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("recipes") if isinstance(data, dict) else None
    out: list[Recipe] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            out.append(validate(row, str(row.get("name") or "")))
        except AppError:
            #: 手改坏的一条不该让整张表读不出来；它不会出现在列表里，重新保存即可。
            continue
    return out


def _write(rows: list[Recipe]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    payload = {"kind": "aivs-tela-recipes", "recipes": [r.to_dict() for r in rows]}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def from_preset(preset: dict[str, Any]) -> Recipe:
    """把 tela 自带的一份 preset（`local.presets_of` 的一行）读成配方。只读。"""
    model = ""
    loras: list[str] = []
    startup: list[str] = []
    options: list[str] = []
    for line in preset.get("options") or []:
        key, _, value = str(line).partition("=")
        key = key.strip().lower().replace("_", "-")
        if key == "checkpoint":
            model = value.strip()
        elif key == "lora":
            loras.append(value.strip())
        elif key in STARTUP_ONLY:
            startup.append(f"{key}={value.strip()}")
        else:
            options.append(f"{key}={value.strip()}")
    name = str(preset.get("name") or "")
    return Recipe(
        name=f"{TELA_PREFIX}{name}",
        label=f"tela · {name}",
        description=f"tela 自带的 preset（{name}.txt），原样读出来，只读。要改就复制成自己的配方。",
        model=model,
        loras=tuple(loras),
        startup=tuple(startup),
        options=tuple(options),
        source="tela",
    )


def _from_tela() -> list[Recipe]:
    home = str(settings.tela_home or "").strip()
    if not home or not Path(home).is_dir():
        return []
    return [from_preset(p) for p in local.presets_of(Path(home))]


def all_recipes() -> list[Recipe]:
    return [*BUILTIN, *_from_tela(), *_user()]


def find(name: str) -> Recipe | None:
    wanted = str(name or "").strip()
    return next((r for r in all_recipes() if r.name == wanted), None) if wanted else None


def save(name: str, data: dict[str, Any]) -> Recipe:
    recipe = validate(data, name)
    rows = [r for r in _user() if r.name != recipe.name]
    rows.append(recipe)
    _write(rows)
    return recipe


def delete(name: str) -> None:
    rows = _user()
    if not any(r.name == name for r in rows):
        raise AppError(
            ErrorCode.NOT_FOUND,
            "没有这份配方",
            f"「{name}」不在你自己的配方里（内置的与 tela 自带的不能删）。",
            ["刷新列表后重试"],
            {"name": name},
        )
    _write([r for r in rows if r.name != name])


def default_model() -> str:
    """所有配方共用的主模型（「Tela 引擎」页上选一次）。空 = 用 tela 启动时加载的那个。"""
    return str(settings.tela_model or "").strip()


def default_loras() -> list[str]:
    """所有配方共用的 LoRA（每行一个 `文件名:强度[:模式]`）。只在启动 tela 时生效。"""
    return _clean_lines(settings.tela_loras)


def model_of(recipe: Recipe | None) -> str:
    """这份配方最终用哪个主模型：配方自己写了就用它的，否则跟随共用的那一个。"""
    return (recipe.model if recipe else "") or default_model()


def loras_of(recipe: Recipe | None) -> list[str]:
    return list(recipe.loras) if recipe and recipe.loras else default_loras()


def choices() -> dict[str, list[str]]:
    """下拉框的候选：模型视图里现成的文件名（主模型 / LoRA 各一份）。没建视图就是空的。"""
    out: dict[str, list[str]] = {"models": [], "loras": []}
    view = str(settings.tela_models_view or "").strip()
    for key, folder in (("models", "diffusion_models"), ("loras", "loras")):
        target = Path(view) / folder if view else None
        if target is None or not target.is_dir():
            continue
        try:
            out[key] = sorted(
                (p.name for p in target.iterdir() if p.name.lower().endswith(".safetensors")),
                key=str.lower,
            )
        except OSError:
            continue
    return out


def _in_view(folder: str) -> set[str] | None:
    """模型视图某个子目录里的文件名（小写）。没配视图 / 目录不在 → `None`（不知道）。"""
    view = str(settings.tela_models_view or "").strip()
    target = Path(view) / folder if view else None
    if target is None or not target.is_dir():
        return None
    try:
        return {p.name.lower() for p in target.iterdir()}
    except OSError:
        return None


def missing_of(recipe: Recipe) -> dict[str, Any] | None:
    """这份配方点名的文件有哪些不在模型视图里。`None` = 没法判断（还没建视图）。"""
    models, loras = _in_view("diffusion_models"), _in_view("loras")
    if models is None and loras is None:
        return None
    lora_files = [x.split(":", 1)[0] for x in recipe.loras if x.lower() not in ("none", "off")]
    return {
        "model": bool(recipe.model) and models is not None and recipe.model.lower() not in models,
        "loras": [f for f in lora_files if loras is not None and f.lower() not in loras],
    }


def listing() -> dict[str, Any]:
    """「Tela 引擎」页那张配方表：全部配方 + 每个角色现在选的哪一份 + 缺不缺文件。"""
    rows = []
    for recipe in all_recipes():
        row = recipe.to_dict()
        row["missing"] = missing_of(recipe)
        rows.append(row)
    return {
        "recipes": rows,
        "selected": {
            "r2v": str(settings.tela_r2v_recipe or ""),
            "flf": str(settings.tela_flf_recipe or ""),
        },
        "roles": [{"id": r, "label": ROLE_LABEL[r]} for r in ROLES],
        "startup_only": sorted(STARTUP_ONLY),
        #: 共用的主模型与 LoRA（选一次，所有配方跟着用）+ 下拉框的候选。
        "defaults": {"model": default_model(), "loras": default_loras()},
        "choices": choices(),
    }


def missing_error(name: str, role: str) -> AppError:
    return AppError(
        ErrorCode.MISSING_CAPABILITY,
        "选的 Tela 配方不在了",
        f"{ROLE_LABEL.get(role, role)}选的配方「{name}」找不到——它可能被删掉了，"
        "或者它是 tela 自带的 preset 而本地 tela 目录换了位置。",
        [
            "到「Tela 引擎」页的「配方」里重新选一份",
            "或把这一格改成「不用配方」：照 tela 启动时的设置出片",
        ],
        {"recipe": name, "role": role},
    )
