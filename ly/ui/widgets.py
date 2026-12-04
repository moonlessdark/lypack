"""通用 UI 组件。"""

from __future__ import annotations

import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk
from typing import Callable, Iterable

from ..core.imaging import build_preview
from .theme import BUTTON_DISABLED, BUTTON_PALETTE, FONT_FAMILY, Theme, ui_scale


def _mix_color(c1: str, c2: str, t: float) -> str:
    """在两个 #RRGGBB 颜色之间线性插值。"""
    t = max(0.0, min(1.0, t))
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


def fit_column_width(theme: Theme, design_width: int, *texts: str) -> int:
    """表格列宽兜底：设计宽度 × DPI 之后，再和真实字体宽度取较大值。

    Tk 把 point 字号换算成整数像素时有取整误差（10pt 在 96 / 144 DPI 下分别是
    13px / 20px，比例 1.54 > 1.5），纯按比例放大的列宽会比文字窄一点，
    表现为“修改时间”这类长文本末尾被截断，所以这里按实际字体再兜一次。
    """
    need = max((theme.font.measure(text) for text in texts if text), default=0)
    return max(theme.px(design_width), need + theme.px(16))


@dataclass(frozen=True)
class TableColumn:
    """自适应表格的一列定义。

    ``adaptive`` 为 True 的列（资源路径 / 名称等）按窗口宽度分配剩余空间；
    其余的列（时间 / 状态 / 大小等）使用 ``width`` 的固定设计宽度，
    避免这些短字段跟着窗口一起被拉宽或压缩。
    """

    key: str
    title: str
    width: int = 120
    adaptive: bool = False
    weight: int = 1
    anchor: str = "center"
    sample: str = ""
    min_width: int = 48


class AdaptiveColumns:
    """让 Treeview 列宽随控件宽度自适应，并把超出列宽的文本截断为“…”"""

    RENDER_DELAY_MS = 60
    # 单元格左右留白（96 DPI 设计像素），截断时预留出来，避免顶到边框。
    # 与 fit_column_width() 的 +16 保持一致，固定宽度的“修改时间”才刚好放下。
    CELL_PADDING = 16
    MIN_WIDTH = 24
    CACHE_LIMIT = 6000

    def __init__(self, tree: ttk.Treeview, theme: Theme,
                 columns: Iterable[TableColumn]) -> None:
        self.tree = tree
        self.theme = theme
        self.columns = list(columns)
        self._font = theme.font
        self._raw: dict[str, tuple[str, ...]] = {}
        self._widths: dict[str, int] = {}
        self._cache: dict[tuple[str, int], str] = {}
        self._pending = None
        for col in self.columns:
            tree.heading(col.key, text=col.title, anchor="center")
            tree.column(col.key, anchor=col.anchor, stretch=False,
                        minwidth=theme.px(self.MIN_WIDTH))
        self._apply_widths(theme.px(sum(col.width for col in self.columns)))
        tree.bind("<Configure>", self._on_configure, add="+")

    # ------------------------------------------------------------ 插入
    def insert(self, parent: str = "", index="end", *,
               values: Iterable[object], iid: str | None = None,
               tags: tuple[str, ...] | list[str] = ()) -> str:
        raw = tuple("" if value is None else str(value) for value in values)
        shown = self._truncate(raw)
        if iid is None:
            new_iid = self.tree.insert(parent, index, values=shown, tags=tags)
        else:
            new_iid = self.tree.insert(parent, index, iid=iid, values=shown,
                                       tags=tags)
        self._raw[new_iid] = raw
        return new_iid

    def clear(self) -> None:
        children = self.tree.get_children("")
        if children:
            self.tree.delete(*children)
        self._raw.clear()

    # ------------------------------------------------------------ 布局
    def _on_configure(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.tree:
            return
        if self._pending is not None:
            try:
                self.tree.after_cancel(self._pending)
            except tk.TclError:
                pass
        try:
            self._pending = self.tree.after(self.RENDER_DELAY_MS, self._layout)
        except tk.TclError:
            self._pending = None

    def _layout(self) -> None:
        self._pending = None
        try:
            if not self.tree.winfo_exists():
                return
            self._apply_widths(self.tree.winfo_width())
        except tk.TclError:
            pass

    def _apply_widths(self, width: int) -> None:
        widths = self._compute_widths(width)
        if widths == self._widths:
            return
        self._widths = widths
        for key, value in widths.items():
            try:
                self.tree.column(key, width=max(1, value))
            except tk.TclError:
                return
        self._render()

    def _compute_widths(self, width: int) -> dict[str, int]:
        px = self.theme.px
        widths: dict[str, int] = {}
        fixed_total = 0
        flexible: list[TableColumn] = []
        for col in self.columns:
            if col.adaptive:
                flexible.append(col)
                continue
            value = max(
                fit_column_width(self.theme, col.width, col.title, col.sample),
                self.theme.font_bold.measure(col.title) + px(16),
            )
            widths[col.key] = value
            fixed_total += value
        if not flexible:
            return widths

        # 窗口宽度已知时按真实宽度分配，否则先退回设计宽度。
        if width <= 1:
            for col in flexible:
                widths[col.key] = px(col.width)
            return widths

        available = max(0, width - fixed_total - px(2))
        minimums = {
            col.key: max(px(col.min_width),
                         self.theme.font_bold.measure(col.title) + px(16))
            for col in flexible
        }
        minimum_total = sum(minimums.values())
        total_weight = sum(max(1, col.weight) for col in flexible) or 1

        if available >= minimum_total:
            extra = available - minimum_total
            remaining = extra
            for index, col in enumerate(flexible):
                if index == len(flexible) - 1:
                    share = remaining
                else:
                    share = int(extra * max(1, col.weight) / total_weight)
                    remaining -= share
                widths[col.key] = minimums[col.key] + share
        else:
            # 窗口太窄：按比例压缩，至少保留一个能显示“…”的宽度。
            ratio = available / minimum_total if minimum_total else 0
            floor = px(self.MIN_WIDTH)
            for col in flexible:
                widths[col.key] = max(floor, int(minimums[col.key] * ratio))
        return widths

    # ------------------------------------------------------------ 截断
    def _truncate(self, values: tuple[str, ...]) -> tuple[str, ...]:
        shown = []
        for index, value in enumerate(values):
            if index >= len(self.columns):
                shown.append(value)
                continue
            col = self.columns[index]
            width = self._widths.get(col.key, 0)
            limit = width - self.theme.px(self.CELL_PADDING)
            shown.append(self._ellipsize(value, limit))
        return tuple(shown)

    def _ellipsize(self, text: str, limit: int) -> str:
        if not text or limit <= 0:
            return "" if text else text
        if self._font.measure(text) <= limit:
            return text
        cache_key = (text, limit)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        ellipsis = "…"
        ellipsis_width = self._font.measure(ellipsis)
        if limit <= ellipsis_width:
            result = ellipsis
        else:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if self._font.measure(text[:middle]) + ellipsis_width <= limit:
                    low = middle
                else:
                    high = middle - 1
            result = text[:low] + ellipsis
        if len(self._cache) > self.CACHE_LIMIT:
            self._cache.clear()
        self._cache[cache_key] = result
        return result

    def _render(self) -> None:
        if not self._raw:
            return
        existing = set(self.tree.get_children(""))
        for iid in [key for key in self._raw if key not in existing]:
            self._raw.pop(iid, None)
        for iid, raw in list(self._raw.items()):
            try:
                self.tree.item(iid, values=self._truncate(raw))
            except tk.TclError:
                self._raw.pop(iid, None)


def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
                 radius: float = 10, **kw):
    """在 Canvas 上绘制圆角矩形（返回 item id）。"""
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1, x2 - r, y1,
        x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r,
        x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kw)


class RoundButton(tk.Canvas):
    """圆角按钮。

    ttk 的按钮元素只能是矩形，想要圆角 + 明确的对比度只能自己画：这里用
    Canvas 画圆角矩形和文字，悬停 / 按下 / 禁用 / 焦点四种状态在本地计算，
    不依赖主题贴图，因此没有 sv-ttk 那类 PNG 重绘开销。

    尺寸随文字自动伸缩，所有内边距都走 Theme.px()，150% 缩放下比例一致。
    """

    RADIUS = 6
    # 变体 → (横向内边距, 纵向内边距)，单位是 96 DPI 设计像素
    _PADDING = {
        "default": (16, 7),
        "primary": (18, 8),
        "soft": (14, 7),
        "ghost": (10, 5),
        "danger": (16, 7),
    }

    def __init__(self, parent: tk.Misc, theme: Theme, text: str = "", *,
                 command: Callable[[], None] | None = None,
                 variant: str = "default", **kw) -> None:
        self.theme = theme
        self._variant = variant if variant in BUTTON_PALETTE else "default"
        self._text = text
        self._command = command
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._focused = False
        self._font = theme.font_bold if self._variant == "primary" else theme.font
        self._parent_bg = _parent_bg(parent, theme)
        super().__init__(parent, bg=self._parent_bg, bd=0, highlightthickness=0,
                         takefocus=1, cursor="hand2", **kw)
        self._sync_size()
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", self._on_focus)
        self.bind("<FocusOut>", self._on_focus)
        self.bind("<space>", self._on_key)
        self.bind("<Return>", self._on_key)
        self._draw()

    # ------------------------------------------------------------ 绘制
    def _draw(self) -> None:
        colors = BUTTON_PALETTE[self._variant] if self._enabled else BUTTON_DISABLED
        fill = colors["fill"] or self._parent_bg
        border = colors["border"] or fill
        if self._enabled:
            if self._pressed:
                fill = colors["press"]
            elif self._hover:
                fill = colors["hover"]

        self.delete("all")
        w = max(self.winfo_width(), 1)
        h = max(self.winfo_height(), 1)
        radius = self.theme.px(self.RADIUS)
        rounded_rect(self, 0, 0, w - 1, h - 1, radius, fill=fill, outline=border)
        if self._focused:
            rounded_rect(self, 1, 1, w - 2, h - 2, radius, fill="",
                         outline=self.theme.colors["accent"])
        if self._text:
            self.create_text(w // 2, h // 2, text=self._text,
                             fill=colors["text"], font=self._font)

    def _sync_size(self) -> None:
        hpad, vpad = self._PADDING[self._variant]
        px = self.theme.px
        width = self._font.measure(self._text) + 2 * px(hpad) if self._text \
            else 2 * px(hpad)
        height = self._font.metrics("linespace") + 2 * px(vpad)
        super().configure(width=width, height=height)

    # ------------------------------------------------------------ 交互
    def invoke(self) -> None:
        if self._enabled and self._command is not None:
            self._command()

    def _on_enter(self, _event=None) -> None:
        if self._enabled:
            self._hover = True
            self._draw()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._pressed = False
        self._draw()

    def _on_press(self, _event=None) -> None:
        if self._enabled:
            self.focus_set()
            self._pressed = True
            self._draw()

    def _on_release(self, event=None) -> None:
        if not self._enabled:
            return
        inside = (event is not None
                  and 0 <= event.x < self.winfo_width()
                  and 0 <= event.y < self.winfo_height())
        was_pressed = self._pressed
        self._pressed = False
        self._draw()
        if was_pressed and inside:
            self.invoke()

    def _on_key(self, _event=None) -> None:
        if self._enabled:
            self._pressed = True
            self._draw()
            self.after(60, self._release_from_key)

    def _release_from_key(self) -> None:
        self._pressed = False
        self._draw()
        self.invoke()

    def _on_focus(self, _event=None) -> None:
        self._focused = self.focus_get() is self
        self._draw()

    # ------------------------------------------------------- 兼容接口
    def configure(self, cnf=None, **kw):
        """兼容 ttk.Button 的用法：支持 text / state / command 动态修改。"""
        if "command" in kw:
            self._command = kw.pop("command")
        text = kw.pop("text", None)
        state = kw.pop("state", None)
        if cnf or kw:
            super().configure(cnf, **kw)
        if text is not None:
            self._text = text
            self._sync_size()
        if state is not None:
            self._enabled = state != "disabled"
            super().configure(cursor="hand2" if self._enabled else "arrow")
        self._draw()

    config = configure

    def cget(self, key):
        if key == "text":
            return self._text
        if key == "state":
            return "normal" if self._enabled else "disabled"
        return super().cget(key)


def _parent_bg(widget: tk.Misc, theme: Theme) -> str:
    """取父容器底色，供 ghost / 透明按钮透出背景。ttk 容器没有 -bg 时用页面底色。"""
    try:
        return str(widget.cget("bg"))
    except tk.TclError:
        return theme.colors["bg"]


class ToolTip:
    """轻量悬浮提示：鼠标停留后显示完整文本。"""

    def __init__(self, widget: tk.Misc, text, *, delay: int = 450) -> None:
        self.widget = widget
        self._text = text
        self._delay = delay
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _value(self) -> str:
        return self._text() if callable(self._text) else self._text

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after = self.widget.after(self._delay, self._show)

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _show(self) -> None:
        self._after = None
        try:
            if not self.widget.winfo_exists():
                return
        except tk.TclError:
            return
        text = self._value()
        if not text or text == "-" or self._tip is not None:
            return
        scale = ui_scale(self.widget)
        x = self.widget.winfo_rootx() + round(8 * scale)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + round(4 * scale)
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        tk.Label(tip, text=text, bg="#FFFCE8", fg="#333333",
                 relief="solid", bd=1, font=(FONT_FAMILY, 9),
                 justify="left", padx=round(6 * scale), pady=round(3 * scale)).pack()
        self._tip = tip

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


class AsyncPreview:
    """在后台线程生成预览，主线程回调显示。

    只保留最新一次请求：快速切换列表项时，旧的解码结果会被丢弃，
    避免 UI 线程被 DDS 解码 / PNG 编码卡住。
    """

    def __init__(self, widget: tk.Misc, on_ready: Callable[[object, object], None],
                 *, poll_ms: int = 30) -> None:
        self.widget = widget
        self.on_ready = on_ready
        self.poll_ms = poll_ms
        self._lock = threading.Lock()
        self._request = None
        self._result = None
        self._running = False
        self._polling = False
        self._seq = 0
        self._latest = 0

    def request(self, key, loader: Callable[[], object]) -> int:
        self._seq += 1
        token = self._seq
        self._latest = token
        with self._lock:
            # 新请求直接替换尚未开始的旧请求（latest wins）
            self._request = (token, key, loader)
            if not self._running:
                self._running = True
                threading.Thread(target=self._work, daemon=True).start()
        self._start_poll()
        return token

    def _start_poll(self) -> None:
        if self._polling:
            return
        self._polling = True
        try:
            self.widget.after(self.poll_ms, self._poll)
        except tk.TclError:
            self._polling = False

    def _work(self) -> None:
        while True:
            with self._lock:
                request = self._request
                self._request = None
                if request is None:
                    self._running = False
                    return
                token, key, loader = request
            try:
                value = loader()
            except Exception as exc:  # noqa: BLE001
                value = exc
            with self._lock:
                self._result = (token, key, value)

    def _poll(self) -> None:
        with self._lock:
            result = self._result
            self._result = None
        if result is not None:
            token, key, value = result
            if token == self._latest:
                try:
                    self.on_ready(key, value)
                except Exception:  # noqa: BLE001 - 回调失败不应中断轮询
                    pass
        # 回调里可能又发起新请求，这里在回调之后重新判断。
        with self._lock:
            busy = self._request is not None or self._running
        if busy:
            try:
                self.widget.after(self.poll_ms, self._poll)
                return
            except tk.TclError:
                pass
        self._polling = False


class GradientBar(tk.Canvas):
    """窗口顶部的渐变装饰条。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *, height: int = 4,
                 colors: tuple[str, ...] | None = None) -> None:
        self._colors = colors or (theme.colors["accent_dark"], theme.colors["accent"],
                                  "#4C9FF0")
        height = theme.px(height)
        super().__init__(parent, height=height, bd=0, highlightthickness=0,
                         bg=self._colors[0])
        self._height = height
        self._last_width = -1
        self.bind("<Configure>", self._draw)

    def _draw(self, _event=None) -> None:
        width = self.winfo_width()
        if width <= 1 or width == self._last_width:
            return
        self._last_width = width
        self.delete("all")
        segments = len(self._colors) - 1
        # 约 96 段足够平滑；核显上比原来的 160 段更轻，拖动窗口时更稳。
        step = max(2, width // 96)
        for x in range(0, width, step):
            t = (x / max(1, width - 1)) * segments
            i = min(int(t), segments - 1)
            color = _mix_color(self._colors[i], self._colors[i + 1], t - i)
            self.create_rectangle(x, 0, min(width, x + step), self._height,
                                  fill=color, outline="")


class Card(tk.Frame):
    """带 1px 边框的白色卡片。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *, padding: int = 14, **kw) -> None:
        super().__init__(parent, bg=theme.colors["border"], highlightthickness=0, bd=0, **kw)
        self.theme = theme
        self.body = tk.Frame(self, bg=theme.colors["surface"])
        self.body.pack(fill="both", expand=True, padx=1, pady=1)
        self.inner = tk.Frame(self.body, bg=theme.colors["surface"])
        pad = theme.px(padding)
        self.inner.pack(fill="both", expand=True, padx=pad, pady=pad)


class SectionTitle(ttk.Frame):
    def __init__(self, parent: tk.Misc, theme: Theme, text: str, sub: str = "") -> None:
        super().__init__(parent, style="Card.TFrame")
        self.theme = theme
        tk.Label(self, text=text, bg=theme.colors["surface"], fg=theme.colors["ink"],
                 font=theme.font_bold, anchor="w").pack(side="left")
        if sub:
            tk.Label(self, text=sub, bg=theme.colors["surface"], fg=theme.colors["muted"],
                     font=theme.font_small, anchor="w").pack(side="left", padx=(8, 0))


class PreviewPane(tk.Frame):
    """图片 + 信息预览面板。"""

    def __init__(self, parent: tk.Misc, theme: Theme, *, width: int = 356) -> None:
        super().__init__(parent, bg=theme.colors["surface"], width=theme.px(width))
        self.theme = theme
        self._photo = None
        self.configure(highlightthickness=1, highlightbackground=theme.colors["border"])
        self.pack_propagate(False)

        px = theme.px
        c = theme.colors
        header = tk.Frame(self, bg=c["surface"])
        header.pack(fill="x", padx=px(14), pady=(px(14), px(2)))
        mark = tk.Canvas(header, width=px(4), height=px(16), bg=c["surface"],
                         highlightthickness=0)
        mark.pack(side="left", padx=(0, px(8)))
        rounded_rect(mark, 0, 0, px(4), px(16), px(2),
                     fill=c["accent"], outline="")
        self.heading = tk.Label(header, text="预览", bg=c["surface"],
                                fg=c["ink"], font=theme.font_bold, anchor="w")
        self.heading.pack(side="left")

        self.subtitle = tk.Label(self, text="选择一个文件查看详情", bg=c["surface"],
                                 fg=c["muted"], font=theme.font_small, anchor="w")
        self.subtitle.pack(fill="x", padx=px(14))

        self.canvas = tk.Canvas(self, bg=c["surface_alt"], bd=0,
                                highlightthickness=1, highlightbackground=c["border"],
                                height=px(150), width=px(320))
        self.canvas.pack(fill="both", expand=True, padx=px(14), pady=px(10))
        self._canvas_text = self.canvas.create_text(
            px(10), px(10), anchor="nw", fill=c["muted"], font=theme.font_small,
            text="")

        self.info = tk.Text(self, height=6, width=1, bd=0, highlightthickness=0,
                            bg=c["surface"], fg=c["ink_soft"],
                            font=theme.font_small, wrap="word", state="disabled",
                            padx=px(14), pady=px(4), spacing1=px(1), spacing3=px(3))
        self.info.pack(fill="x", padx=0, pady=(0, px(12)))

    def clear(self, message: str = "选择一个文件查看详情") -> None:
        self._photo = None
        self.heading.configure(text="预览")
        self.subtitle.configure(text=message)
        self.canvas.delete("preview")
        self.canvas.itemconfigure(self._canvas_text, text="")
        self._set_info([])

    def _set_info(self, lines: Iterable[str]) -> None:
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        for line in lines:
            self.info.insert("end", line + "\n")
        self.info.configure(state="disabled")

    def show(self, path: Path | None, title: str, subtitle: str = "",
             info_lines: Iterable[str] | None = None, image_bytes: bytes | None = None) -> None:
        preview = None
        if image_bytes is not None:
            preview = preview_from_bytes(image_bytes, self.theme)
        elif path is not None:
            preview = build_preview(path)
        self.show_preview(preview, title, subtitle, info_lines)

    def show_preview(self, preview, title: str, subtitle: str = "",
                     info_lines: Iterable[str] | None = None) -> None:
        """显示已经生成好的 Preview（图片解码已在后台线程完成）。"""
        self.heading.configure(text=title)
        self.subtitle.configure(text=subtitle)
        self.canvas.delete("preview")
        self._photo = None

        if preview is None:
            self.canvas.itemconfigure(self._canvas_text, text="")
            self._set_info(info_lines or [])
            return

        if preview.error:
            self.canvas.itemconfigure(self._canvas_text, text=preview.error)
        elif preview.path is not None:
            try:
                cw = max(self.canvas.winfo_width(), self.theme.px(300))
                ch = max(self.canvas.winfo_height(), self.theme.px(220))
                photo = fit_photo(preview.path, cw, ch, self.canvas)
                self._photo = photo
                self.canvas.create_image(cw // 2, ch // 2, image=photo, tags="preview")
                self.canvas.itemconfigure(self._canvas_text, text="")
                self.canvas.itemconfigure(self._canvas_text, fill=self.theme.colors["muted"])
            except tk.TclError as exc:
                self.canvas.itemconfigure(self._canvas_text, text=f"无法显示图片：{exc}")

        self._set_info(info_lines or [])

    def show_message(self, title: str, subtitle: str = "",
                     info_lines: Iterable[str] | None = None) -> None:
        """清掉旧图，仅显示标题 / 提示（例如“正在生成预览…”）。"""
        self.heading.configure(text=title)
        self.subtitle.configure(text=subtitle)
        self.canvas.delete("preview")
        self._photo = None
        self.canvas.itemconfigure(self._canvas_text, text=subtitle)
        self._set_info(info_lines or [])



def preview_from_bytes(data: bytes, theme: Theme | None = None):
    """把内存中的图片数据生成预览（DDS 优先走 Pillow，统一缓存在 AppData）。"""
    from ..core.imaging import build_preview_bytes

    return build_preview_bytes(data)


def fit_photo(path: str | Path, max_w: int, max_h: int,
              master: tk.Misc | None = None):
    """按可用区域自适应缩放图片：既可缩小，也可放大。

    风物志卡牌图标只有 90×90，预览区通常有 300px 以上；旧实现只做
    ``subsample`` 缩小，所以图标永远保持 90×90。这里优先用 Pillow 做
    精确比例缩放；没有 Pillow 时回退到 Tk 的整数倍 ``zoom`` / ``subsample``。
    """
    max_w = max(1, int(max_w))
    max_h = max(1, int(max_h))
    try:
        from PIL import Image, ImageTk  # type: ignore
    except Exception:  # pragma: no cover - Pillow 为可选依赖
        Image = ImageTk = None  # type: ignore
    if Image is not None and ImageTk is not None:
        try:
            img = Image.open(path)
            img.load()
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            w, h = img.size
            scale = min(max_w / max(w, 1), max_h / max(h, 1))
            new_w = max(1, round(w * scale))
            new_h = max(1, round(h * scale))
            if (new_w, new_h) != (w, h):
                img = img.resize((new_w, new_h), Image.LANCZOS)
            return ImageTk.PhotoImage(img, master=master)
        except Exception:  # noqa: BLE001 - 回退到 Tk 原生缩放
            pass

    photo = tk.PhotoImage(file=str(path), master=master)
    if photo.width() > max_w or photo.height() > max_h:
        factor = max((photo.width() + max_w - 1) // max_w,
                     (photo.height() + max_h - 1) // max_h)
        if factor > 1:
            photo = photo.subsample(factor, factor)
    else:
        factor = min(max_w // max(photo.width(), 1),
                     max_h // max(photo.height(), 1))
        if factor > 1:
            photo = photo.zoom(factor, factor)
    return photo


# 兼容旧调用名
_preview_from_bytes = preview_from_bytes



def _guess_suffix(data: bytes) -> str:
    if data[:4] == b"DDS ":
        return ".dds"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:2] == b"BM":
        return ".bmp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".bin"


class StatusBar(tk.Frame):
    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        c = theme.colors
        px = theme.px
        super().__init__(parent, bg=c["surface"], height=px(34))
        self.theme = theme
        self.pack_propagate(False)
        tk.Frame(self, bg=c["border"], height=1).pack(fill="x", side="top")

        bar = tk.Frame(self, bg=c["surface"])
        bar.pack(fill="both", expand=True)
        self._bar = bar

        dot = tk.Canvas(bar, width=px(8), height=px(8), bg=c["surface"],
                        highlightthickness=0)
        dot.pack(side="left", padx=(px(14), 0))
        dot.create_oval(0, 0, px(6), px(6), fill=c["accent"], outline="")

        self.msg = tk.Label(bar, text="就绪", bg=c["surface"],
                            fg=c["muted"], font=theme.font_small, anchor="w")
        self.msg.pack(side="left", padx=(px(7), px(14)))
        self.extra = tk.Label(bar, text="", bg=c["surface"],
                              fg=c["muted"], font=theme.font_small, anchor="e")
        self.extra.pack(side="right", padx=px(14))
        # 进度条本身不能显示文字，单独放一个百分比标签；固定宽度避免
        # “0%”到“100%”时右侧内容左右跳动。
        self.percent = tk.Label(bar, text="", bg=c["surface"], fg=c["muted"],
                                font=theme.font_small, width=5, anchor="e")
        self.progress = ttk.Progressbar(bar, mode="determinate", length=px(180),
                                        style="Horizontal.TProgressbar")
        self.cancel_btn = RoundButton(bar, theme, "取消", variant="ghost",
                                      command=self._on_cancel)
        self._cancel_cb = None
        self._progress_visible = False
        self._mode = "determinate"

    def set_message(self, text: str) -> None:
        self.msg.configure(text=text)

    def set_extra(self, text: str) -> None:
        self.extra.configure(text=text)

    def _set_mode(self, mode: str) -> None:
        """切换确定进度 / 不确定进度（流动动画）。

        保存、解包的后半段只有一次长时间的磁盘拷贝，无法给出细粒度百分比；
        这时切到 indeterminate，让进度条持续流动，用户能看出程序还在工作。
        """
        if self._mode == mode:
            return
        self.progress.stop()
        if mode == "indeterminate":
            self.progress.configure(mode="indeterminate", maximum=100, value=0)
            self.progress.start(18)
        else:
            self.progress.configure(mode="determinate")
        self._mode = mode

    def start_progress(self, cancel_cb=None) -> None:
        self._cancel_cb = cancel_cb
        if not self._progress_visible:
            # pack 顺序：百分比紧跟在进度条右侧。
            self.percent.pack(in_=self._bar, side="right",
                              padx=(0, self.theme.px(4)))
            self.progress.pack(in_=self._bar, side="right",
                               padx=(0, self.theme.px(4)))
            if cancel_cb:
                self.cancel_btn.pack(in_=self._bar, side="right",
                                     padx=(0, self.theme.px(10)))
            self._progress_visible = True
        self._set_mode("determinate")
        self.progress.configure(value=0, maximum=100)
        self.percent.configure(text="0%")

    def update_progress(self, done: int | None, total: int | None, message: str = "") -> None:
        if message:
            short = message if len(message) <= 70 else message[:67] + "..."
            self.msg.configure(text=short)
        if done is None or total is None or total <= 0:
            # 无法量化当前阶段：改用流动动画，避免进度条停在 0% / 100%。
            self._set_mode("indeterminate")
            self.percent.configure(text="…")
            return
        self._set_mode("determinate")
        value = max(0, min(done or 0, total))
        self.progress.configure(maximum=total, value=value)
        self.percent.configure(text=f"{round(value * 100 / max(1, total))}%")

    def stop_progress(self, message: str | None = None) -> None:
        if self._progress_visible:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=0)
            self._mode = "determinate"
            self.progress.pack_forget()
            self.percent.pack_forget()
            self.cancel_btn.pack_forget()
            self._progress_visible = False
        self._cancel_cb = None
        if message is not None:
            self.msg.configure(text=message)

    def _on_cancel(self) -> None:
        if self._cancel_cb:
            self._cancel_cb()
            self.msg.configure(text="正在取消…")


class LoadingOverlay(tk.Frame):
    """覆盖整个主窗口的加载遮罩。

    大包读取、覆盖层写入和恢复都在后台线程执行；遮罩只负责告诉用户
    “程序还在工作”，并在动画期间持续调用 Tk 事件循环，避免窗口被系统
    判定为无响应。遮罩本身铺满 root，用户不会误点下面的按钮。
    """

    def __init__(self, master: tk.Misc, theme: Theme) -> None:
        c = theme.colors
        px = theme.px
        super().__init__(master, bg=c["bg"])
        self.theme = theme
        self._master = master
        card = tk.Frame(self, bg=c["surface"], highlightthickness=1,
                        highlightbackground=c["border"])
        card.place(relx=0.5, rely=0.5, anchor="center",
                   width=px(360), height=px(150))
        tk.Label(card, text="正在处理", bg=c["surface"], fg=c["ink"],
                 font=theme.font_bold).pack(pady=(px(26), px(6)))
        self._label = tk.Label(card, text="", bg=c["surface"], fg=c["muted"],
                               font=theme.font_small, wraplength=px(310))
        self._label.pack(fill="x", padx=px(24))
        self._bar = ttk.Progressbar(card, mode="indeterminate",
                                    length=px(300),
                                    style="Horizontal.TProgressbar")
        self._bar.pack(pady=(px(14), px(20)))
        self._visible = False

    def show(self, text: str = "正在处理…") -> None:
        self._label.configure(text=text)
        if not self._visible:
            self.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._visible = True
        self.lift()
        self._bar.start(16)
        try:
            self._master.update_idletasks()
        except tk.TclError:
            pass

    def set_text(self, text: str) -> None:
        self._label.configure(text=text)

    def hide(self) -> None:
        if not self._visible:
            return
        self._bar.stop()
        self.place_forget()
        self._visible = False


class Toolbar(tk.Frame):
    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        super().__init__(parent, bg=theme.colors["bg"])
        self.theme = theme


def hline(parent: tk.Misc, theme: Theme) -> tk.Frame:
    f = tk.Frame(parent, bg=theme.colors["border"], height=1)
    f.pack(fill="x")
    return f
