"""
overlay.py - Pixel-Aligned, Zero-Halo Per-Pixel Alpha Route Overlay for TC4 Research Table.

Uses Win32 UpdateLayeredWindow (ULW_ALPHA, 32-bit premultiplied BGRA DIB) rendered by Pillow:
- Zero chroma-key black halos, zero DPI font overflow, zero focus stealing, 100% click-through.
- Pixel-exact alignment using floating-point TableGeometry (handles 100%/125%/150% DPI scaling cleanly).
- Clean, non-cluttering visual layout:
  * Spanning-tree edges ONLY (glowing translucent cyan connectors underneath icons)
  * Subtle golden borders on root terminals (never obscuring icons)
  * Centered crisp aspect icons (~72% hex inner diameter) + circular step badge + compact dark-pill Chinese tag
  * Dynamically-sized translucent dark summary card (exact font-bbox measurement, never clips)
- Smart foreground visibility: auto-hides when Minecraft (and control panel) are not foreground,
  instantly restores on return, and stays hidden during F8 auto-execution.
"""

from __future__ import annotations

from collections import deque
import math
import os
import tkinter as tk
from typing import Dict, List, Optional, Set, Tuple

from PIL import Image, ImageDraw, ImageFont

from assets_manager import AssetsManager
from solver import HexCoord, SolvePlan
from vision import (
    GUI_WIDTH,
    HEX_SIZE,
    SQRT3,
    BoardScanResult,
    TableGeometry,
    hex_to_gui_center,
)
from win32_bridge import (
    LayeredOverlayWindow,
    get_client_rect_screen,
    get_foreground_window,
    get_root_hwnd,
    is_window_valid,
)

_FONT_CANDIDATES_BOLD = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)
_FONT_CANDIDATES_REG = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
)

_FONT_CACHE: Dict[Tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}


def _load_ui_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    sz = max(9, int(round(size_px)))
    key = (bold, sz)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    paths = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG
    for fp in paths:
        if os.path.isfile(fp):
            try:
                fnt = ImageFont.truetype(fp, sz)
                _FONT_CACHE[key] = fnt
                return fnt
            except Exception:
                continue
    try:
        fnt = ImageFont.load_default(size=sz)
    except TypeError:
        fnt = ImageFont.load_default()
    _FONT_CACHE[key] = fnt
    return fnt


def _hex_polygon_xy(cx: float, cy: float, radius: float) -> List[Tuple[float, float]]:
    """Flat-topped hexagon vertices matching TC4 hex1.png orientation."""
    return [
        (cx + radius * math.cos(math.radians(60.0 * i)), cy + radius * math.sin(math.radians(60.0 * i)))
        for i in range(6)
    ]


def _draw_polygon_outline(
    draw: ImageDraw.ImageDraw,
    pts: List[Tuple[float, float]],
    color: Tuple[int, int, int, int],
    width: int,
) -> None:
    """Draw a clean closed polygon outline with crisp joins."""
    if len(pts) < 3:
        return
    closed = pts + [pts[0]]
    draw.line(closed, fill=color, width=max(1, width), joint="curve")


def _draw_centered_text(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: Tuple[int, int, int, int],
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = cx - tw * 0.5 - bbox[0]
    ty = cy - th * 0.5 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=fill)


def _aspects_compatible(tag1: str, tag2: str, assets: AssetsManager) -> bool:
    if not tag1 or not tag2 or tag1 == tag2:
        return False
    ad1 = assets.aspects.get(tag1)
    ad2 = assets.aspects.get(tag2)
    if ad1 and ad1.components and tag2 in ad1.components:
        return True
    if ad2 and ad2.components and tag1 in ad2.components:
        return True
    return False


def _compute_spanning_tree_edges(
    plan: SolvePlan,
    board: BoardScanResult,
    assets: AssetsManager,
) -> List[Tuple[HexCoord, HexCoord]]:
    """
    Extract ONLY actual spanning-tree edges over `plan.total_tree` (BFS from roots along
    compatible adjacent hexes), avoiding cluttered accidental cross-edges.
    """
    tree = plan.total_tree
    if not tree:
        return []

    dirs = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, -1), (-1, 1))
    visited: Set[HexCoord] = set()
    edges: List[Tuple[HexCoord, HexCoord]] = []

    # Prioritize starting from root terminals first so edges flow naturally out of roots
    seeds: List[HexCoord] = [h for h in board.roots if h in tree]
    for h in tree:
        if h not in seeds:
            seeds.append(h)

    for seed in seeds:
        if seed in visited:
            continue
        visited.add(seed)
        q_bfs: deque[HexCoord] = deque([seed])
        while q_bfs:
            u = q_bfs.popleft()
            utag = tree[u]
            uq, ur = u
            for dq, dr in dirs:
                v = (uq + dq, ur + dr)
                if v in visited or v not in tree:
                    continue
                if _aspects_compatible(utag, tree[v], assets):
                    visited.add(v)
                    edges.append((u, v))
                    q_bfs.append(v)
    return edges


def render_plan_overlay_image(
    geom: TableGeometry,
    board: BoardScanResult,
    plan: SolvePlan,
    assets: AssetsManager,
) -> Image.Image:
    """
    Render the complete per-pixel true-alpha RGBA overlay image for the solved research plan,
    sized strictly to (geom.client_width, geom.client_height) with transparent (0,0,0,0) background.
    """
    w = max(1, int(geom.client_width))
    h = max(1, int(geom.client_height))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    s = float(0.5 * (geom.scale_x + geom.scale_y))
    hex_r = HEX_SIZE * s * 0.90
    inner_diam = HEX_SIZE * SQRT3 * s
    # Keep icons strictly within ~72% of hex inner diameter so they NEVER spill into adjacent hexes
    icon_px = max(12, int(round(inner_diam * 0.72)))
    border_w = max(2, int(round(s * 0.95)))

    font_step = _load_ui_font(max(9, int(round(4.1 * s))), bold=True)
    font_tag = _load_ui_font(max(9, int(round(3.6 * s))), bold=True)

    # -------------------------------------------------------------------------
    # 1. Spanning-tree connectors ONLY (rendered underneath hex icons)
    # -------------------------------------------------------------------------
    if plan.success and plan.total_tree:
        edges = _compute_spanning_tree_edges(plan, board, assets)
        glow_w = max(4, int(round(s * 2.4)))
        core_w = max(2, int(round(s * 1.0)))
        for u, v in edges:
            c1x, c1y = geom.gui_to_client(*hex_to_gui_center(*u))
            c2x, c2y = geom.gui_to_client(*hex_to_gui_center(*v))
            draw.line([(c1x, c1y), (c2x, c2y)], fill=(56, 189, 248, 72), width=glow_w)
            draw.line([(c1x, c1y), (c2x, c2y)], fill=(125, 211, 252, 210), width=core_w)

    # -------------------------------------------------------------------------
    # 2. Subtle golden hex borders on root terminals (never covering root icon)
    # -------------------------------------------------------------------------
    for (q, r), tag in board.roots.items():
        cx, cy = geom.gui_to_client(*hex_to_gui_center(q, r))
        pts = _hex_polygon_xy(cx, cy, hex_r)
        if tag == "_unknown":
            _draw_polygon_outline(draw, pts, (239, 68, 68, 235), border_w + 1)
        else:
            _draw_polygon_outline(draw, pts, (251, 191, 36, 225), border_w)

    for (q, r) in board.unknown_roots:
        cx, cy = geom.gui_to_client(*hex_to_gui_center(q, r))
        pts = _hex_polygon_xy(cx, cy, hex_r)
        _draw_polygon_outline(draw, pts, (239, 68, 68, 240), border_w + 1)

    # -------------------------------------------------------------------------
    # 3. Erasure markers (red X on conflicting type=2 hexes)
    # -------------------------------------------------------------------------
    for q, r in plan.erasures:
        cx, cy = geom.gui_to_client(*hex_to_gui_center(q, r))
        pts = _hex_polygon_xy(cx, cy, hex_r * 0.94)
        draw.polygon(pts, fill=(127, 29, 29, 75))
        _draw_polygon_outline(draw, pts, (244, 63, 94, 230), border_w)
        d = hex_r * 0.42
        xw = max(2, int(round(s * 1.1)))
        draw.line([(cx - d, cy - d), (cx + d, cy + d)], fill=(251, 113, 133, 235), width=xw)
        draw.line([(cx + d, cy - d), (cx - d, cy + d)], fill=(251, 113, 133, 235), width=xw)

    # -------------------------------------------------------------------------
    # 4. Planned placements: centered icon + step badge + compact dark-pill Chinese tag
    # -------------------------------------------------------------------------
    for step_idx, (q, r, tag) in enumerate(plan.placements, 1):
        cx, cy = geom.gui_to_client(*hex_to_gui_center(q, r))
        ad = assets.aspects.get(tag)
        accent_rgb = ad.color_rgb if ad else (34, 211, 238)

        pts = _hex_polygon_xy(cx, cy, hex_r * 0.92)
        draw.polygon(pts, fill=(15, 23, 42, 78))
        _draw_polygon_outline(draw, pts, (*accent_rgb, 215), border_w)

        # Crisp centered aspect icon (<= 72% inner hex diameter)
        tpl = assets.templates.get(tag)
        if tpl is not None:
            src_im = tpl.tinted_rgba_32 if tpl.tinted_rgba_32.size == (32, 32) else tpl.tinted_rgba_16
            im = src_im.resize((icon_px, icon_px), Image.Resampling.LANCZOS)
            ix = int(round(cx - icon_px * 0.5))
            iy = int(round(cy - icon_px * 0.5 - s * 0.8))
            if 0 <= ix < w and 0 <= iy < h:
                canvas.alpha_composite(im, dest=(ix, iy))

        # Compact dark-pill Chinese label positioned neatly at lower edge of hex
        short_lbl = (ad.short_cn[:3] if ad else tag[:4]).strip()
        if short_lbl:
            tb = draw.textbbox((0, 0), short_lbl, font=font_tag)
            tw = tb[2] - tb[0]
            th = tb[3] - tb[1]
            pad_x = max(3, int(round(s * 1.1)))
            pad_y = max(1, int(round(s * 0.45)))
            # Keep pill strictly narrower than the hex to prevent neighbor overlap
            max_pill_w = hex_r * 1.65
            if tw + pad_x * 2 > max_pill_w and len(short_lbl) > 2:
                short_lbl = short_lbl[:2]
                tb = draw.textbbox((0, 0), short_lbl, font=font_tag)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
            pill_cy = cy + hex_r * 0.56
            px0 = cx - tw * 0.5 - pad_x
            py0 = pill_cy - th * 0.5 - pad_y
            px1 = cx + tw * 0.5 + pad_x
            py1 = pill_cy + th * 0.5 + pad_y
            draw.rounded_rectangle(
                [px0, py0, px1, py1],
                radius=max(3, int(round(s * 1.4))),
                fill=(15, 23, 42, 205),
                outline=(56, 189, 248, 120),
                width=1,
            )
            _draw_centered_text(draw, cx, pill_cy, short_lbl, font_tag, (248, 250, 252, 245))

        # Small circular step-order badge at top-right corner of the hex
        bx = cx + hex_r * 0.56
        by = cy - hex_r * 0.54
        br = max(6.5, s * 3.1)
        draw.ellipse(
            [bx - br, by - br, bx + br, by + br],
            fill=(15, 23, 42, 230),
            outline=(56, 189, 248, 245),
            width=max(1, int(round(s * 0.55))),
        )
        _draw_centered_text(draw, bx, by, str(step_idx), font_step, (255, 255, 255, 255))

    # -------------------------------------------------------------------------
    # 5. Dynamically-sized translucent dark summary card (exact font measurement)
    # -------------------------------------------------------------------------
    _draw_summary_card(draw, geom, board, plan, assets)
    return canvas


def _draw_summary_card(
    draw: ImageDraw.ImageDraw,
    geom: TableGeometry,
    board: BoardScanResult,
    plan: SolvePlan,
    assets: AssetsManager,
) -> None:
    s = float(0.5 * (geom.scale_x + geom.scale_y))
    title_px = max(13, min(20, int(round(6.0 * s))))
    body_px = max(11, min(17, int(round(5.0 * s))))
    font_title = _load_ui_font(title_px, bold=True)
    font_body = _load_ui_font(body_px, bold=False)

    lines: List[Tuple[str, Tuple[int, int, int, int], bool]] = []
    lines.append(("TC4 研究指引 · by amer", (37, 99, 235, 255), True))
    if plan.success:
        lines.append((f"算法: {plan.algorithm}", (71, 85, 105, 255), False))
        lines.append((f"待放置: {len(plan.placements)} 格  |  清除: {len(plan.erasures)} 格", (21, 128, 61, 255), False))
    else:
        msg_short = plan.message if len(plan.message) <= 34 else plan.message[:33] + "…"
        lines.append((f"求解失败: {msg_short}", (220, 38, 38, 255), False))

    if plan.craft_steps:
        lines.append(("── 需合成复合要素 ──", (180, 83, 9, 255), False))
        for b in plan.craft_steps[:8]:
            c1 = assets.aspects[b.comp1].short_cn if b.comp1 in assets.aspects else b.comp1
            c2 = assets.aspects[b.comp2].short_cn if b.comp2 in assets.aspects else b.comp2
            cr = assets.aspects[b.result].short_cn if b.result in assets.aspects else b.result
            lines.append((f"  {c1} + {c2} → {cr} ×{b.count}", (30, 41, 59, 255), False))
        if len(plan.craft_steps) > 8:
            lines.append((f"  … 等共 {len(plan.craft_steps)} 项合成", (71, 85, 105, 250), False))

    if plan.missing_primals:
        mp_txt = ", ".join(
            f"{assets.aspects[t].short_cn if t in assets.aspects else t}×{c}"
            for t, c in plan.missing_primals.items()
        )
        lines.append((f"⚠ 缺少原初要素: {mp_txt}", (220, 38, 38, 255), False))

    if board.low_confidence_cells:
        lines.append((f"⚠ {len(board.low_confidence_cells)} 格置信度偏低，可点修正", (194, 65, 12, 255), False))

    lines.append(("F8 自动解题  |  F9/ESC 清除", (100, 116, 139, 250), False))

    # Measure every line dynamically so text NEVER clips at any DPI or font
    pad_x = 14
    pad_y = 11
    line_gap = 6
    measured: List[Tuple[str, Tuple[int, int, int, int], ImageFont.FreeTypeFont | ImageFont.ImageFont, int, int, int]] = []
    max_w = 0
    total_h = 0
    for text, color, is_title in lines:
        fnt = font_title if is_title else font_body
        bb = draw.textbbox((0, 0), text, font=fnt)
        lw = bb[2] - bb[0]
        lh = bb[3] - bb[1]
        max_w = max(max_w, lw)
        measured.append((text, color, fnt, lh, bb[0], bb[1]))
        total_h += lh + line_gap
    if measured:
        total_h -= line_gap

    card_w = max_w + pad_x * 2
    card_h = total_h + pad_y * 2

    # Position card neatly right beside the Research Table, else left side, else top-left corner
    table_right, table_top = geom.gui_to_client(GUI_WIDTH + 6, 4)
    table_left, _ = geom.gui_to_client(-6, 4)
    if table_right + card_w + 10 <= geom.client_width:
        x0 = int(round(table_right))
        y0 = max(8, min(geom.client_height - card_h - 8, int(round(table_top))))
    elif table_left - card_w - 10 >= 0:
        x0 = int(round(table_left - card_w))
        y0 = max(8, min(geom.client_height - card_h - 8, int(round(table_top))))
    else:
        x0 = 10
        y0 = 10

    x0 = max(4, min(max(4, geom.client_width - card_w - 4), x0))
    y0 = max(4, min(max(4, geom.client_height - card_h - 4), y0))

    draw.rounded_rectangle(
        [x0, y0, x0 + card_w, y0 + card_h],
        radius=10,
        fill=(252, 253, 255, 236),
        outline=(203, 213, 225, 245),
        width=2,
    )

    cur_y = y0 + pad_y
    for text, color, fnt, lh, bx0, by0 in measured:
        draw.text((x0 + pad_x - bx0, cur_y - by0), text, font=fnt, fill=color)
        cur_y += lh + line_gap


class ResearchOverlay:
    """
    Click-through true-alpha Win32 layered overlay aligned pixel-for-pixel with Minecraft client area.
    Automatically hides when Minecraft (and our control panel) lose foreground focus.
    """

    def __init__(self, parent: tk.Misc):
        self.parent = parent
        self._layered = LayeredOverlayWindow("TC4 Research Overlay")
        self._track_job: Optional[str] = None
        self._tracked_hwnd: Optional[int] = None
        self._app_hwnd: int = 0
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._active: bool = False

    @property
    def is_visible(self) -> bool:
        return self._active and self._layered.is_created

    def _resolve_app_hwnd(self) -> int:
        if self._app_hwnd:
            return self._app_hwnd
        try:
            self._app_hwnd = get_root_hwnd(int(self.parent.winfo_id()))
        except Exception:
            self._app_hwnd = 0
        return self._app_hwnd

    def clear(self) -> None:
        self._active = False
        if self._track_job is not None:
            try:
                self.parent.after_cancel(self._track_job)
            except Exception:
                pass
            self._track_job = None
        self._tracked_hwnd = None
        self._last_rect = None
        self._layered.destroy()

    def hide(self) -> None:
        if self._layered.is_created:
            self._layered.hide()

    def show_plan(
        self,
        hwnd: Optional[int],
        geom: TableGeometry,
        board: BoardScanResult,
        plan: SolvePlan,
        assets: AssetsManager,
    ) -> None:
        """Render and display the per-pixel alpha overlay for the current solved plan."""
        self.clear()

        rgba_img = render_plan_overlay_image(geom, board, plan, assets)
        self._tracked_hwnd = hwnd
        self._last_rect = (geom.client_left, geom.client_top, geom.client_width, geom.client_height)
        self._active = True

        # Only show immediately if target window is valid (or no hwnd in preview tests)
        should_show = True
        if hwnd:
            fg = get_foreground_window()
            app_hwnd = self._resolve_app_hwnd()
            should_show = (fg == hwnd) or (bool(app_hwnd) and get_root_hwnd(fg) == app_hwnd)

        self._layered.update_image(rgba_img, geom.client_left, geom.client_top, show=should_show)
        if not should_show:
            self._layered.hide()

        if hwnd:
            self._schedule_window_tracking()

    def _schedule_window_tracking(self) -> None:
        if not self._active or not self._tracked_hwnd:
            return
        if not is_window_valid(self._tracked_hwnd):
            self.clear()
            return

        rect = get_client_rect_screen(self._tracked_hwnd)
        if rect and self._last_rect and rect != self._last_rect:
            left, top, w, h = rect
            if (w, h) != self._last_rect[2:]:
                # Client area resized — geometry changed, clear stale overlay cleanly
                self.clear()
                return
            self._last_rect = rect
            self._layered.move(left, top)

        fg = get_foreground_window()
        app_hwnd = self._resolve_app_hwnd()
        fg_is_allowed = (fg == self._tracked_hwnd) or (bool(app_hwnd) and get_root_hwnd(fg) == app_hwnd)
        if fg_is_allowed:
            if not self._layered.is_visible:
                self._layered.show()
        else:
            if self._layered.is_visible:
                self._layered.hide()

        self._track_job = self.parent.after(180, self._schedule_window_tracking)
