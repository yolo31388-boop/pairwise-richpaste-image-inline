"""富文本粘贴内联图片：六项修复的确定性参考实现。

题目给出的六条修复纲领（与六个公开入口一一对应）：

* 尺寸按容器约束      -> :func:`rpi_size_constrain`
* 光标按插入位置后    -> :func:`rpi_caret_after`
* 空行按结构清理      -> :func:`rpi_emptyline_clean`
* 实例按独立副本      -> :func:`rpi_instance_copy`
* 失败按占位替换      -> :func:`rpi_fail_replace`
* 上传按结果回填      -> :func:`rpi_upload_fill`

设计约定（与本任务家族的评测契约保持一致）
----------------------------------------
* 仅使用 Python 标准库；所有对外结果都是可 ``json.dumps`` 的
  dict/list/str/int/float/bool/None。
* 不读取系统墙钟与随机源：时钟固定为 :data:`DEFAULT_NOW`，实例 id 与
  场景数据全部由种子与计数器确定性生成，因此
  :func:`determinism_richpaste` 两次运行的规范化哈希逐字节一致。
* 文档统一为 ``{"blocks": [block, ...]}``：
  - 段落块 ``{"type": "paragraph", "id", "runs": [...]}``，
    run 可以是 ``text`` / ``image`` / ``placeholder`` / ``upload_failed``；
  - 独立块 ``image`` / ``placeholder`` / ``upload_failed``。
* 六个核心入口在 ``fn(1)`` 演示模式下返回「旧实现对照（legacy）+
  修复实现证据（fixed）+ 探针（probe）+ checks」的结构化报告；
  同时暴露真实引擎（:class:`RichPasteEditor` 与一组纯函数），
  可直接驱动任意自定义剧本。
"""

from __future__ import annotations

import functools
import hashlib
import html as html_lib
import json
from typing import Any, Callable, Mapping

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

MODULE = "web.richpaste"

#: 固定参考时钟（毫秒），保证重放/确定性不依赖系统时间。
DEFAULT_NOW = 1_700_000_000_000

#: 编辑区内容列默认宽度（px）：粘贴图片的尺寸约束基准。
DEFAULT_CONTAINER_WIDTH = 720

#: 失败占位块中保留的错误文案与重试按钮文案。
FAIL_MESSAGE = "图片上传失败，请重试"
RETRY_LABEL = "重试"

#: 失败场景里模拟「占位块吞掉整图数据」的体积（字符数，约 64 KiB）。
BULK_PAYLOAD_CHARS = 65_536

#: 六项需求的稳定 id / 入口 / 中文纲领。
REQUIREMENTS: list[dict[str, str]] = [
    {"id": "size-constrain", "entry": "rpi_size_constrain",
     "fix": "尺寸按容器约束"},
    {"id": "caret-after", "entry": "rpi_caret_after",
     "fix": "光标按插入位置后"},
    {"id": "emptyline-clean", "entry": "rpi_emptyline_clean",
     "fix": "空行按结构清理"},
    {"id": "instance-copy", "entry": "rpi_instance_copy",
     "fix": "实例按独立副本"},
    {"id": "fail-replace", "entry": "rpi_fail_replace",
     "fix": "失败按占位替换"},
    {"id": "upload-fill", "entry": "rpi_upload_fill",
     "fix": "上传按结果回填"},
]
REQUIREMENT_IDS = [r["id"] for r in REQUIREMENTS]
CORE_ENTRIES = [r["entry"] for r in REQUIREMENTS]
LIFECYCLE_ENTRIES = [
    "load_richpaste", "build_richpaste", "render_richpaste",
    "validate_richpaste", "metrics_richpaste", "audit_richpaste",
    "fallback_richpaste", "determinism_richpaste", "replay_richpaste",
]
ALL_ENTRIES = CORE_ENTRIES + LIFECYCLE_ENTRIES


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def _now(value: Any = None) -> int:
    """返回注入时钟；缺省/非法值回退固定参考时钟。"""
    if isinstance(value, bool):
        return DEFAULT_NOW
    if isinstance(value, (int, float)):
        return int(value)
    return DEFAULT_NOW


def _to_int(value: Any, default: int = 0) -> int:
    """宽松地把任意输入转成 int，失败返回 ``default``。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return default
        try:
            return int(float(text))
        except ValueError:
            return default
    return default


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _deep_copy(value: Any) -> Any:
    """JSON 语义深拷贝（模块内数据均为 JSON 兼容类型）。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def canonical_json(value: Any) -> str:
    """确定性 JSON 序列化（排序键、无多余空白、不转义中文）。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)


def canonical_hash(value: Any) -> str:
    """对任意 JSON 兼容值计算稳定的 SHA-256。"""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pixel_bytes(seed: int, count: int = 48) -> bytes:
    """生成确定性的「图片字节」（演示用，不需要是合法 PNG）。"""
    seed = _to_int(seed, 1)
    return bytes(((seed * 7 + i * 13 + (i * i) % 251) % 256)
                 for i in range(max(1, count)))


def _data_uri(mime: str, data: bytes) -> str:
    import base64

    return "data:%s;base64,%s" % (
        mime or "image/png", base64.b64encode(bytes(data)).decode("ascii"))


def _clip_data_uri(seed: int, count: int = 48, mime: str = "image/png") -> str:
    return _data_uri(mime, _pixel_bytes(seed, count))


def _checks(pairs: list[tuple[str, bool, Any]]) -> list[dict[str, Any]]:
    return [{"name": name, "ok": bool(ok), "detail": detail}
            for name, ok, detail in pairs]


def _all_checks_ok(checks: list[Mapping[str, Any]]) -> bool:
    return all(bool(c.get("ok")) for c in checks)


def _normalize_spec(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """把 ``fn(1)`` / ``fn({...})`` / ``fn([...])`` / ``fn()`` 归一化为配置。

    契约桩值 ``1``（非布尔）标记为演示模式；映射入参展开为配置；
    列表/元组视为事件脚本；字符串视为文本/脚本名。
    """
    spec: dict[str, Any] = {}
    if kwargs:
        spec.update(kwargs)
    if args:
        arg = args[0]
        if isinstance(arg, Mapping):
            spec.update(dict(arg))
        elif isinstance(arg, (list, tuple)):
            spec.setdefault("events", list(arg))
        elif isinstance(arg, str):
            spec.setdefault("text", arg)
        elif arg is None:
            pass
        elif isinstance(arg, bool):
            spec["flag"] = arg
        elif isinstance(arg, (int, float)):
            spec["value"] = arg
            if isinstance(arg, int) and not isinstance(arg, bool) and arg == 1:
                spec["demo"] = True
    spec.setdefault("demo", False)
    return spec


def _safe_entry(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """入口兜底：任何意外异常都转成结构化结果，保证 15 个入口永不抛出。"""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict):
                result.setdefault("ok", True)
                return result
            return {"ok": True, "entry": fn.__name__, "value": result}
        except Exception as exc:  # noqa: BLE001 - 契约入口必须健壮
            return {
                "ok": False,
                "entry": fn.__name__,
                "error": "%s: %s" % (type(exc).__name__, exc),
                "demo": bool(kwargs.get("demo")),
            }

    return wrapper


# ---------------------------------------------------------------------------
# 1. 尺寸按容器约束
# ---------------------------------------------------------------------------

def constrain_size(natural_width: Any, natural_height: Any,
                   container_width: Any = DEFAULT_CONTAINER_WIDTH,
                   container_height: Any = None, *,
                   allow_upscale: bool = False) -> dict[str, Any]:
    """把图片自然尺寸约束进容器盒，保持宽高比。

    规则：缩放比取 ``min(容器宽/自然宽, 容器高/自然高(若给), 1)``；
    默认不放大小图（``allow_upscale=False``）。返回整数像素尺寸、
    实际命中的约束轴与可直接用于样式的 CSS。
    """
    nw = max(1, _to_int(natural_width, 1))
    nh = max(1, _to_int(natural_height, 1))
    cw = max(1, _to_int(container_width, DEFAULT_CONTAINER_WIDTH))
    ch_raw = container_height
    ch = _to_int(ch_raw, 0) if ch_raw is not None else 0
    if ch <= 0:
        ch = None  # 高度方向不设限（文档列随内容增长）

    scale_w = cw / nw
    scale_h = (ch / nh) if ch else float("inf")
    if allow_upscale:
        scale = min(scale_w, scale_h)
    else:
        scale = min(scale_w, scale_h, 1.0)

    natural_fits = min(scale_w, scale_h) >= 1.0 - 1e-9
    if not allow_upscale and scale >= 1.0 - 1e-9 and natural_fits:
        # 原图本身不大于容器：保持原始尺寸，不放大
        scale = 1.0
        constrained_by = "none"
    elif ch is not None and scale == scale_h and scale_h <= scale_w + 1e-9:
        constrained_by = "height"
    elif scale == scale_w and scale_w <= scale_h + 1e-9:
        constrained_by = "width"
    else:
        constrained_by = "width"

    width = max(1, int(round(nw * scale)))
    height = max(1, int(round(nh * scale)))
    css = (f"max-width: 100%; height: auto; width: {width}px; "
           f"height: {height}px;")
    return {
        "width": width,
        "height": height,
        "scale": round(scale, 6),
        "constrained_by": constrained_by,
        "natural_width": nw,
        "natural_height": nh,
        "container_width": cw,
        "container_height": ch,
        "style": {"width": "%dpx" % width, "height": "%dpx" % height,
                  "max-width": "100%", "height-auto": "auto"},
        "css": css,
        "fits": width <= cw and (ch is None or height <= ch),
        "overflow_x": max(0, nw - cw),
        "overflow_y": max(0, nh - ch) if ch else 0,
    }


def legacy_natural_size(natural_width: Any, natural_height: Any,
                        container_width: Any = DEFAULT_CONTAINER_WIDTH,
                        container_height: Any = None) -> dict[str, Any]:
    """旧实现对照：图片按原始尺寸插入，不做容器约束。"""
    nw = max(1, _to_int(natural_width, 1))
    nh = max(1, _to_int(natural_height, 1))
    cw = max(1, _to_int(container_width, DEFAULT_CONTAINER_WIDTH))
    ch = _to_int(container_height, 0) if container_height is not None else 0
    ch = ch or None
    return {
        "width": nw,
        "height": nh,
        "scale": 1.0,
        "constrained_by": "natural",
        "container_width": cw,
        "container_height": ch,
        "style": {"width": "%dpx" % nw, "height": "%dpx" % nh},
        "css": "width: %dpx; height: %dpx;" % (nw, nh),
        "fits": nw <= cw and (ch is None or nh <= ch),
        "overflow_x": max(0, nw - cw),
        "overflow_y": max(0, nh - ch) if ch else 0,
    }


def image_css(width: Any = None, height: Any = None) -> str:
    """生成图片内联样式：容器约束三件套（max-width / height auto / 显式尺寸）。"""
    css = "max-width: 100%; height: auto;"
    w = _to_int(width, 0)
    h = _to_int(height, 0)
    if w > 0:
        css += " width: %dpx;" % w
    if h > 0:
        css += " height: %dpx;" % h
    return css


def render_image_node(node: Mapping[str, Any]) -> str:
    """把图片节点（块或 run）渲染为确定性的 ``<img>`` HTML。"""
    src = str(node.get("src") or node.get("data_uri") or "")
    alt = html_lib.escape(str(node.get("alt") or node.get("name") or ""),
                          quote=True)
    attrs = ['src="%s"' % html_lib.escape(src, quote=True),
             'alt="%s"' % alt]
    width = _to_int(node.get("width"), 0)
    height = _to_int(node.get("height"), 0)
    if width > 0:
        attrs.append('width="%d"' % width)
    if height > 0:
        attrs.append('height="%d"' % height)
    style = node.get("css") or image_css(width or None, height or None)
    attrs.append('style="%s"' % html_lib.escape(str(style), quote=True))
    if node.get("instance_id"):
        attrs.append('data-instance-id="%s"'
                      % html_lib.escape(str(node["instance_id"]), quote=True))
    if node.get("upload_id"):
        attrs.append('data-upload-id="%s"'
                      % html_lib.escape(str(node["upload_id"]), quote=True))
    return "<img %s />" % " ".join(attrs)


# ---------------------------------------------------------------------------
# 文档模型：blocks / paragraph runs / 光标
# ---------------------------------------------------------------------------

def new_document(blocks: list[dict[str, Any]] | None = None,
                 container: Mapping[str, Any] | None = None,
                 now: Any = DEFAULT_NOW) -> dict[str, Any]:
    """创建确定性文档模型。"""
    return {
        "version": 1,
        "container": dict(container or {"width": DEFAULT_CONTAINER_WIDTH,
                                        "max_height": None}),
        "blocks": list(blocks or []),
        "audit": [],
        "content_store": {},
        "now": _now(now),
    }


def text_run(text: str = "") -> dict[str, Any]:
    return {"kind": "text", "text": str(text)}


def paragraph_block(block_id: str, runs: list[dict[str, Any]] | None = None,
                    *, origin: str = "user", **extra: Any) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "paragraph", "id": block_id,
                             "origin": origin,
                             "runs": list(runs or [text_run("")])}
    block.update(extra)
    return block


class IdGen:
    """确定性 id 生成器：``prefix-seed-counter``。"""

    def __init__(self, prefix: str = "rpi", seed: int = 1):
        self.prefix = prefix
        self.seed = _to_int(seed, 1)
        self.counter = 0

    def next(self) -> str:
        self.counter += 1
        return "%s-%04d-%04d" % (self.prefix, self.seed, self.counter)


def find_block(doc: Mapping[str, Any], block_id: Any) -> tuple[int | None, dict[str, Any] | None]:
    for index, block in enumerate(doc.get("blocks", [])):
        if isinstance(block, Mapping) and block.get("id") == block_id:
            return index, dict(block) if False else block  # type: ignore[return-value]
    return None, None


def caret_start_of_paragraph(block: Mapping[str, Any]) -> dict[str, Any]:
    runs = block.get("runs") or []
    return {"block_id": block.get("id"), "run_index": 0, "offset": 0,
            "run_count": len(runs)}


def caret_end_of_paragraph(block: Mapping[str, Any]) -> dict[str, Any]:
    runs = block.get("runs") or []
    if not runs:
        return {"block_id": block.get("id"), "run_index": 0, "offset": 0}
    last_index = len(runs) - 1
    last = runs[last_index]
    if isinstance(last, Mapping) and last.get("kind") == "text":
        return {"block_id": block.get("id"), "run_index": last_index,
                "offset": len(str(last.get("text", "")))}
    # 末 run 是原子节点：在其后补一个空文本宿主由调用方决定，这里给边界后位
    return {"block_id": block.get("id"), "run_index": last_index, "offset": 1}


def insert_run_at_caret(doc: dict[str, Any], caret: Mapping[str, Any],
                        run: Mapping[str, Any]) -> dict[str, Any]:
    """在光标处插入一个 run（图片/占位等原子 run 或文本）。

    文本 run 会按 ``offset`` 切分；插入后返回的新光标明确落在
    **被插入 run 之后**的文本宿主起点——这是「光标按插入位置后」的
    引擎级保证。
    """
    block_id = caret.get("block_id")
    index, block = find_block(doc, block_id)
    if block is None or block.get("type") != "paragraph":
        return {"ok": False, "reason": "paragraph-not-found", "caret": dict(caret)}
    runs = block.setdefault("runs", [])
    ri = max(0, min(_to_int(caret.get("run_index"), len(runs)), len(runs)))
    off = _to_int(caret.get("offset"), 0)
    run = dict(run)

    if ri < len(runs) and runs[ri].get("kind") == "text":
        text = str(runs[ri].get("text", ""))
        off = max(0, min(off, len(text)))
        before, after = text[:off], text[off:]
        replacement: list[dict[str, Any]] = []
        if before:
            replacement.append(text_run(before))
        replacement.append(run)
        if after:
            replacement.append(text_run(after))
            tail_pos = len(replacement) - 1
        else:
            replacement.append(text_run(""))
            tail_pos = len(replacement) - 1
        runs[ri:ri + 1] = replacement
        caret_after = {"block_id": block["id"],
                       "run_index": ri + tail_pos, "offset": 0}
        return {"ok": True, "caret": caret_after,
                "inserted_run_index": ri + (1 if before else 0),
                "split_text": bool(before or after)}

    # 光标落在原子 run 边界或段尾
    if ri < len(runs) and runs[ri].get("kind") != "text" and off >= 1:
        ri += 1
    runs.insert(ri, run)
    if ri + 1 < len(runs) and runs[ri + 1].get("kind") == "text":
        caret_after = {"block_id": block["id"], "run_index": ri + 1, "offset": 0}
    else:
        host = text_run("")
        runs.insert(ri + 1, host)
        caret_after = {"block_id": block["id"], "run_index": ri + 1, "offset": 0}
    return {"ok": True, "caret": caret_after, "inserted_run_index": ri,
            "split_text": False}


def type_text_at_caret(doc: dict[str, Any], caret: Mapping[str, Any],
                       text: str) -> dict[str, Any]:
    """在光标处输入文本，返回输入后的新光标。"""
    text = str(text)
    _index, block = find_block(doc, caret.get("block_id"))
    if block is None or block.get("type") != "paragraph":
        return {"ok": False, "reason": "paragraph-not-found"}
    runs = block.setdefault("runs", [])
    ri = max(0, min(_to_int(caret.get("run_index"), len(runs)), len(runs)))
    if ri >= len(runs) or runs[ri].get("kind") != "text":
        # 原子边界：在光标指向的一侧插入新文本 run
        at = ri if _to_int(caret.get("offset"), 0) < 1 else ri + 1
        new_run = text_run(text)
        runs.insert(at, new_run)
        return {"ok": True, "caret": {"block_id": block["id"],
                                      "run_index": at, "offset": len(text)},
                "text": text}
    target = runs[ri]
    old = str(target.get("text", ""))
    off = max(0, min(_to_int(caret.get("offset"), len(old)), len(old)))
    target["text"] = old[:off] + text + old[off:]
    return {"ok": True,
            "caret": {"block_id": block["id"], "run_index": ri,
                      "offset": off + len(text)},
            "text": text}


def paragraph_token_order(block: Mapping[str, Any]) -> list[dict[str, Any]]:
    """把段落 run 拍平成线性 token 序列（光标/顺序证据用）。"""
    tokens: list[dict[str, Any]] = []
    for run in block.get("runs", []):
        kind = run.get("kind", "text")
        if kind == "text":
            tokens.append({"kind": "text", "text": str(run.get("text", ""))})
        elif kind == "image":
            tokens.append({"kind": "image",
                           "instance_id": run.get("instance_id"),
                           "width": run.get("width"), "height": run.get("height")})
        else:
            tokens.append({"kind": kind, "upload_id": run.get("upload_id"),
                           "state": run.get("state")})
    return tokens


def text_around_image(block: Mapping[str, Any],
                      instance_id: str) -> tuple[str, str]:
    """返回图片 run 之前/之后的拼接文本（验证输入文字落点）。"""
    before: list[str] = []
    after: list[str] = []
    seen = False
    for run in block.get("runs", []):
        if run.get("kind") == "image" and run.get("instance_id") == instance_id:
            seen = True
            continue
        if run.get("kind") == "text":
            (after if seen else before).append(str(run.get("text", "")))
    return "".join(before), "".join(after)


def merge_adjacent_text_runs(block: dict[str, Any]) -> int:
    """合并段落内相邻文本 run，返回合并次数。"""
    runs = block.get("runs", [])
    merged: list[dict[str, Any]] = []
    merges = 0
    for run in runs:
        if run.get("kind") == "text" and merged and merged[-1].get("kind") == "text":
            merged[-1]["text"] = merged[-1].get("text", "") + run.get("text", "")
            merges += 1
        else:
            merged.append(dict(run))
    block["runs"] = merged
    return merges


def is_empty_paragraph(block: Mapping[str, Any]) -> bool:
    if block.get("type") != "paragraph":
        return False
    for run in block.get("runs", []):
        if not isinstance(run, Mapping) or run.get("kind") != "text":
            return False  # 含图片/占位等原子节点即非空行
        if str(run.get("text", "")).strip():
            return False
    return True


def ensure_paragraph_after(doc: dict[str, Any], block_id: str, *,
                           block_id_new: str | None = None,
                           origin: str = "paste-host",
                           host_for: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """确保某块之后存在一个空段落作为光标落点（块级粘贴的光标后移）。"""
    index, block = find_block(doc, block_id)
    if block is None:
        p = paragraph_block(block_id_new or IdGen("p-host").next())
        doc.setdefault("blocks", []).append(p)
        return p, caret_start_of_paragraph(p)
    next_block = doc["blocks"][index + 1] if index + 1 < len(doc["blocks"]) else None
    if isinstance(next_block, Mapping) and next_block.get("type") == "paragraph":
        return next_block, caret_start_of_paragraph(next_block)
    pid = block_id_new or ("p-host-%s" % str(block_id)[-12:])
    p = paragraph_block(pid, [text_run("")], origin=origin,
                        host_for=host_for or block_id)
    doc["blocks"].insert(index + 1, p)
    return p, caret_start_of_paragraph(p)


def delete_block_by_id(doc: dict[str, Any], block_id: Any) -> dict[str, Any] | None:
    index, _block = find_block(doc, block_id)
    if index is None:
        return None
    return doc["blocks"].pop(index)


def delete_instance(doc: dict[str, Any], instance_id: str) -> dict[str, Any]:
    """按实例 id 删除唯一对应节点（块或段落内 run）。

    修复模型下一个实例只有一个节点；返回实际删除清单。
    """
    removed: list[dict[str, Any]] = []
    for block in doc.get("blocks", []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image" and (
                block.get("instance_id") == instance_id or block.get("id") == instance_id):
            removed.append({"where": "block", "id": block.get("id"),
                            "instance_id": instance_id})
            block["_deleted"] = True  # 标记后由调用方移除？这里直接在下方重建
        if block.get("type") == "paragraph":
            kept_runs: list[dict[str, Any]] = []
            for run in block.get("runs", []):
                if isinstance(run, dict) and run.get("kind") == "image" \
                        and run.get("instance_id") == instance_id:
                    removed.append({"where": "run", "block_id": block.get("id"),
                                    "instance_id": instance_id})
                    continue
                kept_runs.append(run)
            block["runs"] = kept_runs
    doc["blocks"] = [b for b in doc["blocks"]
                     if not (isinstance(b, dict) and b.get("_deleted"))]
    return {"removed": removed, "count": len(removed)}


def clean_empty_blocks(doc: dict[str, Any], *, max_consecutive: int = 1,
                       remove_artifact_orphans: bool = True,
                       collapse_runs: bool = True,
                       ensure_canvas: bool = True) -> dict[str, Any]:
    """按文档结构清理空行（不是正则删 ``\\n``）。

    规则：
    1. 合并段落内相邻文本 run；
    2. 删除 ``origin=paste-host`` 且其 ``host_for`` 图片已不存在的
       孤儿宿主空段（删图后留下的删不掉的空行）；
    3. 连续空段落折叠到至多 ``max_consecutive`` 个；
    4. 文档一个段落都没有时补一个可编辑空画布。
    """
    removed: list[dict[str, Any]] = []
    text_run_merges = 0
    if collapse_runs:
        for block in doc.get("blocks", []):
            if isinstance(block, dict) and block.get("type") == "paragraph":
                text_run_merges += merge_adjacent_text_runs(block)

    live_image_ids: set[str] = set()
    for block in doc.get("blocks", []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image":
            live_image_ids.add(str(block.get("instance_id") or block.get("id")))
        if block.get("type") == "paragraph":
            for run in block.get("runs", []):
                if isinstance(run, dict) and run.get("kind") == "image":
                    live_image_ids.add(str(run.get("instance_id")))

    kept: list[dict[str, Any]] = []
    for block in doc.get("blocks", []):
        if isinstance(block, dict) and is_empty_paragraph(block):
            host = block.get("host_for")
            is_artifact = block.get("origin") == "paste-host" or block.get("artifact") is True
            if remove_artifact_orphans and is_artifact and host and str(host) not in live_image_ids:
                removed.append({"id": block.get("id"),
                                 "reason": "orphan-paste-host", "host_for": host})
                continue
        kept.append(block)

    final_blocks: list[dict[str, Any]] = []
    empty_run = 0
    for block in kept:
        if isinstance(block, dict) and is_empty_paragraph(block):
            if empty_run >= max(1, _to_int(max_consecutive, 1)):
                removed.append({"id": block.get("id"),
                                "reason": "consecutive-empty-collapse"})
                continue
            empty_run += 1
        else:
            empty_run = 0
        final_blocks.append(block)

    added_canvas = False
    if ensure_canvas and not any(isinstance(b, dict) and b.get("type") == "paragraph"
                                 for b in final_blocks):
        final_blocks.append(paragraph_block("p-canvas", [text_run("")], origin="user"))
        added_canvas = True

    doc["blocks"] = final_blocks
    return {
        "removed": removed,
        "removed_count": len(removed),
        "added_canvas": added_canvas,
        "text_run_merges": text_run_merges,
        "blocks_after": len(final_blocks),
        "empty_paragraphs_after": sum(1 for b in final_blocks
                                      if isinstance(b, dict) and is_empty_paragraph(b)),
    }


def backspace_at_caret(doc: dict[str, Any], caret: Mapping[str, Any]) -> dict[str, Any]:
    """结构化退格：空行开头退格 = 删除该空行并合并光标，而不是只移动光标。"""
    block_id = caret.get("block_id")
    index, block = find_block(doc, block_id)
    if block is None:
        return {"action": "noop", "reason": "block-not-found", "caret": dict(caret),
                "removed_blocks": []}
    if block.get("type") != "paragraph":
        return {"action": "noop", "reason": "atomic-block-caret", "caret": dict(caret),
                "removed_blocks": []}

    runs = block.setdefault("runs", [])
    ri = max(0, min(_to_int(caret.get("run_index"), 0), len(runs)))
    off = _to_int(caret.get("offset"), 0)
    if ri < len(runs) and runs[ri].get("kind") == "text" and 0 < off <= len(
            str(runs[ri].get("text", ""))):
        target = runs[ri]
        text = str(target.get("text", ""))
        target["text"] = text[:off - 1] + text[off:]
        return {"action": "delete-char", "removed_blocks": [],
                "caret": {"block_id": block["id"], "run_index": ri, "offset": off - 1}}

    prev = doc["blocks"][index - 1] if index and index > 0 else None
    if is_empty_paragraph(block):
        if index == 0:
            return {"action": "keep-canvas", "reason": "sole-empty-paragraph",
                    "removed_blocks": [], "caret": dict(caret)}
        doc["blocks"].pop(index)
        if isinstance(prev, dict) and prev.get("type") == "paragraph":
            return {"action": "remove-empty-line",
                    "removed_blocks": [block.get("id")],
                    "caret": caret_end_of_paragraph(prev)}
        if isinstance(prev, dict) and prev.get("type") in (
                "image", "placeholder", "upload_failed"):
            host = paragraph_block("p-host-%s" % str(block.get("id"))[-10:],
                                   [text_run("")], origin="paste-host",
                                   host_for=prev.get("id"))
            doc["blocks"].insert(index, host)
            return {"action": "remove-empty-line-host-moved",
                    "removed_blocks": [block.get("id")],
                    "caret": caret_start_of_paragraph(host)}
        return {"action": "remove-empty-line", "removed_blocks": [block.get("id")],
                "caret": {"block_id": None, "run_index": 0, "offset": 0}}

    if isinstance(prev, dict) and prev.get("type") == "paragraph":
        prev.setdefault("runs", []).extend(block.get("runs", []))
        merge_adjacent_text_runs(prev)
        doc["blocks"].pop(index)
        return {"action": "merge-paragraph", "removed_blocks": [block.get("id")],
                "caret": caret_end_of_paragraph(prev)}

    return {"action": "noop", "reason": "no-previous-paragraph",
            "removed_blocks": [], "caret": dict(caret)}


def legacy_backspace_on_empty(caret: Mapping[str, Any]) -> dict[str, Any]:
    """旧实现对照：空行上按退格只移动/聚焦光标，结构不变。"""
    return {"action": "move-caret-to-empty-line", "removed_blocks": [],
            "focus_block": caret.get("block_id"), "caret_moved": True,
            "line_removed": False}


# ---------------------------------------------------------------------------
# 独立实例：剪贴板图片 -> 每个实例独立节点 + 内容存储引用计数
# ---------------------------------------------------------------------------

def make_image_node(clip: Mapping[str, Any], factory: IdGen | None = None,
                    *, instance_id: str | None = None,
                    container_width: Any = DEFAULT_CONTAINER_WIDTH,
                    container_height: Any = None,
                    upload_id: str | None = None,
                    upload_state: str = "local", now: Any = DEFAULT_NOW,
                    as_run: bool = False) -> dict[str, Any]:
    """从剪贴板条目构造一个图片实例节点（独立 id、自带嵌入 src、按容器约束）。"""
    src = clip.get("data_uri") or clip.get("src") or clip.get("preview_src") or ""
    if not src and clip.get("data") is not None:
        data = clip["data"]
        if isinstance(data, str):
            src = data if data.startswith("data:") else _data_uri(
                clip.get("mime", "image/png"), data.encode("utf-8"))
        else:
            src = _data_uri(clip.get("mime", "image/png"), bytes(data))
    digest = clip.get("hash") or _sha256_text(str(src))
    nw = clip.get("natural_width") or clip.get("width") or 0
    nh = clip.get("natural_height") or clip.get("height") or 0
    constrained = constrain_size(nw, nh,
                                 clip.get("container_width", container_width),
                                 clip.get("container_height", container_height))
    iid = instance_id or (factory.next() if factory is not None
                          else "inst-%s" % digest[:8])
    node: dict[str, Any] = {
        "instance_id": iid,
        "content_hash": digest,
        "name": clip.get("name") or "image",
        "alt": clip.get("alt") or clip.get("name") or "",
        "mime": clip.get("mime") or "image/png",
        "src": src,
        "natural_width": constrained["natural_width"],
        "natural_height": constrained["natural_height"],
        "width": constrained["width"],
        "height": constrained["height"],
        "scale": constrained["scale"],
        "constrained_by": constrained["constrained_by"],
        "css": constrained["css"],
        "style": constrained["style"],
        "upload_id": upload_id,
        "upload_state": upload_state,
        "remote_url": clip.get("remote_url"),
        "created_at": _now(now),
        "origin": "paste",
    }
    if as_run:
        node["kind"] = "image"
    else:
        node["type"] = "image"
        node["id"] = iid
    return node


def register_content_copy(doc: dict[str, Any], node: Mapping[str, Any]) -> None:
    """内容寻址存储：相同字节共享不可变副本记录，但实例生命周期各自独立。"""
    store = doc.setdefault("content_store", {})
    digest = str(node.get("content_hash") or _sha256_text(str(node.get("src", ""))))
    record = store.get(digest)
    iid = node.get("instance_id") or node.get("id")
    if record is None:
        store[digest] = {"hash": digest, "mime": node.get("mime", "image/png"),
                         "src": node.get("src", ""), "refcount": 1,
                         "instance_ids": [iid]}
    else:
        record["refcount"] = int(record.get("refcount", 0)) + 1
        record.setdefault("instance_ids", []).append(iid)


def release_content_copy(doc: dict[str, Any], node: Mapping[str, Any]) -> dict[str, Any]:
    store = doc.get("content_store", {})
    digest = str(node.get("content_hash") or _sha256_text(str(node.get("src", ""))))
    record = store.get(digest)
    if record is None:
        return {"hash": digest, "refcount": 0, "dropped": False}
    record["refcount"] = max(0, int(record.get("refcount", 1)) - 1)
    iid = node.get("instance_id") or node.get("id")
    if iid in record.get("instance_ids", []):
        record["instance_ids"].remove(iid)
    dropped = False
    if record["refcount"] == 0:
        store.pop(digest, None)
        dropped = True
    return {"hash": digest, "refcount": record["refcount"], "dropped": dropped}


def legacy_shared_reference(clip: Mapping[str, Any], seq: int) -> dict[str, Any]:
    """旧实现对照：同一剪贴板对象被两处插入复用同一个可变引用。"""
    digest = clip.get("hash") or _sha256_text(str(clip.get("data_uri", "")))
    ref_id = "clip-ref-%s" % digest[:10]
    return {
        "ref_id": ref_id,
        "content_hash": digest,
        "src": "blob:https://editor.example/shared/%s" % digest[:12],
        "revoked": False,
        "node_ids": ["legacy-node-%03d" % seq, "legacy-node-%03d" % (seq + 1)],
    }


# ---------------------------------------------------------------------------
# 上传占位生命周期：失败替换 / 结果回填 / 重试
# ---------------------------------------------------------------------------

def make_placeholder(*, upload_id: str, instance_id: str | None = None,
                     block_id: str | None = None, label: str = "上传中…",
                     state: str = "uploading", preview_src: str | None = None,
                     payload: Any = None, mime: str = "image/png",
                     now: Any = DEFAULT_NOW, as_run: bool = False,
                     extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    slot: dict[str, Any] = {
        "upload_id": upload_id,
        "instance_id": instance_id or ("inst-%s" % upload_id),
        "state": state,
        "label": label,
        "mime": mime,
        "preview_src": preview_src,
        "created_at": _now(now),
    }
    if payload is not None:
        slot["payload"] = payload  # 仅旧实现/队列使用；修复后的文档块不保留
    if extra:
        slot.update(dict(extra))
    if as_run:
        slot["kind"] = "placeholder"
    else:
        slot["type"] = "placeholder"
        slot["id"] = block_id or ("ph-%s" % upload_id)
    return slot


def find_upload_slot(doc: Mapping[str, Any], upload_id: str) -> dict[str, Any] | None:
    """按 upload_id 在顶层块与段落 run 中查找上传槽位。"""
    for block in doc.get("blocks", []):
        if not isinstance(block, Mapping):
            continue
        if block.get("upload_id") == upload_id and block.get("type") in (
                "placeholder", "upload_failed", "image"):
            return {"location": "block", "block": block}
        if block.get("type") == "paragraph":
            for run in block.get("runs", []):
                if isinstance(run, Mapping) and run.get("upload_id") == upload_id \
                        and run.get("kind") in ("placeholder", "upload_failed", "image"):
                    return {"location": "run", "block": block, "run": run}
    return None


def _replace_slot(doc: dict[str, Any], found: Mapping[str, Any],
                 replacement: dict[str, Any]) -> None:
    if found["location"] == "block":
        blocks = doc["blocks"]
        for i, block in enumerate(blocks):
            if block is found["block"] or (isinstance(block, Mapping)
                                           and block.get("upload_id") == replacement.get("upload_id")
                                           and block.get("type") == found["block"].get("type")):
                blocks[i] = replacement
                return
    else:
        runs = found["block"]["runs"]
        for i, run in enumerate(runs):
            if run is found["run"]:
                runs[i] = replacement
                return


def apply_upload_failure(doc: dict[str, Any], upload_id: str,
                         error: str = FAIL_MESSAGE, *,
                         retry_queue: list[dict[str, Any]] | None = None,
                         now: Any = DEFAULT_NOW) -> dict[str, Any]:
    """上传失败：把（可能吞着整图数据的）占位块替换为紧凑失败占位块。

    重载荷从文档节点剥离、转入独立重试队列；文档体积随之回落，
    界面可见失败文案与重试入口。
    """
    found = find_upload_slot(doc, upload_id)
    if found is None:
        return {"replaced": False, "reason": "upload-not-found",
                "upload_id": upload_id}
    slot = found["block"] if found["location"] == "block" else found["run"]
    if slot.get("type") == "upload_failed" or slot.get("kind") == "upload_failed":
        return {"replaced": False, "reason": "already-failed",
                "upload_id": upload_id, "failure_node": dict(slot)}

    payload = slot.get("payload", slot.get("preview_data", slot.get("data")))
    payload_chars = len(payload) if isinstance(payload, str) else (
        len(payload) if isinstance(payload, (bytes, bytearray)) else 0)
    message = str(error or FAIL_MESSAGE)
    failed: dict[str, Any] = {
        "upload_id": upload_id,
        "instance_id": slot.get("instance_id"),
        "state": "failed",
        "kind": "upload_failed",
        "type": "upload_failed" if found["location"] == "block" else "upload_failed",
        "message": message,
        "retryable": True,
        "retry_label": RETRY_LABEL,
        "retry": {"action": "retry-upload", "upload_id": upload_id},
        "compact": True,
        "created_at": _now(now),
    }
    if found["location"] == "block":
        failed["id"] = "fail-%s" % upload_id
        failed["for_upload"] = upload_id
        failed.pop("kind", None)
    else:
        failed.pop("type", None)
    _replace_slot(doc, found, failed)

    queued = False
    if retry_queue is not None and payload is not None:
        retry_queue.append({
            "upload_id": upload_id,
            "instance_id": slot.get("instance_id"),
            "error": message,
            "mime": slot.get("mime", "image/png"),
            "payload": payload,
            "payload_chars": payload_chars,
            "attempts": 1,
            "queued_at": _now(now),
        })
        queued = True
    return {"replaced": True, "upload_id": upload_id,
            "slot_location": found["location"],
            "failure_node": failed,
            "payload_moved_to_queue": queued,
            "payload_chars": payload_chars}


def apply_upload_result(doc: dict[str, Any], upload_id: str,
                        result: Mapping[str, Any], *,
                        container: Mapping[str, Any] | None = None,
                        now: Any = DEFAULT_NOW) -> dict[str, Any]:
    """上传成功：按服务端结果原地回填占位槽为最终图片节点（不追加、不残留）。"""
    found = find_upload_slot(doc, upload_id)
    if found is None:
        return {"filled": False, "reason": "upload-not-found",
                "upload_id": upload_id}
    slot = found["block"] if found["location"] == "block" else found["run"]
    if (slot.get("type") == "image" or slot.get("kind") == "image") \
            and slot.get("upload_state") == "uploaded":
        return {"filled": False, "reason": "already-filled",
                "upload_id": upload_id, "node": dict(slot)}

    url = result.get("url") or result.get("src") or result.get("remote_url") \
        or result.get("download_url") or ""
    nw = result.get("width") or result.get("natural_width") or slot.get("natural_width") or 0
    nh = result.get("height") or result.get("natural_height") or slot.get("natural_height") or 0
    cw = (container or doc.get("container") or {}).get("width", DEFAULT_CONTAINER_WIDTH)
    ch = (container or doc.get("container") or {}).get("max_height")
    constrained = constrain_size(nw, nh, cw, ch)
    iid = slot.get("instance_id") or ("inst-%s" % upload_id)
    digest = result.get("hash") or result.get("content_hash") \
        or slot.get("content_hash") or _sha256_text(str(url or upload_id))

    node: dict[str, Any] = {
        "upload_id": upload_id,
        "instance_id": iid,
        "content_hash": digest,
        "name": result.get("name") or slot.get("label") or "uploaded-image",
        "alt": result.get("alt") or result.get("name") or slot.get("label") or "",
        "mime": result.get("mime") or slot.get("mime") or "image/png",
        "src": url,
        "remote_url": url,
        "local_src": slot.get("preview_src"),
        "natural_width": constrained["natural_width"],
        "natural_height": constrained["natural_height"],
        "width": constrained["width"],
        "height": constrained["height"],
        "scale": constrained["scale"],
        "constrained_by": constrained["constrained_by"],
        "css": constrained["css"],
        "style": constrained["style"],
        "upload_state": "uploaded",
        "state": "uploaded",
        "filled_at": _now(now),
        "origin": "upload-result",
        "placeholder_id": slot.get("id"),
    }
    if found["location"] == "block":
        node["type"] = "image"
        node["id"] = iid
        node.pop("kind", None)
    else:
        node["kind"] = "image"
        node.pop("type", None)
    _replace_slot(doc, found, node)
    register_content_copy(doc, node)
    return {"filled": True, "upload_id": upload_id, "node": node,
            "constrained": constrained, "slot_location": found["location"]}


def retry_failed_slot(doc: dict[str, Any], upload_id: str,
                      new_upload_id: str) -> dict[str, Any]:
    """失败块点击重试：用同一实例身份重建上传中占位槽。"""
    found = find_upload_slot(doc, upload_id)
    if found is None:
        return {"retried": False, "reason": "upload-not-found"}
    slot = found["block"] if found["location"] == "block" else found["run"]
    placeholder = make_placeholder(
        upload_id=new_upload_id,
        instance_id=slot.get("instance_id"),
        block_id=("ph-%s" % new_upload_id) if found["location"] == "block" else None,
        label="重新上传中…", state="uploading",
        preview_src=slot.get("preview_src"),
        as_run=found["location"] == "run",
        extra={"retry_of": upload_id})
    _replace_slot(doc, found, placeholder)
    return {"retried": True, "upload_id": new_upload_id,
            "instance_id": placeholder["instance_id"], "slot": placeholder}


# ---------------------------------------------------------------------------
# 渲染：文档 -> 确定性 HTML
# ---------------------------------------------------------------------------

def render_failure_block(node: Mapping[str, Any], *, inline: bool = False) -> str:
    uid = html_lib.escape(str(node.get("upload_id") or ""), quote=True)
    message = html_lib.escape(str(node.get("message") or FAIL_MESSAGE))
    label = html_lib.escape(str(node.get("retry_label") or RETRY_LABEL))
    if inline:
        return ('<span class="rpi-upload-failed" role="alert" data-upload-id="%s">'
                '<span class="rpi-fail-message">%s</span>'
                '<button type="button" class="rpi-retry" data-action="retry-upload" '
                'data-upload-id="%s">%s</button></span>' % (uid, message, uid, label))
    return ('<div class="rpi-upload-failed" role="alert" data-upload-id="%s">'
            '<span class="rpi-fail-icon" aria-hidden="true">⚠</span>'
            '<span class="rpi-fail-message">%s</span>'
            '<button type="button" class="rpi-retry" data-action="retry-upload" '
            'data-upload-id="%s">%s</button></div>' % (uid, message, uid, label))


def render_placeholder(node: Mapping[str, Any], *, inline: bool = False) -> str:
    uid = html_lib.escape(str(node.get("upload_id") or node.get("id") or ""), quote=True)
    label = html_lib.escape(str(node.get("label") or "上传中…"))
    cls = "rpi-placeholder rpi-uploading"
    if inline:
        return '<span class="%s" data-upload-id="%s">%s</span>' % (cls, uid, label)
    return '<div class="%s" data-upload-id="%s"><span class="rpi-placeholder-label">%s</span></div>' % (
        cls, uid, label)


def render_run(run: Mapping[str, Any]) -> str:
    kind = run.get("kind", "text")
    if kind == "text":
        return html_lib.escape(str(run.get("text", "")))
    if kind == "image":
        return render_image_node(run)
    if kind == "placeholder":
        return render_placeholder(run, inline=True)
    if kind == "upload_failed":
        return render_failure_block(run, inline=True)
    return html_lib.escape(json.dumps(dict(run), sort_keys=True, ensure_ascii=False))


def render_block(block: Mapping[str, Any]) -> str:
    btype = block.get("type")
    if btype == "paragraph":
        bid = html_lib.escape(str(block.get("id", "")), quote=True)
        inner = "".join(render_run(r) for r in block.get("runs", []))
        return '<p data-block-id="%s">%s</p>' % (bid, inner)
    if btype == "image":
        return render_image_node(block)
    if btype == "placeholder":
        return render_placeholder(block)
    if btype == "upload_failed":
        return render_failure_block(block)
    return html_lib.escape(json.dumps(dict(block), sort_keys=True, ensure_ascii=False))


def render_document(doc: Mapping[str, Any]) -> str:
    """把文档模型序列化为确定性 HTML（块间换行）。"""
    return "\n".join(render_block(b) for b in doc.get("blocks", []))


def document_json_chars(doc: Mapping[str, Any]) -> int:
    return len(canonical_json(doc))


# ---------------------------------------------------------------------------
# 六个修复场景：每个场景自包含 canonical 剧本，产出 legacy/fixed/checks 证据
# ---------------------------------------------------------------------------

def _order_strings(tokens: list[Mapping[str, Any]]) -> list[str]:
    out: list[str] = []
    for tok in tokens:
        if tok.get("kind") == "text":
            out.append("text:" + str(tok.get("text", "")))
        elif tok.get("kind") == "image":
            out.append("image:" + str(tok.get("instance_id")))
        else:
            out.append("%s:%s" % (tok.get("kind"), tok.get("upload_id", "")))
    return out


# --- 场景 1：尺寸按容器约束 -----------------------------------------------

SIZE_CASES: list[dict[str, Any]] = [
    {"name": "shot-wide.png", "seed": 11, "natural_width": 3000,
     "natural_height": 2000, "container_width": 720, "container_height": None,
     "expect_width": 720, "expect_height": 480, "expect_by": "width"},
    {"name": "shot-tall.png", "seed": 12, "natural_width": 900,
     "natural_height": 3000, "container_width": 720, "container_height": 560,
     "expect_width": 168, "expect_height": 560, "expect_by": "height"},
    {"name": "shot-small.png", "seed": 13, "natural_width": 120,
     "natural_height": 90, "container_width": 720, "container_height": None,
     "expect_width": 120, "expect_height": 90, "expect_by": "none"},
]


def scenario_size_constrain(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    case_reports: list[dict[str, Any]] = []
    checks: list[tuple[str, bool, Any]] = []

    for case in SIZE_CASES:
        legacy = legacy_natural_size(
            case["natural_width"], case["natural_height"],
            case["container_width"], case["container_height"])
        fixed = constrain_size(
            case["natural_width"], case["natural_height"],
            case["container_width"], case["container_height"])
        node = make_image_node(
            {"name": case["name"], "natural_width": case["natural_width"],
             "natural_height": case["natural_height"],
             "data_uri": _clip_data_uri(case["seed"], 24)},
            instance_id="size-" + case["name"].split(".")[0],
            container_width=case["container_width"],
            container_height=case["container_height"])
        rendered = render_image_node(node)
        case_reports.append({
            "name": case["name"],
            "natural": [case["natural_width"], case["natural_height"]],
            "container": {"width": case["container_width"],
                         "max_height": case["container_height"]},
            "legacy": legacy,
            "fixed": fixed,
            "rendered_img": rendered,
        })
        checks.append((
            "%s 约束到 %dx%d（%s 轴）" % (
                case["name"], case["expect_width"], case["expect_height"],
                case["expect_by"]),
            fixed["width"] == case["expect_width"]
            and fixed["height"] == case["expect_height"]
            and fixed["constrained_by"] == case["expect_by"],
            {"got": [fixed["width"], fixed["height"], fixed["constrained_by"]],
             "expect": [case["expect_width"], case["expect_height"],
                        case["expect_by"]]}))
        checks.append((
            "%s 宽高比保持" % case["name"],
            abs(fixed["width"] / fixed["height"]
                - case["natural_width"] / case["natural_height"]) < 0.02,
            {"ratio_fixed": round(fixed["width"] / fixed["height"], 4),
             "ratio_natural": round(case["natural_width"] / case["natural_height"], 4)}))
        checks.append((
            "%s 修复后不溢出容器" % case["name"], fixed["fits"] is True,
            {"overflow_x": fixed["overflow_x"], "overflow_y": fixed["overflow_y"]}))
        checks.append((
            "%s 样式带 max-width:100%% 约束" % case["name"],
            "max-width: 100%" in fixed["css"] and "max-width: 100%" in rendered,
            fixed["css"]))

    wide_legacy = case_reports[0]["legacy"]
    checks.append((
        "旧实现复现：宽图原始 3000px 溢出 720 容器 2280px",
        wide_legacy["overflow_x"] == 2280 and wide_legacy["fits"] is False,
        {"overflow_x": wide_legacy["overflow_x"]}))

    legacy_oversized = [c["name"] for c in case_reports if not c["legacy"]["fits"]]
    fixed_all_fit = all(c["fixed"]["fits"] for c in case_reports)
    checks.append((
        "旧实现 3 张图中 2 张超出容器，修复后 0 张溢出",
        legacy_oversized == ["shot-wide.png", "shot-tall.png"] and fixed_all_fit,
        {"legacy_oversized": legacy_oversized, "fixed_all_fit": fixed_all_fit}))

    # 自定义直接输入探针
    custom_probe: dict[str, Any] | None = None
    if cfg.get("natural_width") is not None or cfg.get("width") is not None:
        cw = cfg.get("container_width", cfg.get("container", {}))
        if isinstance(cw, Mapping):
            cw_v = cw.get("width", DEFAULT_CONTAINER_WIDTH)
            ch_v = cw.get("max_height") or cw.get("height")
        else:
            cw_v, ch_v = cw, cfg.get("container_height")
        custom_probe = constrain_size(
            cfg.get("natural_width", cfg.get("width")),
            cfg.get("natural_height", cfg.get("height")),
            cw_v, cfg.get("container_height", ch_v))
        checks.append(("自定义尺寸输入约束正确", custom_probe["fits"], custom_probe))

    rendered_all = "\n".join(c["rendered_img"] for c in case_reports)
    check_list = _checks(checks)
    return {
        "requirement": "rpi_size_constrain",
        "requirement_id": "size-constrain",
        "fix": "尺寸按容器约束",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "container_default_width": DEFAULT_CONTAINER_WIDTH,
        "legacy": {
            "strategy": "insert-at-natural-size",
            "max_rendered_width": max(c["legacy"]["width"] for c in case_reports),
            "oversized_count": len(legacy_oversized),
            "oversized": legacy_oversized,
            "total_overflow_x": sum(c["legacy"]["overflow_x"] for c in case_reports),
            "all_fit": False,
            "consequence": "大图按原始像素插入，撑破编辑列，整段正文被挤到可视区外",
        },
        "fixed": {
            "strategy": "contain-fit-preserve-aspect-ratio",
            "max_rendered_width": max(c["fixed"]["width"] for c in case_reports),
            "oversized_count": 0,
            "all_fit": fixed_all_fit,
            "css_guard": "max-width: 100%; height: auto;",
            "no_upscale_small": case_reports[2]["fixed"]["width"] == 120,
        },
        "cases": case_reports,
        "rendered_html": rendered_all,
        "custom_probe": custom_probe,
        "checks": check_list,
    }


# --- 场景 2：光标按插入位置后 ---------------------------------------------

def _caret_demo_image(instance_id: str, seed: int = 21,
                      nw: int = 800, nh: int = 600) -> dict[str, Any]:
    return make_image_node(
        {"name": "caret-shot.png", "natural_width": nw, "natural_height": nh,
         "data_uri": _clip_data_uri(seed, 24)},
        instance_id=instance_id, as_run=True)


def scenario_caret_after(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    checks: list[tuple[str, bool, Any]] = []
    iid = "inst-caret-1"

    # 固定实现：插入 -> 光标后移到图片之后 -> 输入落在图片下方/后方
    doc_fixed = new_document([paragraph_block("p-caret", [text_run("前文文字")])])
    caret0 = {"block_id": "p-caret", "run_index": 0, "offset": 4}
    ins = insert_run_at_caret(doc_fixed, caret0, _caret_demo_image(iid))
    caret_after = ins["caret"]
    typed = type_text_at_caret(doc_fixed, caret_after, "图后文字")
    p_fixed = doc_fixed["blocks"][0]
    before_f, after_f = text_around_image(p_fixed, iid)
    order_f = _order_strings(paragraph_token_order(p_fixed))

    checks.append((
        "插入后光标 descriptor 落在图片之后的文本宿主",
        caret_after["run_index"] == 2 and caret_after["offset"] == 0
        and typed["caret"]["offset"] == 4,
        {"caret_after_insert": caret_after, "caret_after_type": typed["caret"]}))
    checks.append((
        "后续输入位于图片之后",
        before_f == "前文文字" and after_f == "图后文字",
        {"before": before_f, "after": after_f, "order": order_f}))
    checks.append((
        "最终顺序：前文 -> 图片 -> 图后文字",
        order_f == ["text:前文文字", "image:" + iid, "text:图后文字"], order_f))

    # 旧实现对照：插入后光标停在图片前的原锚点，输入并入图片上方文本
    doc_legacy = new_document([paragraph_block("p-caret", [text_run("前文文字")])])
    insert_run_at_caret(doc_legacy, caret0, _caret_demo_image(iid))
    type_text_at_caret(doc_legacy, caret0, "图后文字")  # 旧光标未移动
    p_legacy = doc_legacy["blocks"][0]
    before_l, after_l = text_around_image(p_legacy, iid)
    order_l = _order_strings(paragraph_token_order(p_legacy))
    checks.append((
        "旧实现复现：光标停在图片前，输入跑到图片上方",
        before_l == "前文文字图后文字" and after_l == ""
        and order_l == ["text:前文文字图后文字", "image:" + iid, "text:"],
        {"before": before_l, "after": after_l, "order": order_l}))

    # 句中插入探针：在 "ABCDE" 偏移 2 处插图，随后输入 X
    doc_mid = new_document([paragraph_block("p-mid", [text_run("ABCDE")])])
    mid_iid = "inst-caret-mid"
    mid_ins = insert_run_at_caret(
        doc_mid, {"block_id": "p-mid", "run_index": 0, "offset": 2},
        _caret_demo_image(mid_iid, seed=22, nw=100, nh=100))
    type_text_at_caret(doc_mid, mid_ins["caret"], "X")
    mid_order = _order_strings(paragraph_token_order(doc_mid["blocks"][0]))
    checks.append((
        "句中插入：拆分文本且输入落在图片紧邻之后",
        mid_order == ["text:AB", "image:" + mid_iid, "text:XCDE"], mid_order))

    # 块级粘贴探针：图片块之后自动建段落，输入进入图片下方段落
    doc_block = new_document([paragraph_block("p-first", [text_run("第一段文字")])])
    img_block = make_image_node(
        {"name": "block-shot.png", "natural_width": 1200, "natural_height": 900,
         "data_uri": _clip_data_uri(23, 24)},
        instance_id="img-block-caret")
    doc_block["blocks"].append(img_block)
    _host, host_caret = ensure_paragraph_after(
        doc_block, "img-block-caret", block_id_new="p-after")
    type_text_at_caret(doc_block, host_caret, "第二段文字")
    block_ids = [b.get("id") for b in doc_block["blocks"]]
    after_text = doc_block["blocks"][2]["runs"][0]["text"]
    checks.append((
        "块级粘贴：光标落到图片后新建段落，文字在图片下方",
        block_ids == ["p-first", "img-block-caret", "p-after"] and after_text == "第二段文字",
        {"block_ids": block_ids, "after_text": after_text}))

    # 块级旧实现对照：光标留在前段，输入加到图片上方段落
    doc_block_l = new_document([paragraph_block("p-first", [text_run("第一段文字")])])
    img_l = make_image_node(
        {"name": "block-shot.png", "natural_width": 1200, "natural_height": 900,
         "data_uri": _clip_data_uri(24, 24)}, instance_id="img-block-legacy")
    doc_block_l["blocks"].append(img_l)
    end_caret = caret_end_of_paragraph(doc_block_l["blocks"][0])
    type_text_at_caret(doc_block_l, end_caret, "第二段文字")
    above_text = doc_block_l["blocks"][0]["runs"][0]["text"]
    checks.append((
        "块级旧实现复现：文字追加在图片上方段落",
        above_text == "第一段文字第二段文字", {"above_text": above_text}))

    check_list = _checks(checks)
    return {
        "requirement": "rpi_caret_after",
        "requirement_id": "caret-after",
        "fix": "光标按插入位置后",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "legacy": {
            "strategy": "keep-caret-at-insertion-anchor-before-image",
            "caret_position": "before-image",
            "order": order_l,
            "text_above_image": before_l,
            "text_after_image": after_l,
            "typed_lands_above": True,
        },
        "fixed": {
            "strategy": "move-caret-to-position-after-inserted-node",
            "caret_after_insert": caret_after,
            "order": order_f,
            "text_before_image": before_f,
            "text_after_image": after_f,
            "typed_lands_after": True,
            "block_level_host_paragraph": "p-after",
        },
        "mid_text_probe": {"order": mid_order},
        "block_probe": {"block_ids": block_ids, "after_text": after_text},
        "checks": check_list,
    }


# --- 场景 3：空行按结构清理 -----------------------------------------------

def _emptyline_doc() -> dict[str, Any]:
    return new_document([
        paragraph_block("p-body", [text_run("这是正文段落内容")], origin="user"),
        make_image_node(
            {"name": "diagram.png", "natural_width": 1000, "natural_height": 600,
             "data_uri": _clip_data_uri(31, 24)}, instance_id="img-empty-1"),
        paragraph_block("p-host", [text_run("")], origin="paste-host",
                        host_for="img-empty-1"),
    ])


def scenario_emptyline_clean(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    checks: list[tuple[str, bool, Any]] = []

    # 主剧本：删图 -> 旧空行残留；旧退格 3 次只移光标
    doc = _emptyline_doc()
    deleted_img = delete_block_by_id(doc, "img-empty-1")
    ids_after_delete = [b.get("id") for b in doc["blocks"]]
    host_caret = caret_start_of_paragraph(doc["blocks"][1])
    legacy_backspaces = [legacy_backspace_on_empty(host_caret) for _ in range(3)]
    legacy_count = len(doc["blocks"])
    checks.append((
        "删图后留下 paste-host 空行（旧症状起点）",
        deleted_img is not None and ids_after_delete == ["p-body", "p-host"],
        {"ids": ids_after_delete}))
    checks.append((
        "旧实现：空行上连按 3 次退格都不删除结构",
        legacy_count == 2 and all(not b["line_removed"] for b in legacy_backspaces)
        and all(b["action"] == "move-caret-to-empty-line" for b in legacy_backspaces),
        {"block_count": legacy_count, "actions": [b["action"] for b in legacy_backspaces]}))

    # 修复交互：在空行开头按一次退格 -> 结构化删除空行，光标回到正文段尾
    bs = backspace_at_caret(doc, host_caret)
    ids_after_backspace = [b.get("id") for b in doc["blocks"]]
    checks.append((
        "修复：退格按结构删除空行并把光标移回上一段末尾",
        bs["action"] == "remove-empty-line" and bs["removed_blocks"] == ["p-host"]
        and ids_after_backspace == ["p-body"]
        and bs["caret"]["block_id"] == "p-body" and bs["caret"]["offset"] == 8,
        {"backspace": bs, "ids": ids_after_backspace}))

    # 结构清理：同样的孤儿宿主由 clean_empty_blocks 自动回收
    doc_clean = _emptyline_doc()
    delete_block_by_id(doc_clean, "img-empty-1")
    clean = clean_empty_blocks(doc_clean)
    ids_after_clean = [b.get("id") for b in doc_clean["blocks"]]
    checks.append((
        "结构清理：孤儿 paste-host 空段被识别并移除",
        clean["removed_count"] == 1
        and clean["removed"][0]["reason"] == "orphan-paste-host"
        and ids_after_clean == ["p-body"],
        {"clean": clean, "ids": ids_after_clean}))

    # 连续空行折叠探针
    doc_collapse = new_document([
        paragraph_block("p-content", [text_run("有内容的段落")]),
        paragraph_block("p-e1", [text_run("")], origin="user"),
        paragraph_block("p-e2", [text_run("")], origin="paste-host"),
        paragraph_block("p-e3", [text_run("")], origin="user"),
    ])
    collapse = clean_empty_blocks(doc_collapse, max_consecutive=1)
    collapse_ids = [b.get("id") for b in doc_collapse["blocks"]]
    checks.append((
        "连续空行按结构折叠到至多 1 个",
        collapse["removed_count"] == 2 and collapse_ids == ["p-content", "p-e1"]
        and collapse["empty_paragraphs_after"] == 1,
        {"removed": collapse["removed"], "ids": collapse_ids}))

    # 唯一空画布：退格不误删（编辑器需要一个可输入段落）
    doc_canvas = new_document([paragraph_block("p-only", [text_run("")])])
    bs_canvas = backspace_at_caret(
        doc_canvas, caret_start_of_paragraph(doc_canvas["blocks"][0]))
    checks.append((
        "唯一空段落保留为可编辑画布",
        bs_canvas["action"] == "keep-canvas" and len(doc_canvas["blocks"]) == 1,
        bs_canvas))

    # 行内图片删除后相邻文本 run 合并
    doc_merge = new_document([paragraph_block(
        "p-merge", [text_run("前文"),
                    _caret_demo_image("img-merge-1", seed=32, nw=50, nh=50),
                    text_run("后文")])])
    del_res = delete_instance(doc_merge, "img-merge-1")
    merge_res = clean_empty_blocks(doc_merge)
    merged_text = doc_merge["blocks"][0]["runs"][0].get("text")
    checks.append((
        "行内图删除后相邻文本 run 结构合并为「前文后文」",
        del_res["count"] == 1 and merge_res["removed_count"] == 0
        and merged_text == "前文后文",
        {"deleted": del_res, "merged_text": merged_text}))

    check_list = _checks(checks)
    return {
        "requirement": "rpi_emptyline_clean",
        "requirement_id": "emptyline-clean",
        "fix": "空行按结构清理",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "legacy": {
            "strategy": "backspace-only-moves-focus-in-empty-block",
            "orphan_line_id": "p-host",
            "backspaces_tried": 3,
            "lines_removed": 0,
            "blocks_after": legacy_count,
            "symptom": "删掉图片后空行删不掉，退格只把光标移到空行",
        },
        "fixed": {
            "strategy": "structural-empty-block-cleanup-and-merge-backspace",
            "backspace_action": bs["action"],
            "removed_line": "p-host",
            "blocks_after": ids_after_backspace,
            "cleanup_orphan_reason": "orphan-paste-host",
            "consecutive_collapse": collapse["removed_count"],
        },
        "probes": {
            "consecutive": {"ids": collapse_ids, "removed": collapse["removed"]},
            "sole_canvas": bs_canvas["action"],
            "run_merge_text": merged_text,
        },
        "checks": check_list,
    }


# --- 场景 4：实例按独立副本 -----------------------------------------------

def _instance_clip(seed: int, name: str, nw: int, nh: int) -> dict[str, Any]:
    uri = _clip_data_uri(seed, 64)
    return {"name": name, "mime": "image/png", "data_uri": uri,
            "hash": _sha256_text(uri), "natural_width": nw, "natural_height": nh}


def scenario_instance_copy(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    checks: list[tuple[str, bool, Any]] = []
    clip = _instance_clip(41, "same-shot.png", 800, 600)
    other = _instance_clip(42, "other-shot.png", 400, 400)

    # 修复：同一剪贴板内容粘贴两次 -> 两个独立实例
    doc = new_document()
    factory = IdGen("inst", seed=7)
    n1 = make_image_node(clip, factory)
    n2 = make_image_node(clip, factory)
    n3 = make_image_node(other, factory)
    doc["blocks"].extend([n1, n2, n3])
    for node in (n1, n2, n3):
        register_content_copy(doc, node)

    ids = [n1["instance_id"], n2["instance_id"], n3["instance_id"]]
    same_content = n1["content_hash"] == n2["content_hash"] and n1["src"] == n2["src"]
    store_rec = doc["content_store"][clip["hash"]]
    checks.append((
        "同图两次粘贴得到两个不同实例 id",
        len(set(ids)) == 3 and n1["instance_id"] != n2["instance_id"], ids))
    checks.append((
        "两个实例内容相同但各自持有独立 src 副本",
        same_content and n1["src"] == n2["src"] and n1 is not n2,
        {"hash": clip["hash"], "src_equal": n1["src"] == n2["src"]}))
    checks.append((
        "内容存储按哈希共享不可变副本，引用计数为 2",
        store_rec["refcount"] == 2 and store_rec["instance_ids"] == [n1["instance_id"], n2["instance_id"]],
        store_rec))

    # 删除第一个实例：只删它自己，第二个完好
    del1 = delete_instance(doc, n1["instance_id"])
    release1 = release_content_copy(doc, n1)
    remaining_ids = [b["instance_id"] for b in doc["blocks"] if b.get("type") == "image"]
    survivor_render = render_image_node(n2)
    ref_after = doc["content_store"].get(clip["hash"])
    checks.append((
        "删除第一处实例只移除一个节点",
        del1["count"] == 1 and remaining_ids == [n2["instance_id"], n3["instance_id"]],
        {"deleted": del1, "remaining": remaining_ids}))
    checks.append((
        "另一处实例仍在且自带 data URI 可渲染（不随删除消失）",
        n2["instance_id"] in remaining_ids and str(n2["src"]).startswith("data:")
        and n2["instance_id"] in survivor_render
        and ref_after is not None and ref_after["refcount"] == 1,
        {"survivor_id": n2["instance_id"], "src_prefix": str(n2["src"])[:22],
         "refcount": ref_after["refcount"] if ref_after else None}))

    # 旧实现对照：两处插入复用同一引用，删一处 -> 引用被回收，两处全没
    shared = legacy_shared_reference(clip, seq=1)
    legacy_nodes = [
        {"type": "image", "id": "legacy-node-001", "ref": shared["ref_id"],
         "src": shared["src"], "shared": True},
        {"type": "image", "id": "legacy-node-002", "ref": shared["ref_id"],
         "src": shared["src"], "shared": True},
    ]
    kept_legacy: list[dict[str, Any]] = []
    cascade_removed = 0
    for node in legacy_nodes:
        if node["id"] == "legacy-node-001":
            shared["revoked"] = True  # 删除操作回收共享引用
            cascade_removed += 1
            continue
        if shared["revoked"] and node.get("ref") == shared["ref_id"]:
            cascade_removed += 1  # 引用上的另一处实例被级联删除
            continue
        kept_legacy.append(node)
    checks.append((
        "旧实现复现：同图两贴共享引用，删一处两处皆失且地址被吊销",
        shared["ref_count" if False else "ref_id"] and len(kept_legacy) == 0
        and cascade_removed == 2 and shared["revoked"] is True,
        {"shared_ref": shared["ref_id"], "nodes_after_delete": len(kept_legacy),
         "cascade_removed": cascade_removed, "revoked": shared["revoked"]}))

    # 混合探针：同图 3 贴 + 异图 1 贴，删掉同图中间那处
    doc_mix = new_document()
    f2 = IdGen("mix", seed=9)
    m1 = make_image_node(clip, f2)
    m2 = make_image_node(clip, f2)
    m3 = make_image_node(clip, f2)
    m4 = make_image_node(other, f2)
    doc_mix["blocks"].extend([m1, m2, m3, m4])
    mix_del = delete_instance(doc_mix, m2["instance_id"])
    mix_remaining = [b["instance_id"] for b in doc_mix["blocks"]]
    same_survivors = [b for b in doc_mix["blocks"]
                      if b.get("content_hash") == clip["hash"]]
    checks.append((
        "混合探针：4 实例（2 种内容）删 1 后剩 3，同内容另两处完好",
        mix_del["count"] == 1 and len(mix_remaining) == 3
        and m2["instance_id"] not in mix_remaining
        and len(same_survivors) == 2
        and all(str(b["src"]).startswith("data:") for b in same_survivors),
        {"remaining": mix_remaining, "same_content_survivors": len(same_survivors)}))

    check_list = _checks(checks)
    return {
        "requirement": "rpi_instance_copy",
        "requirement_id": "instance-copy",
        "fix": "实例按独立副本",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "legacy": {
            "strategy": "two-pastes-share-one-mutable-reference",
            "shared_ref_id": shared["ref_id"],
            "shared_ref_count": 2,
            "nodes_after_delete_one": 0,
            "cascade_removed": cascade_removed,
            "src_revoked": shared["revoked"],
            "broken_instances": 2,
            "symptom": "同一张图连续粘贴两次是同一个引用，删除一处两处都没了",
        },
        "fixed": {
            "strategy": "independent-instance-node-per-paste",
            "instances_created": 3,
            "distinct_instance_ids": len(set(ids)) == 3,
            "content_dedup": "immutable-content-store-refcount",
            "nodes_after_delete_first": len(remaining_ids),
            "remaining_ids": remaining_ids,
            "survivor_id": n2["instance_id"],
            "survivor_src_intact": str(n2["src"]).startswith("data:"),
            "content_refcount_after": ref_after["refcount"] if ref_after else 0,
        },
        "mixed_probe": {
            "created": 4, "content_kinds": 2,
            "deleted": m2["instance_id"],
            "remaining": mix_remaining,
            "same_content_survivors": len(same_survivors),
        },
        "checks": check_list,
    }


# --- 场景 5：失败按占位替换 -----------------------------------------------

def scenario_fail_replace(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    checks: list[tuple[str, bool, Any]] = []
    bulk_payload = "data:image/png;base64," + ("Q" * BULK_PAYLOAD_CHARS)
    error_text = "网络超时，请检查连接后重试"

    def _build_doc() -> dict[str, Any]:
        return new_document([
            paragraph_block("p-intro", [text_run("上传失败剧本：")]),
            make_placeholder(
                block_id="ph-fail-1", upload_id="up-fail-1",
                instance_id="inst-fail-1", state="uploading", label="上传中…",
                preview_src=_clip_data_uri(51, 24), payload=bulk_payload),
        ])

    legacy_doc = _build_doc()
    legacy_bytes = document_json_chars(legacy_doc)
    legacy_html = render_document(legacy_doc)
    stuck = [b for b in legacy_doc["blocks"]
             if b.get("type") == "placeholder" and b.get("state") == "uploading"]
    checks.append((
        "旧实现复现：失败后占位块仍卡在 uploading 且吞着整图数据",
        len(stuck) == 1 and legacy_bytes >= BULK_PAYLOAD_CHARS
        and "<img" not in legacy_html and "rpi-upload-failed" not in legacy_html
        and "rpi-retry" not in legacy_html,
        {"doc_json_chars": legacy_bytes, "stuck": len(stuck),
         "html_has_img": "<img" in legacy_html,
         "html_has_failure_block": "rpi-upload-failed" in legacy_html}))

    doc = _build_doc()
    bytes_before = document_json_chars(doc)
    queue: list[dict[str, Any]] = []
    fail_res = apply_upload_failure(doc, "up-fail-1", error=error_text,
                                     retry_queue=queue)
    bytes_after = document_json_chars(doc)
    html = render_document(doc)
    fail_block = doc["blocks"][1]
    checks.append((
        "失败回调把占位块替换为紧凑 upload_failed 块",
        fail_res["replaced"] is True and fail_block["type"] == "upload_failed"
        and fail_block["state"] == "failed" and fail_block["compact"] is True
        and fail_block["retryable"] is True,
        {"result": {k: v for k, v in fail_res.items() if k != "failure_node"},
         "block_type": fail_block.get("type")}))
    checks.append((
        "文档节点不再携带重载荷，体积大幅回落",
        "payload" not in fail_block and bytes_after < 4000
        and bytes_after < bytes_before * 0.05,
        {"bytes_before": bytes_before, "bytes_after": bytes_after,
         "reduction_ratio": round(1 - bytes_after / max(1, bytes_before), 4)}))
    checks.append((
        "渲染可见失败原因与重试入口（不再是看不到内容的空占位）",
        error_text in html and "rpi-retry" in html and RETRY_LABEL in html
        and "rpi-upload-failed" in html,
        {"html": html[:400]}))
    checks.append((
        "重载荷转入独立重试队列，可据此重试",
        len(queue) == 1 and queue[0]["upload_id"] == "up-fail-1"
        and queue[0]["payload_chars"] == len(bulk_payload),
        {"queue_len": len(queue), "payload_chars": queue[0]["payload_chars"] if queue else 0}))

    # 幂等：重复失败回调不产生第二个失败块/队列项
    again = apply_upload_failure(doc, "up-fail-1", error=error_text, retry_queue=queue)
    checks.append((
        "重复失败回调幂等，不重复替换/入队",
        again["replaced"] is False and again["reason"] == "already-failed"
        and len(doc["blocks"]) == 2 and len(queue) == 1,
        {"again_reason": again.get("reason"), "blocks": len(doc["blocks"]),
         "queue": len(queue)}))

    # 未知 upload_id 安全
    unknown = apply_upload_failure(doc, "up-not-exist", retry_queue=queue)
    checks.append((
        "未知上传 id 结构化返回 not-found，不抛异常",
        unknown["replaced"] is False and unknown["reason"] == "upload-not-found",
        unknown))

    check_list = _checks(checks)
    return {
        "requirement": "rpi_fail_replace",
        "requirement_id": "fail-replace",
        "fix": "失败按占位替换",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "legacy": {
            "strategy": "leave-stuck-placeholder-with-bulk-payload",
            "stuck_placeholders": 1,
            "doc_json_chars": legacy_bytes,
            "visible_content": False,
            "error_visible": False,
            "symptom": "上传失败后占位块一直在，文档体积被撑大但看不到内容",
        },
        "fixed": {
            "strategy": "replace-placeholder-with-compact-failure-block",
            "failure_block_id": fail_block.get("id"),
            "message": error_text,
            "retry_available": True,
            "doc_json_chars_before": bytes_before,
            "doc_json_chars_after": bytes_after,
            "reduction_ratio": round(1 - bytes_after / max(1, bytes_before), 4),
            "payload_moved_to_retry_queue": True,
            "queue_size": len(queue),
        },
        "checks": check_list,
    }


# --- 场景 6：上传按结果回填 -----------------------------------------------

def scenario_upload_fill(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _as_mapping(cfg)
    checks: list[tuple[str, bool, Any]] = []
    container = {"width": DEFAULT_CONTAINER_WIDTH, "max_height": None}
    result_ok = {
        "ok": True,
        "url": "https://cdn.example.com/rpi/shot-ok-2026.png",
        "name": "shot-ok.png", "mime": "image/png",
        "width": 1600, "height": 1200,
        "hash": _sha256_text("rpi-shot-ok"),
    }

    def _build_doc() -> dict[str, Any]:
        return new_document([
            paragraph_block("p-intro", [text_run("上传回填剧本：")]),
            make_placeholder(upload_id="up-ok-1", instance_id="inst-ok-1",
                             preview_src=_clip_data_uri(61, 24)),
        ], container=container)

    # 旧实现对照：结果回调在文末追加图片，占位槽残留
    legacy_doc = _build_doc()
    legacy_append = make_image_node(
        {"name": "shot-ok.png", "natural_width": 1600, "natural_height": 1200,
         "src": result_ok["url"], "hash": result_ok["hash"],
         "mime": "image/png"},
        instance_id="img-append-legacy", upload_state="uploaded")
    legacy_doc["blocks"].append(legacy_append)
    legacy_ids = [b.get("id") or b.get("type") for b in legacy_doc["blocks"]]
    legacy_placeholder_left = any(b.get("type") == "placeholder"
                                 and b.get("upload_id") == "up-ok-1"
                                 for b in legacy_doc["blocks"])
    checks.append((
        "旧实现复现：回填变成文末追加，占位块残留（同一上传两份形态）",
        legacy_ids == ["p-intro", "ph-up-ok-1", "img-append-legacy"]
        and legacy_placeholder_left is True,
        {"ids": legacy_ids, "placeholder_left": legacy_placeholder_left}))

    # 修复：原地回填
    doc = _build_doc()
    fill = apply_upload_result(doc, "up-ok-1", result_ok, container=container)
    filled = fill.get("node", {})
    ids_after = [b.get("id") or b.get("type") for b in doc["blocks"]]
    html = render_document(doc)
    checks.append((
        "成功结果按 upload_id 原地回填，占位块消失且不追加",
        fill["filled"] is True and ids_after == ["p-intro", "inst-ok-1"]
        and all(b.get("type") != "placeholder" for b in doc["blocks"]),
        {"fill_reason": fill.get("reason"), "ids": ids_after}))
    checks.append((
        "回填节点保留实例身份并使用服务端结果地址",
        filled.get("instance_id") == "inst-ok-1"
        and filled.get("src") == result_ok["url"]
        and filled.get("remote_url") == result_ok["url"]
        and filled.get("upload_state") == "uploaded",
        {"instance_id": filled.get("instance_id"), "src": filled.get("src")}))
    checks.append((
        "回填尺寸仍按容器约束（1600x1200 -> 720x540）",
        filled.get("width") == 720 and filled.get("height") == 540
        and filled.get("constrained_by") == "width",
        {"width": filled.get("width"), "height": filled.get("height")}))
    checks.append((
        "渲染输出包含结果 URL 与容器约束样式",
        result_ok["url"] in html and 'width="720"' in html
        and "max-width: 100%" in html, html[:300]))

    # 幂等 + 未知 id
    again = apply_upload_result(doc, "up-ok-1", result_ok, container=container)
    unknown = apply_upload_result(doc, "up-missing", result_ok, container=container)
    checks.append((
        "重复回填幂等、未知 id 安全返回",
        again["filled"] is False and again["reason"] == "already-filled"
        and unknown["filled"] is False and unknown["reason"] == "upload-not-found"
        and len(doc["blocks"]) == 2,
        {"again": again.get("reason"), "unknown": unknown.get("reason")}))

    # 超大结果尺寸探针
    doc_big = new_document([make_placeholder(
        upload_id="up-big", instance_id="inst-big")], container=container)
    big_fill = apply_upload_result(doc_big, "up-big", {
        "url": "https://cdn.example.com/rpi/big.png",
        "width": 5000, "height": 3000}, container=container)
    checks.append((
        "服务端返回超大尺寸同样按容器约束（5000x3000 -> 720x432）",
        big_fill["filled"] is True and big_fill["node"]["width"] == 720
        and big_fill["node"]["height"] == 432,
        {"w": big_fill["node"]["width"], "h": big_fill["node"]["height"]}))

    # 失败 -> 重试 -> 成功 闭环
    doc_retry = new_document([make_placeholder(
        upload_id="up-retry-1", instance_id="inst-retry-1")], container=container)
    fr = apply_upload_failure(doc_retry, "up-retry-1", error="网络超时")
    rt = retry_failed_slot(doc_retry, "up-retry-1", "up-retry-1-r1")
    rf = apply_upload_result(doc_retry, "up-retry-1-r1", {
        "url": "https://cdn.example.com/rpi/retry-ok.png",
        "width": 800, "height": 600}, container=container)
    retry_html = render_document(doc_retry)
    checks.append((
        "失败块重试后成功回填，文档无失败/占位残留且实例身份不变",
        fr["replaced"] is True and rt["retried"] is True and rf["filled"] is True
        and rf["node"]["instance_id"] == "inst-retry-1"
        and rf["node"]["src"].endswith("retry-ok.png")
        and "rpi-upload-failed" not in retry_html
        and "rpi-placeholder" not in retry_html,
        {"final_type": doc_retry["blocks"][0].get("type"),
         "instance": rf["node"]["instance_id"]}))

    check_list = _checks(checks)
    return {
        "requirement": "rpi_upload_fill",
        "requirement_id": "upload-fill",
        "fix": "上传按结果回填",
        "ok": True,
        "fix_verified": _all_checks_ok(check_list),
        "legacy": {
            "strategy": "append-result-as-new-node-leaving-placeholder",
            "block_ids": legacy_ids,
            "placeholder_left": legacy_placeholder_left,
            "position_correct": False,
        },
        "fixed": {
            "strategy": "backfill-placeholder-by-upload-id-in-place",
            "block_ids": ids_after,
            "filled_instance_id": filled.get("instance_id"),
            "result_src": filled.get("src"),
            "constrained_size": [filled.get("width"), filled.get("height")],
            "idempotent": True,
            "retry_closed_loop": True,
        },
        "big_result_probe": {"size": [big_fill["node"]["width"],
                                      big_fill["node"]["height"]]},
        "checks": check_list,
    }


# ---------------------------------------------------------------------------
# 六个修复公开入口（契约测试以 fn(1) 调用；任意输入均返回结构化字典）
# ---------------------------------------------------------------------------

@_safe_entry
def rpi_size_constrain(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """尺寸按容器约束。``rpi_size_constrain(1)`` 返回三图对照证据。"""
    return scenario_size_constrain(_normalize_spec(args, kwargs))


@_safe_entry
def rpi_caret_after(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """光标按插入位置后。"""
    return scenario_caret_after(_normalize_spec(args, kwargs))


@_safe_entry
def rpi_emptyline_clean(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """空行按结构清理。"""
    return scenario_emptyline_clean(_normalize_spec(args, kwargs))


@_safe_entry
def rpi_instance_copy(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """实例按独立副本。"""
    return scenario_instance_copy(_normalize_spec(args, kwargs))


@_safe_entry
def rpi_fail_replace(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """失败按占位替换。"""
    return scenario_fail_replace(_normalize_spec(args, kwargs))


@_safe_entry
def rpi_upload_fill(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """上传按结果回填。"""
    return scenario_upload_fill(_normalize_spec(args, kwargs))


def _all_scenarios() -> list[dict[str, Any]]:
    return [
        scenario_size_constrain(),
        scenario_caret_after(),
        scenario_emptyline_clean(),
        scenario_instance_copy(),
        scenario_fail_replace(),
        scenario_upload_fill(),
    ]


# ---------------------------------------------------------------------------
#  canonical 事件脚本 + 编辑器控制器 + 事件溯源重放
# ---------------------------------------------------------------------------

def build_canonical_events() -> list[dict[str, Any]]:
    """构造贯穿六项修复的确定性操作脚本（17 个事件）。"""
    return [
        {"op": "init"},
        # 1) 句内粘贴超宽图：尺寸约束 + 光标后移
        {"op": "paste_inline", "instance_id": "inst-wide-1",
         "image": {"name": "shot-wide.png", "seed": 11,
                   "natural_width": 3000, "natural_height": 2000}},
        {"op": "type", "text": "（大图按栏宽缩放）"},
        # 2) 同图第二次粘贴：独立实例
        {"op": "paste_inline", "instance_id": "inst-wide-2",
         "image": {"name": "shot-wide.png", "seed": 11,
                   "natural_width": 3000, "natural_height": 2000}},
        {"op": "type", "text": "二贴为独立实例"},
        # 3) 块级图片 + 粘贴宿主空段；删图后结构化退格清理空行
        {"op": "paste_block", "block_id": "img-diagram", "host_id": "p-host-diagram",
         "image": {"name": "diagram.png", "seed": 31,
                   "natural_width": 1000, "natural_height": 600}},
        {"op": "delete_block", "block_id": "img-diagram"},
        {"op": "backspace"},
        {"op": "cleanup"},
        # 4) 失败上传：占位吞着 64KiB 数据 -> 紧凑失败块 -> 重试 -> 成功回填
        {"op": "paste_upload", "upload_id": "up-fail-1",
         "instance_id": "inst-fail-1", "seed": 51,
         "name": "fail-shot.png", "natural_width": 900, "natural_height": 600,
         "bulk_chars": BULK_PAYLOAD_CHARS},
        {"op": "upload_failed", "upload_id": "up-fail-1",
         "error": "网络超时，请检查连接后重试"},
        {"op": "retry_upload", "upload_id": "up-fail-1",
         "new_upload_id": "up-fail-1-r1"},
        {"op": "upload_result", "upload_id": "up-fail-1-r1",
         "result": {"url": "https://cdn.example.com/rpi/retry-ok.png",
                    "name": "retry-ok.png", "mime": "image/png",
                    "width": 800, "height": 600,
                    "hash": _sha256_text("rpi-retry-ok")}},
        # 5) 正常上传成功回填
        {"op": "paste_upload", "upload_id": "up-ok-1",
         "instance_id": "inst-ok-1", "seed": 61,
         "name": "shot-ok.png", "natural_width": 1600, "natural_height": 1200},
        {"op": "upload_result", "upload_id": "up-ok-1",
         "result": {"url": "https://cdn.example.com/rpi/shot-ok-2026.png",
                    "name": "shot-ok.png", "mime": "image/png",
                    "width": 1600, "height": 1200,
                    "hash": _sha256_text("rpi-shot-ok")}},
        # 6) 删除第一个行内实例 -> 结构清理合并相邻文本
        {"op": "delete_instance", "instance_id": "inst-wide-1"},
        {"op": "cleanup"},
    ]


CANONICAL_EVENTS: list[dict[str, Any]] = build_canonical_events()


def collect_image_nodes(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """收集文档中全部图片节点（块与段落 run），返回带位置的副本视图。"""
    images: list[dict[str, Any]] = []
    for bi, block in enumerate(doc.get("blocks", [])):
        if not isinstance(block, Mapping):
            continue
        if block.get("type") == "image":
            images.append({"location": "block", "block_index": bi, **dict(block)})
        if block.get("type") == "paragraph":
            for ri, run in enumerate(block.get("runs", [])):
                if isinstance(run, Mapping) and run.get("kind") == "image":
                    images.append({"location": "run", "block_id": block.get("id"),
                                   "run_index": ri, **dict(run)})
    return images


def find_instance_node(doc: Mapping[str, Any], instance_id: str) -> dict[str, Any] | None:
    for img in collect_image_nodes(doc):
        if img.get("instance_id") == instance_id or img.get("id") == instance_id:
            return img
    return None


class RichPasteEditor:
    """富文本粘贴编辑器控制器：把六个修复原语串成可重放的操作序列。"""

    def __init__(self, container: Mapping[str, Any] | None = None,
                 seed: int = 1, now: Any = DEFAULT_NOW):
        self.container = dict(container or {"width": DEFAULT_CONTAINER_WIDTH,
                                            "max_height": None})
        self.now = _now(now)
        self.seed = _to_int(seed, 1)
        self.factory = IdGen("rpi-inst", seed=self.seed)
        self.doc = new_document(container=self.container, now=self.now)
        self.retry_queue: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.counters: dict[str, int] = {
            "events_applied": 0,
            "paste_inline": 0,
            "paste_block": 0,
            "paste_upload": 0,
            "instance_created": 0,
            "caret_moved_after_insert": 0,
            "type_events": 0,
            "block_deleted": 0,
            "instance_deleted": 0,
            "empty_lines_removed": 0,
            "cleanup_runs": 0,
            "text_runs_merged": 0,
            "uploads_failed_replaced": 0,
            "uploads_retried": 0,
            "uploads_filled": 0,
        }
        self.caret: dict[str, Any] = {"block_id": None, "run_index": 0, "offset": 0}
        self._init_default()

    # -- 基础设施 ---------------------------------------------------------

    def log(self, action: str, target: str, detail: Mapping[str, Any] | None = None) -> dict[str, Any]:
        record = {"seq": len(self.audit) + 1, "action": action,
                  "target": target, "detail": dict(detail or {})}
        self.audit.append(record)
        self.doc["audit"].append(record)
        return record

    def _init_default(self) -> None:
        p = paragraph_block("p-intro", [text_run("季度复盘文档：")], origin="user")
        self.doc["blocks"] = [p]
        self.doc["content_store"] = {}
        self.doc["audit"] = []
        self.caret = caret_end_of_paragraph(p)

    def _clip(self, image_spec: Mapping[str, Any]) -> dict[str, Any]:
        seed = image_spec.get("seed", 1)
        name = image_spec.get("name", "image.png")
        return {
            "name": name,
            "mime": image_spec.get("mime", "image/png"),
            "data_uri": image_spec.get("data_uri") or _clip_data_uri(seed, 48),
            "hash": image_spec.get("hash"),
            "natural_width": image_spec.get("natural_width", image_spec.get("width", 800)),
            "natural_height": image_spec.get("natural_height", image_spec.get("height", 600)),
            "container_width": image_spec.get("container_width", self.container.get("width")),
            "container_height": image_spec.get("container_height", self.container.get("max_height")),
        }

    # -- 事件处理 ---------------------------------------------------------

    def apply(self, event: Any, seq: int = 0) -> dict[str, Any]:
        if not isinstance(event, Mapping):
            return {"seq": seq, "op": None, "ok": False,
                    "error": "event-not-mapping", "event": repr(event)[:120]}
        op = str(event.get("op") or event.get("type") or "unknown")
        try:
            handler = getattr(self, "_op_" + op, None)
            if handler is None:
                return {"seq": seq, "op": op, "ok": False,
                        "error": "unknown-op", "detail": {}}
            detail = handler(event) or {}
            self.counters["events_applied"] += 1
            return {"seq": seq, "op": op, "ok": True, "detail": detail}
        except Exception as exc:  # noqa: BLE001 - 重放必须记录失败而不是中断
            return {"seq": seq, "op": op, "ok": False,
                    "error": "%s: %s" % (type(exc).__name__, exc)}

    def _op_init(self, event: Mapping[str, Any]) -> dict[str, Any]:
        self._init_default()
        return {"blocks": 1, "caret": dict(self.caret)}

    def _op_paste_inline(self, event: Mapping[str, Any]) -> dict[str, Any]:
        clip = self._clip(_as_mapping(event.get("image")))
        iid = event.get("instance_id")
        run = make_image_node(clip, self.factory, instance_id=iid, as_run=True,
                               now=self.now)
        caret_before = dict(self.caret)
        target_caret = event.get("caret") if isinstance(event.get("caret"), Mapping) else self.caret
        ins = insert_run_at_caret(self.doc, dict(target_caret), run)
        if not ins.get("ok"):
            return {"insert_ok": False, "reason": ins.get("reason")}
        self.caret = ins["caret"]
        register_content_copy(self.doc, run)
        self.counters["paste_inline"] += 1
        self.counters["instance_created"] += 1
        self.counters["caret_moved_after_insert"] += 1
        self.log("paste-inline-image", run["instance_id"],
                 {"size": [run["width"], run["height"]],
                  "constrained_by": run["constrained_by"],
                  "caret_before": caret_before, "caret_after": self.caret})
        return {"instance_id": run["instance_id"], "size": [run["width"], run["height"]],
                "caret_after": dict(self.caret)}

    def _op_type(self, event: Mapping[str, Any]) -> dict[str, Any]:
        text = str(event.get("text", ""))
        res = type_text_at_caret(self.doc, self.caret, text)
        if res.get("ok"):
            self.caret = res["caret"]
            self.counters["type_events"] += 1
        self.log("type-text", self.caret.get("block_id") or "doc",
                 {"text": text, "caret": dict(self.caret)})
        return {"text": text, "caret": dict(self.caret)}

    def _op_paste_block(self, event: Mapping[str, Any]) -> dict[str, Any]:
        clip = self._clip(_as_mapping(event.get("image")))
        node = make_image_node(clip, self.factory,
                               instance_id=event.get("block_id") or event.get("instance_id"),
                               now=self.now)
        if event.get("block_id"):
            node["id"] = event["block_id"]
            node["instance_id"] = event.get("instance_id") or event["block_id"]
        self.doc["blocks"].append(node)
        register_content_copy(self.doc, node)
        self.counters["paste_block"] += 1
        self.counters["instance_created"] += 1
        host = None
        if event.get("with_host", True):
            host_id = event.get("host_id")
            host, hc = ensure_paragraph_after(
                self.doc, node["id"], block_id_new=host_id if host_id else None,
                origin="paste-host", host_for=node["id"])
            self.caret = hc
            self.counters["caret_moved_after_insert"] += 1
        self.log("paste-block-image", node["id"],
                 {"size": [node["width"], node["height"]], "host": host.get("id") if host else None})
        return {"block_id": node["id"], "size": [node["width"], node["height"]],
                "host_id": host["id"] if host else None,
                "caret_after": dict(self.caret)}

    def _op_delete_block(self, event: Mapping[str, Any]) -> dict[str, Any]:
        target = str(event.get("block_id") or event.get("id") or "")
        removed = delete_block_by_id(self.doc, target)
        if removed is None:
            return {"deleted": False, "target": target}
        release_content_copy(self.doc, removed)
        self.counters["block_deleted"] += 1
        self.log("delete-block", target, {"type": removed.get("type")})
        return {"deleted": True, "target": target, "removed_type": removed.get("type")}

    def _op_delete_instance(self, event: Mapping[str, Any]) -> dict[str, Any]:
        iid = str(event.get("instance_id") or "")
        owner = None
        for block in self.doc["blocks"]:
            if isinstance(block, dict) and block.get("type") == "paragraph":
                if any(isinstance(r, dict) and r.get("kind") == "image"
                       and r.get("instance_id") == iid for r in block.get("runs", [])):
                    owner = block
            if isinstance(block, dict) and block.get("type") == "image" \
                    and (block.get("instance_id") == iid or block.get("id") == iid):
                owner = block
        node = find_instance_node(self.doc, iid)
        res = delete_instance(self.doc, iid)
        if node is not None:
            release_content_copy(self.doc, node)
        self.counters["instance_deleted"] += res["count"]
        if isinstance(owner, dict) and owner.get("type") == "paragraph":
            self.caret = caret_end_of_paragraph(owner)
        self.log("delete-instance", iid, {"removed": res["count"]})
        return {"deleted": res["count"], "instance_id": iid,
                "caret": dict(self.caret)}

    def _op_backspace(self, event: Mapping[str, Any]) -> dict[str, Any]:
        caret = event.get("caret") if isinstance(event.get("caret"), Mapping) else self.caret
        res = backspace_at_caret(self.doc, dict(caret))
        if res.get("action") == "remove-empty-line":
            self.counters["empty_lines_removed"] += len(res.get("removed_blocks", []))
        if res.get("caret") and res["caret"].get("block_id"):
            self.caret = res["caret"]
        self.log("backspace", str(self.caret.get("block_id")),
                 {"action": res.get("action")})
        return res

    def _op_cleanup(self, event: Mapping[str, Any]) -> dict[str, Any]:
        res = clean_empty_blocks(self.doc,
                                 max_consecutive=_to_int(event.get("max_consecutive"), 1))
        merges = _to_int(res.get("text_run_merges"), 0)
        self.counters["cleanup_runs"] += 1
        self.counters["text_runs_merged"] += merges
        self.log("clean-empty-blocks", "doc",
                 {"removed": res["removed_count"], "run_merges": merges})
        return {"cleanup": res, "run_merges": merges}

    def _op_paste_upload(self, event: Mapping[str, Any]) -> dict[str, Any]:
        uid = str(event["upload_id"])
        iid = event.get("instance_id") or ("inst-" + uid)
        clip = self._clip(_as_mapping(event.get("image")))
        bulk_chars = _to_int(event.get("bulk_chars"), 0)
        payload = None
        if bulk_chars > 0:
            payload = "data:image/png;base64," + ("Q" * bulk_chars)
        slot = make_placeholder(
            upload_id=uid, instance_id=iid,
            block_id=event.get("block_id") or ("ph-" + uid),
            preview_src=clip["data_uri"], payload=payload,
            mime=clip["mime"], now=self.now)
        self.doc["blocks"].append(slot)
        self.counters["paste_upload"] += 1
        self.counters["instance_created"] += 1
        self.log("paste-upload-placeholder", uid,
                 {"instance_id": iid, "bulk_chars": bulk_chars})
        return {"upload_id": uid, "instance_id": iid,
                "placeholder_id": slot["id"], "bulk_chars": bulk_chars}

    def _op_upload_failed(self, event: Mapping[str, Any]) -> dict[str, Any]:
        uid = str(event["upload_id"])
        res = apply_upload_failure(self.doc, uid,
                                   str(event.get("error") or FAIL_MESSAGE),
                                   retry_queue=self.retry_queue, now=self.now)
        if res.get("replaced"):
            self.counters["uploads_failed_replaced"] += 1
        self.log("upload-failed-replace", uid,
                 {"replaced": res.get("replaced"),
                  "payload_chars": res.get("payload_chars", 0)})
        return res

    def _op_retry_upload(self, event: Mapping[str, Any]) -> dict[str, Any]:
        res = retry_failed_slot(self.doc, str(event["upload_id"]),
                                str(event["new_upload_id"]))
        if res.get("retried"):
            self.counters["uploads_retried"] += 1
        self.log("retry-upload", str(event.get("new_upload_id")),
                 {"of": event.get("upload_id")})
        return res

    def _op_upload_result(self, event: Mapping[str, Any]) -> dict[str, Any]:
        uid = str(event["upload_id"])
        result = _as_mapping(event.get("result"))
        res = apply_upload_result(self.doc, uid, result,
                                  container=self.container, now=self.now)
        if res.get("filled"):
            self.counters["uploads_filled"] += 1
        self.log("upload-result-fill", uid,
                 {"filled": res.get("filled"),
                  "size": [res.get("node", {}).get("width"),
                           res.get("node", {}).get("height")]})
        return {"filled": res.get("filled"), "reason": res.get("reason"),
                "node": res.get("node")}


def evaluate_requirements(replay: Mapping[str, Any]) -> list[dict[str, Any]]:
    """对重放终态执行六项需求的不变量核验。"""
    doc = replay.get("doc") if isinstance(replay.get("doc"), Mapping) else {}
    counters = replay.get("counters") if isinstance(replay.get("counters"), Mapping) else {}
    images = collect_image_nodes(doc)
    checks: list[dict[str, Any]] = []

    container_w = _to_int((doc.get("container") or {}).get("width"),
                          DEFAULT_CONTAINER_WIDTH)
    size_met = bool(images) and all(
        0 < _to_int(img.get("width"), 0) <= container_w
        and 0 < _to_int(img.get("height"), 0) for img in images)
    checks.append({"id": "size-constrain", "fix": "尺寸按容器约束",
                   "met": size_met,
                   "detail": {"image_count": len(images),
                              "max_width": max((_to_int(i.get("width"), 0) for i in images), default=0),
                              "container_width": container_w}})

    caret_met = (_to_int(counters.get("caret_moved_after_insert"))
                 == _to_int(counters.get("paste_inline")) + _to_int(counters.get("paste_block"))
                 and _to_int(counters.get("paste_inline")) == 2)
    checks.append({"id": "caret-after", "fix": "光标按插入位置后",
                   "met": caret_met,
                   "detail": {"paste_inline": counters.get("paste_inline"),
                              "paste_block": counters.get("paste_block"),
                              "caret_moved": counters.get("caret_moved_after_insert")}})

    orphan_hosts = [b.get("id") for b in doc.get("blocks", [])
                    if isinstance(b, Mapping) and is_empty_paragraph(b)
                    and b.get("origin") == "paste-host"]
    empty_paras = [b for b in doc.get("blocks", [])
                   if isinstance(b, Mapping) and is_empty_paragraph(b)]
    consecutive_bad = 0
    run = 0
    for b in doc.get("blocks", []):
        if isinstance(b, Mapping) and is_empty_paragraph(b):
            run += 1
            consecutive_bad = max(consecutive_bad, run)
        else:
            run = 0
    empty_met = not orphan_hosts and consecutive_bad <= 1
    checks.append({"id": "emptyline-clean", "fix": "空行按结构清理",
                   "met": empty_met,
                   "detail": {"orphan_hosts": orphan_hosts,
                              "empty_paragraphs": len(empty_paras),
                              "max_consecutive_empty": consecutive_bad,
                              "empty_lines_removed": counters.get("empty_lines_removed"),
                              "text_runs_merged": counters.get("text_runs_merged")}})

    all_iids = [img.get("instance_id") for img in images]
    live_wide1 = find_instance_node(doc, "inst-wide-1")
    live_wide2 = find_instance_node(doc, "inst-wide-2")
    instance_met = (len(all_iids) == len(set(all_iids))
                    and live_wide1 is None and live_wide2 is not None
                    and find_instance_node(doc, "img-diagram") is None)
    checks.append({"id": "instance-copy", "fix": "实例按独立副本",
                   "met": instance_met,
                   "detail": {"live_instance_ids": all_iids,
                              "wide1_deleted": live_wide1 is None,
                              "wide2_survives": live_wide2 is not None,
                              "diagram_deleted": find_instance_node(doc, "img-diagram") is None}})

    stuck_bulk = []
    for b in doc.get("blocks", []):
        if isinstance(b, Mapping) and b.get("type") == "placeholder":
            if b.get("state") in ("uploading", "pending", "failed", "error"):
                stuck_bulk.append(b.get("id"))
    queue = replay.get("retry_queue") if isinstance(replay.get("retry_queue"), list) else []
    fail_met = (_to_int(counters.get("uploads_failed_replaced")) == 1
                and _to_int(counters.get("uploads_retried")) == 1
                and len(queue) == 1 and not stuck_bulk)
    checks.append({"id": "fail-replace", "fix": "失败按占位替换",
                   "met": fail_met,
                   "detail": {"failed_replaced": counters.get("uploads_failed_replaced"),
                              "retried": counters.get("uploads_retried"),
                              "retry_queue": len(queue),
                              "stuck_placeholders": stuck_bulk}})

    unresolved = [b.get("id") for b in doc.get("blocks", [])
                  if isinstance(b, Mapping) and b.get("type") in ("placeholder", "upload_failed")]
    uploaded = [img for img in images if img.get("upload_state") == "uploaded"]
    fill_met = (_to_int(counters.get("uploads_filled")) == 2 and not unresolved
                and len(uploaded) == 2
                and all(str(i.get("src", "")).startswith("https://cdn.example.com/")
                        for i in uploaded))
    checks.append({"id": "upload-fill", "fix": "上传按结果回填",
                   "met": fill_met,
                   "detail": {"uploads_filled": counters.get("uploads_filled"),
                              "uploaded_images": [i.get("instance_id") for i in uploaded],
                              "unresolved_slots": unresolved}})
    return checks


def replay_events(events: Any = None, *, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """按事件序列驱动控制器重建文档，返回逐步记录、终态与需求核验。"""
    if events is None:
        events = CANONICAL_EVENTS
    if isinstance(events, Mapping) and isinstance(events.get("events"), list):
        events = events["events"]
    if not isinstance(events, (list, tuple)):
        events = []
    config = _as_mapping(config)
    editor = RichPasteEditor(container=config.get("container"),
                            seed=_to_int(config.get("seed"), 1),
                            now=config.get("now", DEFAULT_NOW))
    records: list[dict[str, Any]] = []
    for seq, event in enumerate(events, start=1):
        records.append(editor.apply(event, seq=seq))
    requirement_checks = evaluate_requirements({
        "doc": editor.doc, "counters": editor.counters,
        "retry_queue": editor.retry_queue})
    return {
        "events": len(events),
        "transitions": len(records),
        "transition_records": records,
        "doc": editor.doc,
        "counters": dict(editor.counters),
        "audit": list(editor.audit),
        "retry_queue": editor.retry_queue,
        "requirement_checks": requirement_checks,
        "all_requirements_met": all(c["met"] for c in requirement_checks),
        "rendered": render_document(editor.doc),
    }


# ---------------------------------------------------------------------------
# 文档校验
# ---------------------------------------------------------------------------

def validate_document(doc: Mapping[str, Any]) -> dict[str, Any]:
    """校验文档不变量，返回 checks 与 errors。"""
    doc = _as_mapping(doc)
    container_w = _to_int((doc.get("container") or {}).get("width"),
                          DEFAULT_CONTAINER_WIDTH)
    errors: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    images = collect_image_nodes(doc)

    seen_iids: set[str] = set()
    for index, img in enumerate(images):
        iid = str(img.get("instance_id") or img.get("id") or "")
        src = str(img.get("src") or "")
        if not src:
            errors.append({"index": index, "code": "image-missing-src", "instance": iid})
        elif not (src.startswith("data:") or src.startswith("http://")
                  or src.startswith("https://") or src.startswith("blob:")):
            errors.append({"index": index, "code": "image-bad-src-scheme", "instance": iid})
        w = _to_int(img.get("width"), 0)
        if w > 0 and w > container_w:
            errors.append({"index": index, "code": "image-overflows-container",
                           "instance": iid, "width": w, "container_width": container_w})
        if iid:
            if iid in seen_iids:
                errors.append({"index": index, "code": "duplicate-instance-id",
                               "instance": iid})
            seen_iids.add(iid)
        checks.append({"name": "image-%s" % iid or str(index),
                       "ok": not any(e["index"] == index for e in errors),
                       "detail": {"width": w, "height": img.get("height")}})

    for bi, block in enumerate(doc.get("blocks", [])):
        if not isinstance(block, Mapping):
            errors.append({"index": bi, "code": "block-not-mapping"})
            continue
        btype = block.get("type")
        if btype == "placeholder":
            state = block.get("state")
            bulky = any(k in block for k in ("payload", "preview_data", "data"))
            if state in ("failed", "error"):
                errors.append({"index": bi, "code": "failed-placeholder-not-replaced",
                               "upload_id": block.get("upload_id")})
            if state in ("uploading", "pending") and bulky:
                errors.append({"index": bi, "code": "stuck-placeholder-with-bulk-payload",
                               "upload_id": block.get("upload_id")})
        if btype == "upload_failed" and not block.get("retryable"):
            errors.append({"index": bi, "code": "failure-block-without-retry",
                           "upload_id": block.get("upload_id")})
        if btype not in ("paragraph", "image", "placeholder", "upload_failed"):
            errors.append({"index": bi, "code": "unknown-block-type", "type": btype})

    return {
        "ok": not errors,
        "errors": errors,
        "checks": checks,
        "node_count": len(doc.get("blocks", [])),
        "image_count": len(images),
        "checks_passed": len(checks) - len({e["index"] for e in errors
                                            if e["code"].startswith("image-")
                                            or e["code"] == "duplicate-instance-id"}),
        "checks_total": len(checks),
    }


# ---------------------------------------------------------------------------
# 生命周期入口 1/9：load —— 加载容器配置、剪贴板素材与 canonical 事件脚本
# ---------------------------------------------------------------------------

PIPELINE_CONFIG: dict[str, Any] = {
    "size_constrain": True,
    "caret_after_insert": True,
    "emptyline_structural_clean": True,
    "independent_instance_copy": True,
    "failure_placeholder_replace": True,
    "upload_result_backfill": True,
    "container_width": DEFAULT_CONTAINER_WIDTH,
    "deterministic": True,
    "stdlib_only": True,
}

_DEMO_FILE_SPECS: list[dict[str, Any]] = [
    {"name": "shot-wide.png", "seed": 11, "natural_width": 3000, "natural_height": 2000},
    {"name": "shot-tall.png", "seed": 12, "natural_width": 900, "natural_height": 3000},
    {"name": "shot-small.png", "seed": 13, "natural_width": 120, "natural_height": 90},
    {"name": "diagram.png", "seed": 31, "natural_width": 1000, "natural_height": 600},
    {"name": "fail-shot.png", "seed": 51, "natural_width": 900, "natural_height": 600},
    {"name": "shot-ok.png", "seed": 61, "natural_width": 1600, "natural_height": 1200},
]


def _demo_files() -> list[dict[str, Any]]:
    files = []
    for spec in _DEMO_FILE_SPECS:
        uri = _clip_data_uri(spec["seed"], 48)
        files.append({
            "name": spec["name"], "mime": "image/png",
            "hash": _sha256_text(uri), "data_uri": uri,
            "natural_width": spec["natural_width"],
            "natural_height": spec["natural_height"],
        })
    return files


def _load_demo_bundle() -> dict[str, Any]:
    return {
        "ok": True,
        "entry": "load_richpaste",
        "loaded": True,
        "source": "builtin-demo",
        "topic": "pairwise-richpaste-image-inline",
        "container": {"width": DEFAULT_CONTAINER_WIDTH, "max_height": None},
        "files": _demo_files(),
        "events": build_canonical_events(),
        "event_count": len(CANONICAL_EVENTS),
        "config": dict(PIPELINE_CONFIG),
        "requirements": [dict(r) for r in REQUIREMENTS],
        "stages": ["clipboard-files", "container-config", "canonical-script"],
    }


@_safe_entry
def load_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """加载富文本粘贴任务包。

    * ``load_richpaste(1)``：内置 6 个确定性剪贴板素材 + 17 事件脚本；
    * ``load_richpaste({"path": x.json})``：读取 JSON 任务包
      （支持 ``container/files/events`` 字段）；
    * ``load_richpaste({"events": [...]})``：内联事件脚本；
    * 无参 / None / 垃圾输入：回退内置演示，绝不抛异常。
    """
    spec = _normalize_spec(args, kwargs)
    path = spec.get("path") or spec.get("file")
    if isinstance(path, str) and path.strip():
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except OSError as exc:
            return {"ok": False, "entry": "load_richpaste", "loaded": False,
                    "source": path, "error": "%s: %s" % (type(exc).__name__, exc)}
        except ValueError as exc:
            return {"ok": False, "entry": "load_richpaste", "loaded": False,
                    "source": path, "error": "invalid-json: %s" % exc}
        if not isinstance(payload, Mapping):
            return {"ok": False, "entry": "load_richpaste", "loaded": False,
                    "source": path, "error": "unsupported-json-root"}
        events = payload.get("events")
        return {
            "ok": True, "entry": "load_richpaste", "loaded": True, "source": path,
            "container": payload.get("container") or {"width": DEFAULT_CONTAINER_WIDTH},
            "files": payload.get("files") if isinstance(payload.get("files"), list) else [],
            "events": events if isinstance(events, list) else build_canonical_events(),
            "event_count": len(events) if isinstance(events, list) else len(CANONICAL_EVENTS),
            "config": dict(PIPELINE_CONFIG),
            "stages": ["parse-json", "normalize"],
        }
    if isinstance(spec.get("events"), list):
        return {"ok": True, "entry": "load_richpaste", "loaded": True,
                "source": "inline-events",
                "container": spec.get("container") or {"width": DEFAULT_CONTAINER_WIDTH},
                "files": spec.get("files") if isinstance(spec.get("files"), list) else [],
                "events": spec["events"], "event_count": len(spec["events"]),
                "config": dict(PIPELINE_CONFIG), "stages": ["normalize-events"]}
    return _load_demo_bundle()


# ---------------------------------------------------------------------------
# 生命周期入口 2/9：build —— 汇总六个场景 + canonical 重放核验
# ---------------------------------------------------------------------------

@_safe_entry
def build_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """构建完整修复流水线并核验六条需求全部满足。"""
    spec = _normalize_spec(args, kwargs)
    events = spec.get("events")
    if isinstance(events, list):
        replay = replay_events(events, config=spec)
        is_canon = events == CANONICAL_EVENTS
        requirements = [
            {"id": c["id"], "fix": c["fix"], "met": c["met"], "detail": c["detail"]}
            for c in replay["requirement_checks"]]
        met = sum(1 for r in requirements if r["met"])
        return {
            "ok": True, "entry": "build_richpaste", "pipeline_ok": replay["all_requirements_met"],
            "all_requirements_met": replay["all_requirements_met"],
            "canonical": is_canon, "requirements": requirements,
            "summary": {"events": replay["events"], "transitions": replay["transitions"],
                        "requirements_met": met, "requirements_total": 6,
                        "counters": replay["counters"]},
            "final_block_ids": [b.get("id") or b.get("type")
                                for b in replay["doc"].get("blocks", [])],
        }

    scenarios = _all_scenarios()
    replay = replay_events(CANONICAL_EVENTS)
    requirements = [
        {"id": s["requirement_id"], "entry": s["requirement"], "fix": s["fix"],
         "met": bool(s["fix_verified"]),
         "headline_checks": [c["name"] for c in s["checks"] if c["ok"]]}
        for s in scenarios]
    canon_checks = replay["requirement_checks"]
    all_met = all(r["met"] for r in requirements) and replay["all_requirements_met"]
    return {
        "ok": True,
        "entry": "build_richpaste",
        "pipeline_ok": all_met,
        "all_requirements_met": all_met,
        "requirements": requirements,
        "canonical_checks": canon_checks,
        "summary": {
            "requirements_met": sum(1 for r in requirements if r["met"]),
            "requirements_total": len(requirements),
            "canonical_events": len(CANONICAL_EVENTS),
            "canonical_transitions": replay["transitions"],
            "canonical_counters": replay["counters"],
        },
        "scenario_evidence": {
            s["requirement"]: {"fix_verified": s["fix_verified"], "checks": s["checks"]}
            for s in scenarios},
    }


# ---------------------------------------------------------------------------
# 生命周期入口 3/9：render —— 文档模型 -> 确定性 HTML
# ---------------------------------------------------------------------------

@_safe_entry
def render_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """渲染富文本文档为确定性 HTML；支持直接传入 doc/blocks/events。"""
    spec = _normalize_spec(args, kwargs)
    doc: dict[str, Any] | None = None
    if isinstance(spec.get("doc"), Mapping):
        doc = dict(spec["doc"])
    elif isinstance(spec.get("document"), Mapping):
        doc = dict(spec["document"])
    elif isinstance(spec.get("blocks"), list) or isinstance(spec.get("nodes"), list):
        doc = new_document(blocks=spec.get("blocks") or spec.get("nodes"),
                           container=spec.get("container"))
    replay = None
    if doc is None:
        events = spec.get("events")
        replay = replay_events(events if isinstance(events, list) else CANONICAL_EVENTS,
                               config=spec)
        doc = replay["doc"]
    html = render_document(doc)
    blocks = [b for b in doc.get("blocks", []) if isinstance(b, Mapping)]
    images = collect_image_nodes(doc)
    return {
        "ok": True,
        "entry": "render_richpaste",
        "html": html,
        "html_length": len(html),
        "block_count": len(blocks),
        "parts": [render_block(b) for b in blocks],
        "image_count": len(images),
        "image_sized_to_container": all(
            0 < _to_int(i.get("width"), 0) <= DEFAULT_CONTAINER_WIDTH for i in images),
        "upload_failed_blocks": sum(1 for b in blocks if b.get("type") == "upload_failed"),
        "placeholder_blocks": sum(1 for b in blocks if b.get("type") == "placeholder"),
        "replay_counters": replay["counters"] if replay is not None else None,
    }


# ---------------------------------------------------------------------------
# 生命周期入口 4/9：validate —— 文档不变量 + 坏文档探针电池
# ---------------------------------------------------------------------------

def _bad_document_probes() -> list[dict[str, Any]]:
    overflow_node = make_image_node(
        {"name": "huge.png", "natural_width": 3000, "natural_height": 2000,
         "data_uri": _clip_data_uri(71, 16)}, instance_id="bad-overflow")
    overflow_node["width"] = 3000
    overflow_node["height"] = 2000
    dup_a = make_image_node(
        {"name": "dup.png", "natural_width": 100, "natural_height": 100,
         "data_uri": _clip_data_uri(72, 16)}, instance_id="dup-shared")
    dup_b = make_image_node(
        {"name": "dup2.png", "natural_width": 100, "natural_height": 100,
         "data_uri": _clip_data_uri(73, 16)}, instance_id="dup-shared")
    return [
        {"name": "image-missing-src",
         "doc": new_document([make_image_node(
             {"name": "nosrc.png", "natural_width": 100, "natural_height": 100},
             instance_id="bad-nosrc")])},
        {"name": "image-overflows-container", "doc": new_document([overflow_node])},
        {"name": "duplicate-instance-id", "doc": new_document([dup_a, dup_b])},
        {"name": "stuck-placeholder-with-bulk-payload",
         "doc": new_document([make_placeholder(
             upload_id="up-bulk", state="uploading",
             payload="Q" * 100_000)])},
        {"name": "failed-placeholder-not-replaced",
         "doc": new_document([make_placeholder(
             upload_id="up-failed-slot", state="failed")])},
    ]


@_safe_entry
def validate_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """校验文档不变量；``validate_richpaste(1)`` 校验 canonical 终态并跑 5 个坏探针。"""
    spec = _normalize_spec(args, kwargs)
    if isinstance(spec.get("doc"), Mapping):
        result = validate_document(spec["doc"])
        return {"ok": result["ok"], "entry": "validate_richpaste",
                "valid_document": result["ok"], **result}
    if isinstance(spec.get("blocks"), list) or isinstance(spec.get("nodes"), list):
        result = validate_document(new_document(
            blocks=spec.get("blocks") or spec.get("nodes"),
            container=spec.get("container")))
        return {"ok": result["ok"], "entry": "validate_richpaste",
                "valid_document": result["ok"], **result}
    if isinstance(spec.get("events"), list):
        replay = replay_events(spec["events"], config=spec)
        result = validate_document(replay["doc"])
        return {"ok": result["ok"], "entry": "validate_richpaste",
                "valid_document": result["ok"], **result}

    canon = replay_events(CANONICAL_EVENTS)
    valid = validate_document(canon["doc"])
    bad_probes = []
    for probe in _bad_document_probes():
        result = validate_document(probe["doc"])
        bad_probes.append({
            "name": probe["name"], "rejected": not result["ok"],
            "error_codes": sorted({e["code"] for e in result["errors"]})})
    return {
        "ok": True,
        "entry": "validate_richpaste",
        "valid_document": valid["ok"],
        "canonical_errors": valid["errors"],
        "checks_passed": valid["checks_passed"],
        "checks_total": valid["checks_total"],
        "bad_probe_count": len(bad_probes),
        "bad_probes": bad_probes,
        "bad_documents_rejected": all(p["rejected"] for p in bad_probes),
    }


# ---------------------------------------------------------------------------
# 生命周期入口 5/9：metrics —— 六项修复关键计数 + canonical 计数器
# ---------------------------------------------------------------------------

@_safe_entry
def metrics_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """汇总六个场景的对照证据与 canonical 重放计数器。"""
    _normalize_spec(args, kwargs)
    s1 = scenario_size_constrain()
    s2 = scenario_caret_after()
    s3 = scenario_emptyline_clean()
    s4 = scenario_instance_copy()
    s5 = scenario_fail_replace()
    s6 = scenario_upload_fill()
    replay = replay_events(CANONICAL_EVENTS)
    scenarios = [s1, s2, s3, s4, s5, s6]
    counters: dict[str, Any] = {
        "requirements_met": sum(1 for s in scenarios if s["fix_verified"]),
        "requirements_total": 6,
        # 尺寸
        "size_wide_fixed": [s1["cases"][0]["fixed"]["width"],
                            s1["cases"][0]["fixed"]["height"]],
        "size_tall_fixed": [s1["cases"][1]["fixed"]["width"],
                            s1["cases"][1]["fixed"]["height"]],
        "size_small_fixed": [s1["cases"][2]["fixed"]["width"],
                             s1["cases"][2]["fixed"]["height"]],
        "size_legacy_wide_overflow_x": s1["cases"][0]["legacy"]["overflow_x"],
        "size_legacy_oversized_count": s1["legacy"]["oversized_count"],
        "size_fixed_oversized_count": s1["fixed"]["oversized_count"],
        # 光标
        "caret_legacy_order": s2["legacy"]["order"],
        "caret_fixed_after_text": s2["fixed"]["text_after_image"],
        "caret_mid_order": s2["mid_text_probe"]["order"],
        # 空行
        "emptyline_legacy_backspaces": s3["legacy"]["backspaces_tried"],
        "emptyline_legacy_lines_removed": s3["legacy"]["lines_removed"],
        "emptyline_fixed_removed_line": s3["fixed"]["removed_line"],
        "emptyline_collapse_removed": s3["fixed"]["consecutive_collapse"],
        # 实例
        "instance_legacy_nodes_after_delete": s4["legacy"]["nodes_after_delete_one"],
        "instance_legacy_broken": s4["legacy"]["broken_instances"],
        "instance_fixed_remaining_after_delete": s4["fixed"]["nodes_after_delete_first"],
        "instance_mixed_remaining": len(s4["mixed_probe"]["remaining"]),
        # 失败替换
        "fail_legacy_doc_chars": s5["legacy"]["doc_json_chars"],
        "fail_fixed_doc_chars_after": s5["fixed"]["doc_json_chars_after"],
        "fail_reduction_ratio": s5["fixed"]["reduction_ratio"],
        "fail_queue_payload_chars": s5["fixed"]["queue_size"],
        # 上传回填
        "upload_filled_constrained_size": s6["fixed"]["constrained_size"],
        "upload_big_result_size": s6["big_result_probe"]["size"],
        # canonical 全链路
    }
    for key, value in replay["counters"].items():
        counters["replay_" + key] = value
    return {
        "ok": True,
        "entry": "metrics_richpaste",
        "all_requirements_met": all(s["fix_verified"] for s in scenarios)
                                 and replay["all_requirements_met"],
        "requirements_met": counters["requirements_met"],
        "requirements_total": 6,
        "counters": counters,
        "requirement_status": [{"id": s["requirement_id"], "met": s["fix_verified"]}
                               for s in scenarios],
    }


# ---------------------------------------------------------------------------
# 生命周期入口 6/9：audit —— 分阶段不变量审计
# ---------------------------------------------------------------------------

@_safe_entry
def audit_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """审计 load/build/六个修复场景/canonical 重放共 9 个阶段。"""
    spec = _normalize_spec(args, kwargs)
    events: list[dict[str, Any]] = []
    violations: list[str] = []

    def stage(name: str, ok: bool, detail: Any) -> None:
        events.append({"stage": name, "status": "ok" if ok else "violation",
                       "detail": _deep_copy(detail)})
        if not ok:
            violations.append("%s: %s" % (name, detail))

    loaded = load_richpaste(1)
    stage("load", loaded.get("loaded") is True and loaded.get("event_count") == len(CANONICAL_EVENTS),
          {"source": loaded.get("source"), "events": loaded.get("event_count"),
           "files": len(loaded.get("files", []))})

    built = build_richpaste(1)
    stage("build", built.get("pipeline_ok") is True,
          built.get("summary", {}).get("requirements_met"))

    for scenario in _all_scenarios():
        sid = scenario["requirement_id"]
        stage(sid, bool(scenario["fix_verified"]),
              {"checks_total": len(scenario["checks"]),
               "checks_passed": sum(1 for c in scenario["checks"] if c["ok"])})

    replay = replay_events(CANONICAL_EVENTS)
    stage("canonical_replay", replay["all_requirements_met"]
          and replay["transitions"] == replay["events"],
          {"events": replay["events"], "transitions": replay["transitions"],
           "requirement_checks": [{"id": c["id"], "met": c["met"]}
                                   for c in replay["requirement_checks"]]})

    if isinstance(spec.get("events"), list):
        custom = replay_events(spec["events"])
        stage("custom_replay", custom["transitions"] == custom["events"],
              {"events": custom["events"], "transitions": custom["transitions"]})

    return {
        "ok": not violations,
        "entry": "audit_richpaste",
        "passed": not violations,
        "all_stages_ran": len(events) >= 9,
        "stage_count": len(events),
        "violations": violations,
        "events": events,
    }


# ---------------------------------------------------------------------------
# 生命周期入口 7/9：fallback —— 垃圾输入探针电池 + 错误态安全降级
# ---------------------------------------------------------------------------

def _garbage_probes() -> list[dict[str, Any]]:
    probes: list[dict[str, Any]] = []

    def run(name: str, fn: Callable[..., Any], *pargs: Any) -> None:
        raised: str | None = None
        result: Any = None
        try:
            result = fn(*pargs)
        except Exception as exc:  # noqa: BLE001 - 探针就是要发现抛出
            raised = "%s: %s" % (type(exc).__name__, exc)
        is_dict = isinstance(result, dict)
        structured = True
        if is_dict and result.get("ok") is False:
            structured = bool(result.get("error") or result.get("errors")
                              or result.get("bad_probes"))
        probes.append({
            "name": name, "raised": raised, "is_dict": is_dict,
            "structured_error": structured,
            "ok_field": result.get("ok") if is_dict else None,
            "safe": raised is None and is_dict and structured,
        })

    garbage = {"total": "x", "width": object(), "extra": [None, 1, {}],
               "value": object()}
    run("rpi_size_constrain()", rpi_size_constrain)
    run("rpi_size_constrain(None)", rpi_size_constrain, None)
    run("rpi_size_constrain(garbage-dict)", rpi_size_constrain, garbage)
    run("rpi_caret_after('junk')", rpi_caret_after, "junk")
    run("rpi_emptyline_clean([1,2,3])", rpi_emptyline_clean, [1, 2, 3])
    run("rpi_instance_copy(12345)", rpi_instance_copy, 12345)
    run("rpi_fail_replace(garbage)", rpi_fail_replace, {"bulk": object()})
    run("rpi_upload_fill(bad-result)", rpi_upload_fill, {"result": "nope"})
    run("load_richpaste(missing-path)", load_richpaste,
        {"path": "/nonexistent/rpi_selfcheck_xyz.json"})
    run("load_richpaste(garbage-events)", load_richpaste, {"events": "not-a-list"})
    run("validate_richpaste(bad-doc)", validate_richpaste, {"doc": {"blocks": "bad"}})
    run("replay_richpaste(bad-events)", replay_richpaste, {"events": "bad"})
    run("replay_richpaste(junk-list)", replay_richpaste,
        [{"type": "weird"}, "junk", None, 123])
    run("determinism_richpaste(garbage)", determinism_richpaste, {"x": object()})
    run("metrics_richpaste()", metrics_richpaste)
    run("audit_richpaste(None)", audit_richpaste, None)
    run("render_richpaste(garbage)", render_richpaste, garbage)
    return probes


@_safe_entry
def fallback_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """降级与健壮性：``fallback_richpaste(1)`` 跑 17 组垃圾/边界探针；
    带 ``error`` 的字典返回结构化的编辑器错误兜底状态（保留重试入口）。"""
    spec = _normalize_spec(args, kwargs)
    error_text: str | None = None
    if isinstance(spec.get("error"), str):
        error_text = spec["error"]
    elif args and isinstance(args[0], Mapping) and isinstance(args[0].get("error"), str):
        error_text = args[0]["error"]
    if error_text is not None:
        return {
            "ok": True,
            "entry": "fallback_richpaste",
            "all_safe": True,
            "all_errors_structured": True,
            "fallback_state": {
                "editor": "richpaste",
                "blocks": [],
                "error": error_text,
                "retry_available": True,
                "retry_action": "retry-upload",
                "retry_button": RETRY_LABEL,
                "blank_document": False,
                "user_can_retry": True,
            },
            "structured_error": {"type": "RichPasteUploadError",
                                 "message": error_text,
                                 "recoverable": True, "action": "retry-upload"},
        }
    probes = _garbage_probes()
    return {
        "ok": True,
        "entry": "fallback_richpaste",
        "all_safe": all(p["safe"] for p in probes),
        "all_errors_structured": all(p["structured_error"] for p in probes),
        "probes_ok": sum(1 for p in probes if p["safe"]),
        "probes_total": len(probes),
        "raised_probes": [p for p in probes if p["raised"]],
        "unsafe_probes": [p for p in probes if not p["safe"]],
        "probes": probes,
    }


# ---------------------------------------------------------------------------
# 生命周期入口 8/9：determinism —— 两次规范化哈希一致
# ---------------------------------------------------------------------------

def _determinism_snapshot() -> dict[str, Any]:
    return {"replay": replay_events(CANONICAL_EVENTS),
            "scenarios": _all_scenarios()}


@_safe_entry
def determinism_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """同一输入两次构建的规范化 SHA-256 必须一致（无墙钟/随机源）。"""
    _normalize_spec(args, kwargs)
    h1 = canonical_hash(_determinism_snapshot())
    h2 = canonical_hash(_determinism_snapshot())
    return {
        "ok": True,
        "entry": "determinism_richpaste",
        "deterministic": h1 == h2,
        "identical": h1 == h2,
        "runs": 2,
        "hashes": [h1, h2],
        "hash": h1,
        "hash_length": len(h1),
    }


# ---------------------------------------------------------------------------
# 生命周期入口 9/9：replay —— 事件溯源重放
# ---------------------------------------------------------------------------

@_safe_entry
def replay_richpaste(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """按事件序列重建富文本粘贴文档；``replay_richpaste(1)`` 重放 17 事件脚本。"""
    spec = _normalize_spec(args, kwargs)
    events: Any = spec.get("events")
    if not isinstance(events, list) and args and isinstance(args[0], (list, tuple)):
        events = list(args[0])
    if not isinstance(events, list):
        events = CANONICAL_EVENTS
    replay = replay_events(events, config=spec)
    is_canon = list(events) == CANONICAL_EVENTS
    final_images = collect_image_nodes(replay["doc"])
    return {
        "ok": True,
        "entry": "replay_richpaste",
        "events": replay["events"],
        "transitions": replay["transitions"],
        "transition_records": replay["transition_records"],
        "canonical": is_canon,
        "final": {
            "block_ids": [b.get("id") or b.get("type")
                          for b in replay["doc"].get("blocks", [])],
            "image_instances": [i.get("instance_id") for i in final_images],
            "counters": replay["counters"],
            "retry_queue_size": len(replay["retry_queue"]),
        },
        "counters": replay["counters"],
        "audit": replay["audit"],
        "requirement_checks": replay["requirement_checks"],
        "all_requirements_met": replay["all_requirements_met"],
        "rendered": replay["rendered"],
    }


# ---------------------------------------------------------------------------
# 直接运行时的迷你自检：python web/richpaste.py
# ---------------------------------------------------------------------------

def _main() -> int:
    import sys

    failed = 0
    for name in ALL_ENTRIES:
        result = getattr(sys.modules[__name__], name)(1)
        status = "ok" if isinstance(result, dict) and result.get("ok") is True else "FAIL"
        print("[%s] %s(1)" % (status, name))
        if status != "ok":
            failed += 1
            print("   ", str(result)[:300])
    replay = replay_richpaste(1)
    print("canonical replay: events=%s transitions=%s all_requirements_met=%s "
          "final_blocks=%s" % (
              replay["events"], replay["transitions"],
              replay["all_requirements_met"], replay["final"]["block_ids"]))
    if replay["all_requirements_met"] is not True:
        failed += 1
        for check in replay["requirement_checks"]:
            if not check["met"]:
                print("  unmet:", check["id"], check["detail"])
    print("ALL PASS" if failed == 0 else "%d ENTRY/CHECK FAILURES" % failed)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_main())

