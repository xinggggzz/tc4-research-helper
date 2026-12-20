"""
ui_widgets.py - Crisp, Anti-Aliased Pure-White Modern UI Components for Tkinter + Pillow.

Zero extra dependencies (uses only stdlib tkinter + Pillow).
All rounded rectangles, pill buttons, toggle switches, segmented controls, and search inputs
are rendered at 2x-4x supersampling with Pillow for razor-sharp edges on Windows 10/11.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageTk

# =============================================================================
# Design Tokens (Minimalist Pure-White Apple / Linear Inspired Palette)
# =============================================================================

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"

# Surfaces
BG_CANVAS = "#F6F8FB"       # Airy cool-white main backdrop
BG_SIDEBAR = "#FFFFFF"      # Pure white navigation rail
BG_CARD = "#FFFFFF"         # Pure white card surface
BG_SUBTLE = "#F1F5F9"       # Soft mist surface (chips / inactive tracks / input fill)
BG_HOVER = "#EEF2F7"        # Gentle hover wash

# Borders
BORDER = "#E5E9F0"          # Delicate card hairline
BORDER_STRONG = "#CBD5E1"   # Control / focused neutral hairline
DIVIDER = "#EEF1F6"         # Ultra-soft inner divider

# Text
TEXT_PRIMARY = "#0F172A"    # Deep slate ink
TEXT_SECONDARY = "#475569"  # Balanced muted slate
TEXT_MUTED = "#94A3B8"      # Subtle metadata gray

# Brand Accent (Crisp Royal Blue)
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EFF6FF"
ACCENT_SOFT_HOVER = "#DBEAFE"
ACCENT_BORDER = "#BFDBFE"

# Semantic
SUCCESS = "#15803D"
SUCCESS_DOT = "#16A34A"
SUCCESS_SOFT = "#ECFDF5"
SUCCESS_BORDER = "#BBF7D0"

WARNING = "#B45309"
WARNING_SOFT = "#FFFBEB"
WARNING_BORDER = "#FDE68A"

DANGER = "#DC2626"
DANGER_HOVER = "#B91C1C"
DANGER_SOFT = "#FEF2F2"
DANGER_SOFT_HOVER = "#FEE2E2"
DANGER_BORDER = "#FECACA"


# =============================================================================
# Supersampled Pillow Rendering Helpers
# =============================================================================

def _hex_to_rgba(color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    c = color.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def render_rounded_rect(
    w: int,
    h: int,
    radius: int,
    fill: str,
    outline: Optional[str] = None,
    outline_width: float = 1.0,
    parent_bg: str = BG_CANVAS,
    shadow: bool = False,
) -> ImageTk.PhotoImage:
    """Render a crisp 3x-supersampled rounded rectangle properly alpha-composited onto `parent_bg`."""
    w = max(4, int(w))
    h = max(4, int(h))
    ss = 3
    cw, ch = w * ss, h * ss
    im = Image.new("RGBA", (cw, ch), _hex_to_rgba(parent_bg, 255))

    pad_b = ss * 2 if shadow else 0
    r = max(1, min(radius * ss, (min(cw, ch - pad_b)) // 2))

    if shadow:
        # True alpha-composited whisper-soft elevation shadow (never black-haloing!)
        sh_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh_layer)
        sd.rounded_rectangle([0, ss * 1, cw - 1, ch - 1], radius=r, fill=(15, 23, 42, 16))
        im = Image.alpha_composite(im, sh_layer)

    fg_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(fg_layer)
    ow = int(round(outline_width * ss)) if outline else 0
    rect_box = [0, 0, cw - 1, ch - 1 - pad_b]
    draw.rounded_rectangle(
        rect_box,
        radius=r,
        fill=_hex_to_rgba(fill, 255),
        outline=_hex_to_rgba(outline, 255) if outline else None,
        width=max(1, ow) if outline else 0,
    )
    im = Image.alpha_composite(im, fg_layer)
    out = im.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")
    return ImageTk.PhotoImage(out)


def render_toggle_switch(
    w: int,
    h: int,
    checked: bool,
    hovered: bool,
    parent_bg: str = BG_CARD,
) -> ImageTk.PhotoImage:
    """Render a silky smooth pill toggle switch at 4x supersampling with true alpha shadow."""
    ss = 4
    cw, ch = w * ss, h * ss
    im = Image.new("RGBA", (cw, ch), _hex_to_rgba(parent_bg, 255))

    if checked:
        track = ACCENT_HOVER if hovered else ACCENT
    else:
        track = "#BCC6D4" if hovered else "#CBD5E1"

    r = ch // 2
    t_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(t_layer).rounded_rectangle([0, 0, cw - 1, ch - 1], radius=r, fill=_hex_to_rgba(track, 255))
    im = Image.alpha_composite(im, t_layer)

    pad = max(2 * ss, int(round(ch * 0.14)))
    knob_d = ch - 2 * pad
    kx0 = (cw - pad - knob_d) if checked else pad

    sh_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(sh_layer).ellipse([kx0, pad + ss // 2, kx0 + knob_d, pad + knob_d + ss // 2], fill=(15, 23, 42, 34))
    im = Image.alpha_composite(im, sh_layer)

    k_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(k_layer).ellipse([kx0, pad, kx0 + knob_d, pad + knob_d], fill=(255, 255, 255, 255))
    im = Image.alpha_composite(im, k_layer)

    out = im.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")
    return ImageTk.PhotoImage(out)


def render_search_icon(size: int, color: str = TEXT_MUTED, bg: str = BG_SUBTLE) -> ImageTk.PhotoImage:
    """Render a crisp anti-aliased magnifying glass icon."""
    ss = 4
    s = size * ss
    im = Image.new("RGBA", (s, s), _hex_to_rgba(bg, 255))
    draw = ImageDraw.Draw(im)
    lw = max(2, int(round(1.6 * ss)))
    col = _hex_to_rgba(color, 255)
    draw.ellipse([int(s * 0.14), int(s * 0.14), int(s * 0.68), int(s * 0.68)], outline=col, width=lw)
    draw.line([(int(s * 0.60), int(s * 0.60)), (int(s * 0.86), int(s * 0.86))], fill=col, width=lw)
    return ImageTk.PhotoImage(im.resize((size, size), Image.Resampling.LANCZOS).convert("RGB"))


# =============================================================================
# Modern Reusable Widgets
# =============================================================================

class RoundedCard(tk.Canvas):
    """
    Pure-white rounded card with delicate hairline border & whisper-soft elevation.
    When `height` is omitted and `auto_height=True`, automatically grows/shrinks vertically
    to fit `card.body` at ANY Windows DPI scaling (100%/125%/150%) — zero clipped text!
    """

    def __init__(
        self,
        parent: tk.Misc,
        fill: str = BG_CARD,
        outline: str = BORDER,
        radius: int = 12,
        pad_x: int = 16,
        pad_y: int = 14,
        parent_bg: str = BG_CANVAS,
        shadow: bool = True,
        height: Optional[int] = None,
        auto_height: bool = False,
    ):
        kw: Dict[str, object] = dict(bg=parent_bg, highlightthickness=0, bd=0)
        if height is not None:
            kw["height"] = height
        super().__init__(parent, **kw)
        self._fill = fill
        self._outline = outline
        self._radius = radius
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._parent_bg = parent_bg
        self._shadow = shadow
        self._auto_height = auto_height
        self._bg_img: Optional[ImageTk.PhotoImage] = None
        self._bg_item: Optional[int] = None
        self._last_size: Tuple[int, int] = (0, 0)

        self.body = tk.Frame(self, bg=fill, bd=0, highlightthickness=0)
        self._body_win = self.create_window(pad_x, pad_y, window=self.body, anchor="nw")
        self.bind("<Configure>", self._on_configure)
        if auto_height:
            self.body.bind("<Configure>", self._on_body_configure)

    def _on_body_configure(self, event: tk.Event) -> None:
        if not self._auto_height:
            return
        shadow_b = 2 if self._shadow else 0
        want_h = max(24, int(self.body.winfo_reqheight()) + self._pad_y * 2 + shadow_b)
        cur_h = int(float(self.cget("height") or 0))
        if abs(want_h - cur_h) >= 1:
            self.configure(height=want_h)

    def _on_configure(self, event: tk.Event) -> None:
        w, h = event.width, event.height
        if w < 10 or h < 10:
            return
        shadow_b = 2 if self._shadow else 0
        inner_w = max(1, w - self._pad_x * 2)
        inner_h = max(1, h - self._pad_y * 2 - shadow_b)
        self.coords(self._body_win, self._pad_x, self._pad_y)
        if self._auto_height:
            self.itemconfigure(self._body_win, width=inner_w)
            req_h = int(self.body.winfo_reqheight())
            want_h = max(24, req_h + self._pad_y * 2 + shadow_b)
            if abs(want_h - h) >= 2:
                self.configure(height=want_h)
                return
        else:
            self.itemconfigure(self._body_win, width=inner_w, height=inner_h)

        if (w, h) == self._last_size:
            return
        self._last_size = (w, h)
        self._bg_img = render_rounded_rect(
            w, h, self._radius, self._fill, self._outline, 1.0, self._parent_bg, shadow=self._shadow
        )
        if self._bg_item is None:
            self._bg_item = self.create_image(0, 0, image=self._bg_img, anchor="nw")
            self.tag_lower(self._bg_item)
        else:
            self.itemconfigure(self._bg_item, image=self._bg_img)


class RoundedButton(tk.Canvas):
    """Crisp anti-aliased rounded pill/rect button with hover feedback & optional disabled state."""

    VARIANTS: Dict[str, Tuple[str, str, str, Optional[str], Optional[str]]] = {
        # variant: (bg, hover_bg, fg, border, hover_border)
        "primary": (ACCENT, ACCENT_HOVER, "#FFFFFF", None, None),
        "soft": (ACCENT_SOFT, ACCENT_SOFT_HOVER, ACCENT, ACCENT_BORDER, "#93C5FD"),
        "secondary": (BG_CARD, BG_HOVER, TEXT_PRIMARY, BORDER_STRONG, "#94A3B8"),
        "subtle": (BG_SUBTLE, BG_HOVER, TEXT_SECONDARY, None, BORDER),
        "danger": (DANGER_SOFT, DANGER_SOFT_HOVER, DANGER, DANGER_BORDER, "#FCA5A5"),
        "danger_solid": (DANGER, DANGER_HOVER, "#FFFFFF", None, None),
        "ghost": (BG_CARD, BG_SUBTLE, TEXT_SECONDARY, None, None),
    }

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        variant: str = "secondary",
        height: int = 34,
        width: Optional[int] = None,
        radius: int = 9,
        font_size: int = 9,
        bold: bool = False,
        parent_bg: str = BG_CARD,
    ):
        kw: Dict[str, object] = dict(bg=parent_bg, height=height, highlightthickness=0, bd=0, cursor="hand2")
        if width is not None:
            kw["width"] = width
        super().__init__(parent, **kw)
        self._text = text
        self._command = command
        self._variant = variant
        self._radius = radius
        self._font = (FONT_UI, font_size, "bold" if bold else "normal")
        self._parent_bg = parent_bg
        self._hovered = False
        self._enabled = True
        self._size: Tuple[int, int] = (width or 100, height)
        self._img_ref: Optional[ImageTk.PhotoImage] = None
        self._img_item: Optional[int] = None
        self._txt_item: Optional[int] = None

        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)

    def set_text(self, text: str) -> None:
        self._text = text
        if self._txt_item is not None:
            self.itemconfigure(self._txt_item, text=text)

    def set_variant(self, variant: str) -> None:
        if variant != self._variant:
            self._variant = variant
            self._redraw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self._redraw()

    def _on_configure(self, event: tk.Event) -> None:
        if event.width > 4 and event.height > 4:
            self._size = (event.width, event.height)
            self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        if self._enabled:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hovered = False
        self._redraw()

    def _on_click(self, _e: tk.Event) -> None:
        if self._enabled and self._command:
            self._command()

    def _redraw(self) -> None:
        w, h = self._size
        if w < 6 or h < 6:
            return
        bg, hbg, fg, bd, hbd = self.VARIANTS.get(self._variant, self.VARIANTS["secondary"])
        if not self._enabled:
            fill, out, txt_col = BG_SUBTLE, BORDER, TEXT_MUTED
        elif self._hovered:
            fill, out, txt_col = hbg, (hbd or bd), fg
        else:
            fill, out, txt_col = bg, bd, fg

        self._img_ref = render_rounded_rect(w, h, self._radius, fill, out, 1.0, self._parent_bg)
        if self._img_item is None:
            self._img_item = self.create_image(0, 0, image=self._img_ref, anchor="nw")
        else:
            self.itemconfigure(self._img_item, image=self._img_ref)

        if self._txt_item is None:
            self._txt_item = self.create_text(w * 0.5, h * 0.5, text=self._text, fill=txt_col, font=self._font)
        else:
            self.coords(self._txt_item, w * 0.5, h * 0.5)
            self.itemconfigure(self._txt_item, text=self._text, fill=txt_col, font=self._font)


class ToggleSwitch(tk.Frame):
    """Clean modern pill toggle switch with label (no legacy dotted checkbox box!)."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
        desc: str = "",
        command: Optional[Callable[[], None]] = None,
        bg: str = BG_CARD,
    ):
        super().__init__(parent, bg=bg, cursor="hand2")
        self._var = variable
        self._cmd = command
        self._bg = bg
        self._hovered = False
        self._sw_w = 38
        self._sw_h = 22
        self._img_ref: Optional[ImageTk.PhotoImage] = None

        txt_col = tk.Frame(self, bg=bg, cursor="hand2")
        txt_col.pack(side="left", fill="x", expand=True, padx=(0, 12))

        self._lbl = tk.Label(txt_col, text=text, bg=bg, fg=TEXT_PRIMARY, font=(FONT_UI, 9), anchor="w", cursor="hand2")
        self._lbl.pack(fill="x")
        if desc:
            self._desc = tk.Label(txt_col, text=desc, bg=bg, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w", cursor="hand2")
            self._desc.pack(fill="x", pady=(1, 0))
            self._desc.bind("<Button-1>", self._toggle)
            self._desc.bind("<Enter>", self._on_enter)
            self._desc.bind("<Leave>", self._on_leave)

        self._sw = tk.Canvas(self, width=self._sw_w, height=self._sw_h, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self._sw.pack(side="right")
        self._img_item: Optional[int] = None

        for w in (self, txt_col, self._lbl, self._sw):
            w.bind("<Button-1>", self._toggle)
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)

        self._var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hovered = False
        self._redraw()

    def _toggle(self, _e: tk.Event) -> None:
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _redraw(self) -> None:
        self._img_ref = render_toggle_switch(self._sw_w, self._sw_h, bool(self._var.get()), self._hovered, self._bg)
        if self._img_item is None:
            self._img_item = self._sw.create_image(0, 0, image=self._img_ref, anchor="nw")
        else:
            self._sw.itemconfigure(self._img_item, image=self._img_ref)


class SegmentedControl(tk.Canvas):
    """iOS/Linear-style clean pill segmented control bound to a tk.StringVar."""

    def __init__(
        self,
        parent: tk.Misc,
        options: Sequence[Tuple[str, str]],  # (label, value)
        variable: tk.StringVar,
        command: Optional[Callable[[], None]] = None,
        height: int = 32,
        width: int = 200,
        parent_bg: str = BG_CARD,
        font_size: int = 8,
    ):
        super().__init__(parent, width=width, height=height, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._items = list(options)
        self._var = variable
        self._cmd = command
        self._parent_bg = parent_bg
        self._font_active = (FONT_UI, font_size, "bold")
        self._font_idle = (FONT_UI, font_size)
        self._size: Tuple[int, int] = (width, height)
        self._track_img: Optional[ImageTk.PhotoImage] = None
        self._thumb_img: Optional[ImageTk.PhotoImage] = None

        self.bind("<Configure>", self._on_configure)
        self.bind("<Button-1>", self._on_click)
        self._var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _on_configure(self, event: tk.Event) -> None:
        if event.width > 10 and event.height > 10:
            self._size = (event.width, event.height)
            self._redraw()

    def _on_click(self, event: tk.Event) -> None:
        w, _h = self._size
        n = len(self._items)
        if n <= 0 or w <= 0:
            return
        idx = max(0, min(n - 1, int(event.x * n / w)))
        new_val = self._items[idx][1]
        if self._var.get() != new_val:
            self._var.set(new_val)
            if self._cmd:
                self._cmd()

    def _redraw(self) -> None:
        self.delete("all")
        w, h = self._size
        n = len(self._items)
        if n == 0 or w < 12 or h < 12:
            return
        self._track_img = render_rounded_rect(w, h, 8, BG_SUBTLE, BORDER, 1.0, self._parent_bg)
        self.create_image(0, 0, image=self._track_img, anchor="nw")

        cur = self._var.get()
        pad = 3
        seg_w = (w - pad * 2) / n
        active_idx = next((i for i, (_, val) in enumerate(self._items) if val == cur), 0)
        tx0 = int(round(pad + active_idx * seg_w))
        tw = max(8, int(round(seg_w)))
        th = max(8, h - pad * 2)
        self._thumb_img = render_rounded_rect(tw, th, 6, BG_CARD, BORDER, 1.0, BG_SUBTLE)
        self.create_image(tx0, pad, image=self._thumb_img, anchor="nw")

        for i, (label, val) in enumerate(self._items):
            cx = pad + (i + 0.5) * seg_w
            is_act = val == cur
            self.create_text(
                cx,
                h * 0.5,
                text=label,
                fill=ACCENT if is_act else TEXT_SECONDARY,
                font=self._font_active if is_act else self._font_idle,
            )


class SearchBar(tk.Canvas):
    """Modern rounded search input box with magnifying glass icon, placeholder, and clear button."""

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        placeholder: str = "搜索要素（中文 / 英文 / Tag / 原料）",
        height: int = 36,
        parent_bg: str = BG_CARD,
        on_return: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent, height=height, bg=parent_bg, highlightthickness=0, bd=0)
        self._var = variable
        self._placeholder = placeholder
        self._parent_bg = parent_bg
        self._on_return = on_return
        self._focused = False
        self._size: Tuple[int, int] = (240, height)
        self._bg_img: Optional[ImageTk.PhotoImage] = None
        self._bg_item: Optional[int] = None
        self._icon_img = render_search_icon(15, TEXT_MUTED, BG_SUBTLE)

        self._icon_item = self.create_image(14, height * 0.5, image=self._icon_img, anchor="w")

        self.entry = tk.Entry(
            self,
            textvariable=variable,
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(FONT_UI, 9),
        )
        self._ent_win = self.create_window(34, height * 0.5, window=self.entry, anchor="w")

        self._lbl_ph = tk.Label(
            self, text=placeholder, bg=BG_SUBTLE, fg=TEXT_MUTED, font=(FONT_UI, 9), cursor="xterm"
        )
        self._ph_win = self.create_window(35, height * 0.5, window=self._lbl_ph, anchor="w")
        self._lbl_ph.bind("<Button-1>", lambda _e: self.entry.focus_set())

        self._btn_clear = tk.Label(
            self, text="×", bg=BG_SUBTLE, fg=TEXT_MUTED, font=(FONT_UI, 11, "bold"), cursor="hand2", padx=4
        )
        self._clr_win = self.create_window(220, height * 0.5, window=self._btn_clear, anchor="e")
        self._btn_clear.bind("<Button-1>", self._clear)
        self._btn_clear.bind("<Enter>", lambda _e: self._btn_clear.configure(fg=TEXT_PRIMARY))
        self._btn_clear.bind("<Leave>", lambda _e: self._btn_clear.configure(fg=TEXT_MUTED))

        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<Escape>", self._on_esc)
        if on_return:
            self.entry.bind("<Return>", lambda _e: on_return())

        self._var.trace_add("write", lambda *_: self._sync_overlay_state())
        self.bind("<Configure>", self._on_configure)
        self._redraw_bg()
        self._sync_overlay_state()

    def _clear(self, _e: Optional[tk.Event] = None) -> None:
        self._var.set("")
        self.entry.focus_set()

    def _on_esc(self, _e: tk.Event) -> str:
        if self._var.get():
            self._var.set("")
            return "break"
        return ""

    def _on_focus_in(self, _e: tk.Event) -> None:
        self._focused = True
        self._redraw_bg()
        self._sync_overlay_state()

    def _on_focus_out(self, _e: tk.Event) -> None:
        self._focused = False
        self._redraw_bg()
        self._sync_overlay_state()

    def _on_configure(self, event: tk.Event) -> None:
        w, h = event.width, event.height
        if w < 40 or h < 16:
            return
        self._size = (w, h)
        self._redraw_bg()
        self.coords(self._icon_item, 12, h * 0.5)
        self.coords(self._ent_win, 33, h * 0.5)
        self.itemconfigure(self._ent_win, width=max(20, w - 62))
        self.coords(self._ph_win, 34, h * 0.5)
        self.coords(self._clr_win, w - 10, h * 0.5)

    def _redraw_bg(self) -> None:
        w, h = self._size
        if w < 20 or h < 12:
            return
        fill = BG_CARD if self._focused else BG_SUBTLE
        bd = ACCENT if self._focused else BORDER
        self._bg_img = render_rounded_rect(w, h, 9, fill, bd, 1.2 if self._focused else 1.0, self._parent_bg)
        if self._bg_item is None:
            self._bg_item = self.create_image(0, 0, image=self._bg_img, anchor="nw")
            self.tag_lower(self._bg_item)
        else:
            self.itemconfigure(self._bg_item, image=self._bg_img)

        self.entry.configure(bg=fill)
        self._lbl_ph.configure(bg=fill)
        self._btn_clear.configure(bg=fill)
        self._icon_img = render_search_icon(15, ACCENT if self._focused else TEXT_MUTED, fill)
        self.itemconfigure(self._icon_item, image=self._icon_img)

    def _sync_overlay_state(self) -> None:
        has_text = bool(self._var.get())
        self.itemconfigure(self._ph_win, state="hidden" if has_text else "normal")
        self.itemconfigure(self._clr_win, state="normal" if has_text else "hidden")


class NavItem(tk.Canvas):
    """Sleek sidebar navigation item with rounded active pill & left accent indicator."""

    def __init__(
        self,
        parent: tk.Misc,
        label: str,
        icon_char: str,
        command: Callable[[], None],
        height: int = 38,
        parent_bg: str = BG_SIDEBAR,
    ):
        super().__init__(parent, height=height, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._label = label
        self._icon = icon_char
        self._cmd = command
        self._parent_bg = parent_bg
        self._active = False
        self._hovered = False
        self._size: Tuple[int, int] = (144, height)
        self._bg_img: Optional[ImageTk.PhotoImage] = None

        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", lambda _e: self._cmd())

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self._redraw()

    def _on_configure(self, event: tk.Event) -> None:
        if event.width > 10 and event.height > 10:
            self._size = (event.width, event.height)
            self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hovered = False
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w, h = self._size
        if w < 10 or h < 10:
            return
        if self._active:
            self._bg_img = render_rounded_rect(w, h, 9, ACCENT_SOFT, None, 0.0, self._parent_bg)
            self.create_image(0, 0, image=self._bg_img, anchor="nw")
            # Crisp subtle left indicator pill
            self.create_rectangle(0, 10, 3, h - 10, fill=ACCENT, outline="")
            fg = ACCENT
            font_lbl = (FONT_UI, 9, "bold")
        elif self._hovered:
            self._bg_img = render_rounded_rect(w, h, 9, BG_SUBTLE, None, 0.0, self._parent_bg)
            self.create_image(0, 0, image=self._bg_img, anchor="nw")
            fg = TEXT_PRIMARY
            font_lbl = (FONT_UI, 9)
        else:
            fg = TEXT_SECONDARY
            font_lbl = (FONT_UI, 9)

        self.create_text(18, h * 0.5, text=self._icon, fill=fg, font=(FONT_UI, 10), anchor="center")
        self.create_text(36, h * 0.5, text=self._label, fill=fg, font=font_lbl, anchor="w")


class PillBadge(tk.Canvas):
    """Compact rounded status badge pill."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        fg: str = SUCCESS,
        bg: str = SUCCESS_SOFT,
        border: Optional[str] = SUCCESS_BORDER,
        parent_bg: str = BG_CANVAS,
        height: int = 24,
        pad_x: int = 10,
        font_size: int = 8,
        bold: bool = True,
    ):
        super().__init__(parent, height=height, width=80, bg=parent_bg, highlightthickness=0, bd=0)
        self._text = text
        self._fg = fg
        self._bg = bg
        self._border = border
        self._parent_bg = parent_bg
        self._height = height
        self._pad_x = pad_x
        self._font = (FONT_UI, font_size, "bold" if bold else "normal")
        self._img_ref: Optional[ImageTk.PhotoImage] = None
        self._redraw()

    def update_style(
        self,
        text: str,
        fg: Optional[str] = None,
        bg: Optional[str] = None,
        border: Optional[str] = None,
    ) -> None:
        self._text = text
        if fg is not None:
            self._fg = fg
        if bg is not None:
            self._bg = bg
        if border is not None:
            self._border = border
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        tmp = self.create_text(0, 0, text=self._text, font=self._font, anchor="nw")
        bb = self.bbox(tmp)
        self.delete(tmp)
        tw = (bb[2] - bb[0]) if bb else 40
        w = max(34, tw + self._pad_x * 2)
        self.configure(width=w)
        self._img_ref = render_rounded_rect(w, self._height, self._height // 2, self._bg, self._border, 1.0, self._parent_bg)
        self.create_image(0, 0, image=self._img_ref, anchor="nw")
        self.create_text(w * 0.5, self._height * 0.5, text=self._text, fill=self._fg, font=self._font)


class FilterChip(tk.Canvas):
    """Small clickable rounded filter pill chip (used in search categories & quick quantities)."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        height: int = 24,
        pad_x: int = 9,
        parent_bg: str = BG_CARD,
        font_size: int = 8,
    ):
        super().__init__(parent, height=height, width=40, bg=parent_bg, highlightthickness=0, bd=0, cursor="hand2")
        self._text = text
        self._cmd = command
        self._height = height
        self._pad_x = pad_x
        self._parent_bg = parent_bg
        self._font_size = font_size
        self._active = False
        self._hovered = False
        self._img_ref: Optional[ImageTk.PhotoImage] = None

        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", lambda _e: self._cmd())
        self._redraw()

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self._redraw()

    def _set_hover(self, h: bool) -> None:
        if h != self._hovered:
            self._hovered = h
            self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        fnt = (FONT_UI, self._font_size, "bold" if self._active else "normal")
        tmp = self.create_text(0, 0, text=self._text, font=fnt, anchor="nw")
        bb = self.bbox(tmp)
        self.delete(tmp)
        tw = (bb[2] - bb[0]) if bb else 24
        w = max(28, tw + self._pad_x * 2)
        self.configure(width=w)
        if self._active:
            fill, out, fg = ACCENT_SOFT, ACCENT_BORDER, ACCENT
        elif self._hovered:
            fill, out, fg = BG_HOVER, BORDER_STRONG, TEXT_PRIMARY
        else:
            fill, out, fg = BG_SUBTLE, None, TEXT_SECONDARY
        self._img_ref = render_rounded_rect(w, self._height, self._height // 2, fill, out, 1.0, self._parent_bg)
        self.create_image(0, 0, image=self._img_ref, anchor="nw")
        self.create_text(w * 0.5, self._height * 0.5, text=self._text, fill=fg, font=fnt)
