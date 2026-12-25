"""
app.py - Modern Minimalist Pure-White Desktop UI for TC4 研究助手 v1.2 (by amer).

Free software statement:
  本工具由作者 amer 独立制作，完全免费，严禁倒卖。

Architecture:
- Left Navigation Rail (工作台 / 定向合成 / 设置 / 关于与声明) + persistent free badge.
- Dedicated「定向合成」tab with prominent search bar (supports Chinese, English, Tag, and ingredient
  matching!), category filter chips, scrollable tinted icon grid, quick qty chips, and live primal preview.
- Anti-aliased Pillow-rendered rounded cards, pill buttons, segmented controls, and pill toggle switches.
- Pure external, zero-mod, zero extra dependencies.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageTk

from assets_manager import AssetsManager, get_resource_dir, get_writable_data_dir
from automator import DEFAULT_SPEED_PRESET, PaletteState, ResearchAutomator, SPEED_PRESETS
from overlay import ResearchOverlay
from solver import AspectGraph, SolvePlan, UniversalResearchSolver
from ui_widgets import (
    ACCENT,
    ACCENT_BORDER,
    ACCENT_SOFT,
    ACCENT_SOFT_HOVER,
    BG_CANVAS,
    BG_CARD,
    BG_SIDEBAR,
    BG_SUBTLE,
    BORDER,
    BORDER_STRONG,
    DANGER,
    DANGER_BORDER,
    DANGER_SOFT,
    DIVIDER,
    FONT_MONO,
    FONT_UI,
    SUCCESS,
    SUCCESS_BORDER,
    SUCCESS_SOFT,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARNING,
    WARNING_BORDER,
    WARNING_SOFT,
    FilterChip,
    NavItem,
    PillBadge,
    RoundedButton,
    RoundedCard,
    SearchBar,
    SegmentedControl,
    ToggleSwitch,
    render_rounded_rect,
)
from vision import (
    ALL_CANDIDATE_HEXES,
    SAFE_IDLE_GUI_POS,
    BoardScanResult,
    HexCellScan,
    TableGeometry,
    locate_research_table,
    scan_board,
)
from win32_bridge import (
    VK_ESCAPE,
    VK_F7,
    VK_F8,
    VK_F9,
    AbortController,
    AutomationAborted,
    GlobalHotkeyPoller,
    HighPrecisionTimer,
    WindowInfo,
    bring_to_front,
    capture_client,
    capture_table_region,
    init_dpi_awareness,
    is_foreground,
    is_window_valid,
    list_windows,
    move_smooth,
    precise_sleep,
)

init_dpi_awareness()

APP_NAME = "TC4 研究助手"
APP_AUTHOR = "amer"
APP_VERSION = "v1.2"
FREE_NOTICE_SHORT = "完全免费 · 作者: amer"
FREE_NOTICE_FULL = (
    "本工具由作者 amer 独立制作并完全免费发布，"
    "不包含任何收费、卡密、会员、广告或隐藏付费解锁功能。\n"
    "如你在任何渠道付费购买了本软件，说明遭遇了倒卖行为，请谨防受骗。"
)

DATA_DIR = get_writable_data_dir()
RESOURCE_DIR = get_resource_dir()
BASE_DIR = DATA_DIR
CONFIG_PATH = DATA_DIR / "config.json"


# =============================================================================
# Config, Search & Helper Utilities
# =============================================================================

def _default_config() -> Dict[str, object]:
    return {
        "thaumcraft_jar": "",
        "mods_dir": "",
        "gui_scale": "自动",
        "speed_preset": DEFAULT_SPEED_PRESET,
        "auto_synthesize": True,
        "prefer_owned": True,
        "clear_conflicting_placed": True,
        "fast_preview": True,
        "reuse_palette_cache": True,
    }


def load_config() -> Dict[str, object]:
    cfg = _default_config()
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_config(cfg: Dict[str, object]) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _truncate_text(text: str, max_len: int = 36) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _truncate_path(path_str: str, max_len: int = 44) -> str:
    if len(path_str) <= max_len:
        return path_str
    return path_str[:16] + "…" + path_str[-(max_len - 17):]


def _truncate_display_width(text: str, max_cols: int = 46) -> str:
    cols = 0
    for i, ch in enumerate(text):
        w = 2 if ord(ch) > 127 else 1
        if cols + w > max_cols:
            return text[:i] + "…"
        cols += w
    return text


def _apply_window_icon(win: tk.Misc) -> None:
    ico = RESOURCE_DIR / "assets" / "app_icon.ico"
    if ico.is_file():
        try:
            win.iconbitmap(default=str(ico))  # type: ignore[attr-defined]
        except Exception:
            pass


def _load_brand_icon(size: int) -> Optional[ImageTk.PhotoImage]:
    for name in ("app_icon.png", "app_icon.ico"):
        p = RESOURCE_DIR / "assets" / name
        if p.is_file():
            try:
                im = Image.open(p).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(im)
            except Exception:
                continue
    return None


def filter_craftable_aspects(
    tags: Sequence[str],
    assets: AssetsManager,
    graph: AspectGraph,
    query: str = "",
    category: str = "all",
) -> List[str]:
    """
    Filter craftable compound aspects by category chip and live search query.
    Matches aspect tag, Chinese name, English name, AND ingredient tags/names (e.g. searching '火'
    returns every aspect directly crafted from Ignis!).
    """
    q = query.strip().lower()
    q_raw = query.strip()
    out: List[str] = []
    for tag in tags:
        ad = assets.aspects.get(tag)
        if ad is None:
            continue
        tier = graph.tiers.get(tag, 99)
        if category == "tier1" and tier != 1:
            continue
        elif category == "mid" and not (2 <= tier <= 3):
            continue
        elif category == "high" and tier < 4:
            continue
        elif category == "addon" and ad.source == "vanilla":
            continue

        if q:
            hit = (
                q in tag.lower()
                or q_raw in ad.cn_name
                or q_raw in ad.short_cn
                or q in ad.en_name.lower()
            )
            if not hit:
                comps = graph.components.get(tag)
                if comps:
                    for c_tag in comps:
                        cad = assets.aspects.get(c_tag)
                        if q in c_tag.lower() or (
                            cad is not None
                            and (q_raw in cad.cn_name or q_raw in cad.short_cn or q in cad.en_name.lower())
                        ):
                            hit = True
                            break
            if not hit:
                continue
        out.append(tag)
    return out


# =============================================================================
# Interactive Hex Board Inspector Pop-up (Clean Light Theme)
# =============================================================================

class BoardInspectorDialog(tk.Toplevel):
    """Interactive visual hex board editor allowing users to inspect & override any cell."""

    def __init__(
        self,
        parent: tk.Misc,
        board: BoardScanResult,
        assets: AssetsManager,
        on_resolve_overlay: Callable[[BoardScanResult], None],
        on_auto_execute: Callable[[BoardScanResult], None],
    ):
        super().__init__(parent)
        self.title(f"核对 / 修正识别结果 · {APP_NAME} (by {APP_AUTHOR})")
        self.geometry("780x550")
        self.resizable(False, False)
        self.configure(bg=BG_CANVAS)
        self.transient(parent)
        _apply_window_icon(self)

        self.assets = assets
        self.on_resolve_overlay = on_resolve_overlay
        self.on_auto_execute = on_auto_execute
        self.cells: Dict[Tuple[int, int], HexCellScan] = {
            k: HexCellScan(
                q=v.q,
                r=v.r,
                cell_type=v.cell_type,
                aspect_tag=v.aspect_tag,
                confidence=v.confidence,
                is_monochrome=v.is_monochrome,
                candidates=list(v.candidates),
            )
            for k, v in board.cells.items()
        }
        self.selected_hex: Tuple[int, int] = next(iter(board.roots.keys()), (0, 0))
        self._photo_refs: List[ImageTk.PhotoImage] = []
        self._hex_centers: Dict[Tuple[int, int], Tuple[float, float]] = {}

        self._build_ui()
        self._redraw_board()
        self._load_selected_cell_to_editor()

    def _build_ui(self) -> None:
        main = tk.Frame(self, bg=BG_CANVAS)
        main.pack(fill="both", expand=True, padx=16, pady=14)

        left_card = RoundedCard(main, pad_x=10, pad_y=10, parent_bg=BG_CANVAS)
        left_card.pack(side="left", fill="both", expand=False)
        left_card.configure(width=456)

        self.canvas = tk.Canvas(left_card.body, width=436, height=456, bg="#F8FAFC", highlightthickness=0)
        self.canvas.pack(pady=(0, 6))
        self.canvas.bind("<Button-1>", self._on_canvas_click)

        tk.Label(
            left_card.body,
            text="琥珀框=根节点   蓝框=已放要素   浅米=空格   浅灰=洞   橙虚线=低置信度",
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=(FONT_UI, 8),
        ).pack(fill="x")

        right_card = RoundedCard(main, pad_x=14, pad_y=14, parent_bg=BG_CANVAS)
        right_card.pack(side="right", fill="both", expand=True, padx=(12, 0))
        inner = right_card.body

        self.lbl_coord = tk.Label(inner, text="选中格子: (0, 0)", bg=BG_CARD, fg=ACCENT, font=(FONT_UI, 11, "bold"), anchor="w")
        self.lbl_coord.pack(fill="x")

        self.lbl_conf = tk.Label(inner, text="状态: -", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 8), anchor="w")
        self.lbl_conf.pack(fill="x", pady=(2, 10))

        tk.Label(inner, text="格子类型", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x")
        self.var_type = tk.StringVar(value="empty")
        seg_type = SegmentedControl(
            inner,
            [("无格", "hole"), ("空格", "empty"), ("根", "root"), ("已放", "placed")],
            self.var_type,
            command=self._apply_current_edit,
            height=30,
            width=220,
            parent_bg=BG_CARD,
        )
        seg_type.pack(fill="x", pady=(4, 12))

        tk.Label(inner, text="识别候选（点击快选）", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x")
        self.cand_btn_container = tk.Frame(inner, bg=BG_CARD)
        self.cand_btn_container.pack(fill="x", pady=(4, 10))

        tk.Label(inner, text="搜索全部要素", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x")
        self.var_search = tk.StringVar()
        self.var_search.trace_add("write", lambda *_: self._refresh_aspect_list())
        SearchBar(inner, self.var_search, placeholder="中英文 / Tag 搜索", height=32, parent_bg=BG_CARD).pack(fill="x", pady=(4, 6))

        list_wrap = tk.Frame(inner, bg=BG_CARD, highlightbackground=BORDER, highlightthickness=1)
        list_wrap.pack(fill="both", expand=True, pady=(0, 12))

        sb = tk.Scrollbar(list_wrap)
        sb.pack(side="right", fill="y")
        self.listbox = tk.Listbox(
            list_wrap,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            selectbackground=ACCENT_SOFT,
            selectforeground=ACCENT,
            relief="flat",
            highlightthickness=0,
            yscrollcommand=sb.set,
            exportselection=False,
            font=(FONT_UI, 9),
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.config(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self._on_listbox_select)
        self._filtered_tags: List[str] = []
        self._refresh_aspect_list()

        btn_bar = tk.Frame(inner, bg=BG_CARD)
        btn_bar.pack(fill="x")

        RoundedButton(
            btn_bar, "更新浮层", self._handle_resolve_overlay, variant="soft", height=34, bold=True, parent_bg=BG_CARD
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))

        RoundedButton(
            btn_bar, "修正并执行", self._handle_auto_execute, variant="primary", height=34, bold=True, parent_bg=BG_CARD
        ).pack(side="left", fill="x", expand=True)

    def _refresh_aspect_list(self) -> None:
        q = self.var_search.get().strip().lower()
        self.listbox.delete(0, "end")
        self._filtered_tags.clear()
        for tag in sorted(self.assets.aspects.keys()):
            ad = self.assets.aspects[tag]
            label = f"{ad.short_cn} ({tag})"
            if not q or q in tag.lower() or q in ad.cn_name.lower() or q in ad.en_name.lower():
                self._filtered_tags.append(tag)
                self.listbox.insert("end", label)

    def _redraw_board(self) -> None:
        self.canvas.delete("all")
        self._photo_refs.clear()
        self._hex_centers.clear()

        cx0, cy0 = 218.0, 228.0
        size = 26.2
        sqrt3 = math.sqrt(3.0)

        for q, r in ALL_CANDIDATE_HEXES:
            cx = cx0 + size * 1.5 * q
            cy = cy0 + size * sqrt3 * (r + q * 0.5)
            self._hex_centers[(q, r)] = (cx, cy)

            cell = self.cells.get((q, r), HexCellScan(q=q, r=r, cell_type="hole"))
            pts = []
            for i in range(6):
                ang = math.radians(60.0 * i)
                pts.extend((cx + (size - 1.5) * math.cos(ang), cy + (size - 1.5) * math.sin(ang)))

            if cell.cell_type == "hole":
                fill, outline, width = "#E2E8F0", "#CBD5E1", 1
            elif cell.cell_type == "empty":
                fill, outline, width = "#FEF9EB", "#E7D5B0", 1
            elif cell.cell_type == "root":
                fill, outline, width = "#FFFBEB", "#D97706", 2
            else:
                fill, outline, width = "#EFF6FF", "#2563EB", 2

            if (q, r) == self.selected_hex:
                outline = TEXT_PRIMARY
                width = 3

            self.canvas.create_polygon(pts, fill=fill, outline=outline, width=width)

            if cell.cell_type in ("root", "placed") and cell.aspect_tag:
                tpl = self.assets.templates.get(cell.aspect_tag)
                if tpl is not None:
                    im = tpl.tinted_rgba_16.resize((22, 22), Image.Resampling.NEAREST)
                    ph = ImageTk.PhotoImage(im)
                    self._photo_refs.append(ph)
                    self.canvas.create_image(cx, cy - 3, image=ph)
                ad = self.assets.aspects.get(cell.aspect_tag)
                short = ad.short_cn[:3] if ad else cell.aspect_tag[:4]
                self.canvas.create_text(cx, cy + 12, text=short, fill=TEXT_PRIMARY, font=(FONT_UI, 7, "bold"))

            if cell.cell_type in ("root", "placed") and cell.confidence < 0.60:
                self.canvas.create_polygon(pts, fill="", outline="#EA580C", width=2, dash=(3, 2))

    def _on_canvas_click(self, event: tk.Event) -> None:
        best_hex = None
        best_dist = 1e9
        for h, (cx, cy) in self._hex_centers.items():
            d = math.hypot(event.x - cx, event.y - cy)
            if d < best_dist:
                best_dist = d
                best_hex = h
        if best_hex is not None and best_dist <= 27.0:
            self.selected_hex = best_hex
            self._redraw_board()
            self._load_selected_cell_to_editor()

    def _load_selected_cell_to_editor(self) -> None:
        cell = self.cells.get(self.selected_hex, HexCellScan(q=self.selected_hex[0], r=self.selected_hex[1], cell_type="hole"))
        self.lbl_coord.config(text=f"选中格子: ({cell.q}, {cell.r})")
        tag_txt = cell.aspect_tag or "无"
        if cell.aspect_tag and cell.aspect_tag in self.assets.aspects:
            tag_txt = self.assets.aspects[cell.aspect_tag].display_name
        self.lbl_conf.config(text=f"类型: {cell.cell_type} · 要素: {tag_txt} · 置信度: {cell.confidence * 100:.0f}%")
        self.var_type.set(cell.cell_type)

        for w in self.cand_btn_container.winfo_children():
            w.destroy()
        if cell.candidates:
            for tag, _score in cell.candidates[:3]:
                ad = self.assets.aspects.get(tag)
                lbl = f"{ad.short_cn}" if ad else tag
                RoundedButton(
                    self.cand_btn_container,
                    lbl,
                    lambda t=tag: self._quick_set_aspect(t),
                    variant="subtle",
                    height=26,
                    width=58,
                    radius=13,
                    font_size=8,
                    parent_bg=BG_CARD,
                ).pack(side="left", padx=(0, 5))
        else:
            tk.Label(self.cand_btn_container, text="（空格 / 无格暂无候选）", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(anchor="w")

    def _quick_set_aspect(self, tag: str) -> None:
        cell = self.cells[self.selected_hex]
        if cell.cell_type not in ("root", "placed"):
            cell.cell_type = "root"
            self.var_type.set("root")
        cell.aspect_tag = tag
        cell.confidence = 1.0
        self._redraw_board()
        self._load_selected_cell_to_editor()

    def _apply_current_edit(self) -> None:
        cell = self.cells[self.selected_hex]
        new_type = self.var_type.get()
        cell.cell_type = new_type
        if new_type in ("hole", "empty"):
            cell.aspect_tag = None
        elif not cell.aspect_tag:
            cell.aspect_tag = "aer"
        cell.confidence = 1.0
        self._redraw_board()
        self._load_selected_cell_to_editor()

    def _on_listbox_select(self, _event: tk.Event) -> None:
        sel = self.listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        if 0 <= idx < len(self._filtered_tags):
            self._quick_set_aspect(self._filtered_tags[idx])

    def _build_corrected_board(self) -> BoardScanResult:
        valid_hexes = []
        roots: Dict[Tuple[int, int], str] = {}
        placed: Dict[Tuple[int, int], str] = {}
        unknown_roots: List[Tuple[int, int]] = []
        for h, c in self.cells.items():
            if c.cell_type != "hole":
                valid_hexes.append(h)
            if c.cell_type == "root" and c.aspect_tag:
                if c.aspect_tag == "_unknown":
                    unknown_roots.append(h)
                else:
                    roots[h] = c.aspect_tag
            elif c.cell_type == "placed" and c.aspect_tag:
                placed[h] = c.aspect_tag
        radius = max(((abs(q) + abs(r) + abs(q + r)) // 2 for q, r in valid_hexes), default=2)
        return BoardScanResult(
            cells=dict(self.cells),
            valid_hexes=valid_hexes,
            roots=roots,
            placed=placed,
            unknown_roots=unknown_roots,
            low_confidence_cells=[],
            estimated_radius=radius,
        )

    def _handle_resolve_overlay(self) -> None:
        self.on_resolve_overlay(self._build_corrected_board())

    def _handle_auto_execute(self) -> None:
        corrected = self._build_corrected_board()
        self.destroy()
        self.on_auto_execute(corrected)


# =============================================================================
# Main Application (Modern Left-Rail Navigation + Minimalist Pure-White Design)
# =============================================================================

_PAGE_META: Dict[str, Tuple[str, str]] = {
    "dashboard": ("工作台", "纯外部、零侵入的神秘时代4研究台自动解题工具"),
    "synth": ("定向合成", "搜索并选择目标要素，支持指定数量自动递归合成（无需放置笔记）"),
    "settings": ("设置", "配置目标窗口、附属模组目录、执行速度与自动化偏好"),
    "about": ("关于与声明", "完全免费发布 · 请勿轻信任何倒卖或付费渠道"),
}


class TC4ExternalApp:
    """Modern minimalist white desktop app coordinating assets, vision, solver, overlay, and automator."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION} · 作者: {APP_AUTHOR} · 完全免费")
        self.root.geometry("940x688")
        self.root.minsize(880, 640)
        self.root.configure(bg=BG_CANVAS)
        _apply_window_icon(self.root)

        self.cfg = load_config()
        self.assets = AssetsManager(base_dir=str(DATA_DIR), resource_dir=str(RESOURCE_DIR))
        self.overlay = ResearchOverlay(self.root)
        self._aspect_graph: Optional[AspectGraph] = None
        self._brand_icon_28 = _load_brand_icon(28)
        self._brand_icon_46 = _load_brand_icon(46)

        self._synth_tags_all: List[str] = []
        self._synth_filtered_tags: List[str] = []
        self._synth_icon_cache_24: Dict[str, ImageTk.PhotoImage] = {}
        self._synth_icon_cache_30: Dict[str, ImageTk.PhotoImage] = {}
        self._synth_tile_widgets: Dict[str, Tuple[tk.Frame, List[tk.Widget]]] = {}
        self._selected_synth_tag: str = "lux"
        self._synth_category: str = "all"
        self._synth_wheel_active = False

        self.windows: List[WindowInfo] = []
        self.selected_hwnd: Optional[int] = None
        self.last_geom: Optional[TableGeometry] = None
        self.last_board: Optional[BoardScanResult] = None
        self.last_palette: Optional[PaletteState] = None
        self.cached_palette: Optional[PaletteState] = None
        self.last_plan: Optional[SolvePlan] = None

        self._worker_lock = threading.Lock()
        self._worker_running = False
        self._cancel_event = threading.Event()
        self._active_abort: Optional[AbortController] = None

        self._hotkey_poller = GlobalHotkeyPoller({
            VK_F7: "F7",
            VK_F8: "F8",
            VK_F9: "F9",
            VK_ESCAPE: "ESC",
        })

        self._pages: Dict[str, tk.Frame] = {}
        self._nav_items: Dict[str, NavItem] = {}
        self._current_page: str = "dashboard"

        # Shared Tk variables (used across pages)
        self.var_window = tk.StringVar()
        self.var_scale = tk.StringVar(value=str(self.cfg.get("gui_scale", "自动")))
        saved_speed = str(self.cfg.get("speed_preset", DEFAULT_SPEED_PRESET))
        if saved_speed not in SPEED_PRESETS:
            saved_speed = DEFAULT_SPEED_PRESET
        self.var_speed = tk.StringVar(value=saved_speed)
        self.var_auto_synth = tk.BooleanVar(value=bool(self.cfg.get("auto_synthesize", True)))
        self.var_prefer_owned = tk.BooleanVar(value=bool(self.cfg.get("prefer_owned", True)))
        self.var_clear_conflict = tk.BooleanVar(value=bool(self.cfg.get("clear_conflicting_placed", True)))
        self.var_fast_preview = tk.BooleanVar(value=bool(self.cfg.get("fast_preview", True)))
        self.var_reuse_palette_cache = tk.BooleanVar(value=bool(self.cfg.get("reuse_palette_cache", True)))
        self.var_synth_search = tk.StringVar()
        self.var_synth_qty = tk.StringVar(value="1")
        self.var_synth_mode = tk.StringVar(value="add")

        self._build_ui()
        self._switch_page("dashboard")
        self._refresh_windows(auto_select=True)
        self._reload_assets_async()
        self._poll_hotkeys()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -------------------------------------------------------------------------
    # Top-Level Shell: Left Navigation Rail + Right Page Host
    # -------------------------------------------------------------------------

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Clean.TCombobox",
            fieldbackground=BG_SUBTLE,
            background=BG_SUBTLE,
            foreground=TEXT_PRIMARY,
            bordercolor=BORDER,
            lightcolor=BG_SUBTLE,
            darkcolor=BG_SUBTLE,
            arrowcolor=TEXT_SECONDARY,
            padding=5,
        )
        style.map(
            "Clean.TCombobox",
            fieldbackground=[("readonly", BG_SUBTLE)],
            foreground=[("readonly", TEXT_PRIMARY)],
            selectbackground=[("readonly", ACCENT_SOFT)],
            selectforeground=[("readonly", TEXT_PRIMARY)],
        )

        # ---- Left Sidebar Rail (Pure White) ----
        sidebar = tk.Frame(self.root, width=214, bg=BG_SIDEBAR)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        # Hairline vertical separator
        tk.Frame(self.root, width=1, bg=DIVIDER).pack(side="left", fill="y")

        # Brand Header
        brand = tk.Frame(sidebar, bg=BG_SIDEBAR)
        brand.pack(fill="x", padx=16, pady=(20, 18))
        if self._brand_icon_28 is not None:
            tk.Label(brand, image=self._brand_icon_28, bg=BG_SIDEBAR).pack(side="left", padx=(0, 9))
        b_txt = tk.Frame(brand, bg=BG_SIDEBAR)
        b_txt.pack(side="left", fill="x")
        tk.Label(b_txt, text=APP_NAME, bg=BG_SIDEBAR, fg=TEXT_PRIMARY, font=(FONT_UI, 11, "bold"), anchor="w").pack(fill="x")
        tk.Label(b_txt, text=f"{APP_VERSION} · by {APP_AUTHOR}", bg=BG_SIDEBAR, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w").pack(fill="x")

        # Navigation Items
        nav_box = tk.Frame(sidebar, bg=BG_SIDEBAR)
        nav_box.pack(fill="x", padx=12)
        for key, label, icon in (
            ("dashboard", "工作台", "◈"),
            ("synth", "定向合成", "✦"),
            ("settings", "设置", "⚙"),
            ("about", "关于与声明", "ⓘ"),
        ):
            item = NavItem(nav_box, label, icon, lambda k=key: self._switch_page(k), height=39, parent_bg=BG_SIDEBAR)
            item.pack(fill="x", pady=2)
            self._nav_items[key] = item

        # Bottom Persistent Free Notice & Resource Status Badge
        sb_foot = tk.Frame(sidebar, bg=BG_SIDEBAR)
        sb_foot.pack(side="bottom", fill="x", padx=14, pady=(8, 16))

        tk.Frame(sb_foot, height=1, bg=DIVIDER).pack(fill="x", pady=(0, 12))

        self.badge_assets = PillBadge(
            sb_foot,
            "加载资源中…",
            fg=WARNING,
            bg=WARNING_SOFT,
            border=WARNING_BORDER,
            parent_bg=BG_SIDEBAR,
            height=24,
            pad_x=10,
            font_size=8,
        )
        self.badge_assets.pack(anchor="w", pady=(0, 8))

        self.badge_free = PillBadge(
            sb_foot,
            "本软件完全免费",
            fg=SUCCESS,
            bg=SUCCESS_SOFT,
            border=SUCCESS_BORDER,
            parent_bg=BG_SIDEBAR,
            height=24,
            pad_x=10,
            font_size=8,
        )
        self.badge_free.pack(anchor="w", pady=(0, 4))

        tk.Label(
            sb_foot,
            text=f"作者: {APP_AUTHOR} · 谨防倒卖",
            bg=BG_SIDEBAR,
            fg=TEXT_MUTED,
            font=(FONT_UI, 7),
            anchor="w",
        ).pack(fill="x", padx=2)

        # ---- Right Main Area ----
        right = tk.Frame(self.root, bg=BG_CANVAS)
        right.pack(side="left", fill="both", expand=True)

        # Top Utility Header
        top_hdr = tk.Frame(right, bg=BG_CANVAS)
        top_hdr.pack(fill="x", padx=22, pady=(18, 10))

        t_left = tk.Frame(top_hdr, bg=BG_CANVAS)
        t_left.pack(side="left", fill="x", expand=True)
        self.lbl_page_title = tk.Label(t_left, text="工作台", bg=BG_CANVAS, fg=TEXT_PRIMARY, font=(FONT_UI, 15, "bold"), anchor="w")
        self.lbl_page_title.pack(fill="x")
        self.lbl_page_sub = tk.Label(t_left, text="", bg=BG_CANVAS, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w")
        self.lbl_page_sub.pack(fill="x", pady=(1, 0))

        t_right = tk.Frame(top_hdr, bg=BG_CANVAS)
        t_right.pack(side="right", anchor="n", pady=(4, 0))

        self.btn_global_stop = RoundedButton(
            t_right,
            "停止 (F9)",
            self.trigger_stop_and_clear,
            variant="danger_solid",
            height=28,
            width=76,
            radius=14,
            font_size=8,
            bold=True,
            parent_bg=BG_CANVAS,
        )
        self.badge_run_state = PillBadge(
            t_right,
            "● 就绪",
            fg=SUCCESS,
            bg=SUCCESS_SOFT,
            border=SUCCESS_BORDER,
            parent_bg=BG_CANVAS,
            height=26,
            pad_x=11,
            font_size=8,
        )
        self.badge_run_state.pack(side="right")

        # Page Container
        self._page_host = tk.Frame(right, bg=BG_CANVAS)
        self._page_host.pack(fill="both", expand=True, padx=22, pady=(0, 18))

        self._pages["dashboard"] = self._build_dashboard_page(self._page_host)
        self._pages["synth"] = self._build_synth_page(self._page_host)
        self._pages["settings"] = self._build_settings_page(self._page_host)
        self._pages["about"] = self._build_about_page(self._page_host)

    def _switch_page(self, page_key: str) -> None:
        if page_key not in self._pages:
            return
        self._current_page = page_key
        for k, fr in self._pages.items():
            if k == page_key:
                fr.pack(fill="both", expand=True)
            else:
                fr.pack_forget()
        for k, nav in self._nav_items.items():
            nav.set_active(k == page_key)
        title, sub = _PAGE_META.get(page_key, (APP_NAME, ""))
        self.lbl_page_title.config(text=title)
        self.lbl_page_sub.config(text=sub)
        if page_key == "synth":
            self._render_synth_grid()
            self._update_synth_preview()

    def _set_run_state(self, running: bool, text: str = "") -> None:
        def _apply() -> None:
            if running:
                self.badge_run_state.update_style(text or "● 运行中…", fg=ACCENT, bg=ACCENT_SOFT, border=ACCENT_BORDER)
                if not self.btn_global_stop.winfo_ismapped():
                    self.btn_global_stop.pack(side="right", padx=(0, 8))
            else:
                if self.btn_global_stop.winfo_ismapped():
                    self.btn_global_stop.pack_forget()
                self.badge_run_state.update_style(text or "● 就绪", fg=SUCCESS, bg=SUCCESS_SOFT, border=SUCCESS_BORDER)

        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            self.root.after(0, _apply)

    # -------------------------------------------------------------------------
    # Page 1: 工作台 (Dashboard)
    # -------------------------------------------------------------------------

    def _build_dashboard_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # Hero Action Card
        hero = RoundedCard(page, pad_x=18, pad_y=15, parent_bg=BG_CANVAS, auto_height=True)
        hero.pack(fill="x", pady=(0, 12))

        btn_row = tk.Frame(hero.body, bg=BG_CARD)
        btn_row.pack(fill="x", pady=(2, 10))
        btn_row.grid_columnconfigure(0, weight=5)
        btn_row.grid_columnconfigure(1, weight=5)
        btn_row.grid_columnconfigure(2, weight=3)

        RoundedButton(
            btn_row,
            "全自动解题   F8",
            self.trigger_auto_solve_mode,
            variant="primary",
            height=44,
            radius=10,
            font_size=10,
            bold=True,
            parent_bg=BG_CARD,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 10))

        RoundedButton(
            btn_row,
            "显示路线浮层   F7",
            self.trigger_overlay_mode,
            variant="soft",
            height=44,
            radius=10,
            font_size=10,
            bold=True,
            parent_bg=BG_CARD,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 10))

        RoundedButton(
            btn_row,
            "停止 / 清除  F9",
            self.trigger_stop_and_clear,
            variant="danger",
            height=44,
            radius=10,
            font_size=9,
            bold=True,
            parent_bg=BG_CARD,
        ).grid(row=0, column=2, sticky="ew")

        tk.Label(
            hero.body,
            text="打开游戏研究台并放入笔记即可按 F8 自动完成；按 ESC / F9 或快速甩动鼠标随时急停",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=(FONT_UI, 8),
            anchor="w",
        ).pack(fill="x")

        # 3-Column Quick Status Cards
        cards_row = tk.Frame(page, bg=BG_CANVAS)
        cards_row.pack(fill="x", pady=(0, 12))
        for col in range(3):
            cards_row.grid_columnconfigure(col, weight=1, uniform="stat_col")

        # Card A: Target Window
        c_win = RoundedCard(cards_row, pad_x=14, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        c_win.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        r_a = tk.Frame(c_win.body, bg=BG_CARD)
        r_a.pack(fill="x")
        tk.Label(r_a, text="目标窗口", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")
        lbl_det = tk.Label(r_a, text="自动检测", bg=BG_CARD, fg=ACCENT, font=(FONT_UI, 8, "bold"), cursor="hand2")
        lbl_det.pack(side="right")
        lbl_det.bind("<Button-1>", lambda _e: self._refresh_windows(auto_select=True))
        self.lbl_dash_win = tk.Label(
            c_win.body, text="未锁定窗口", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w"
        )
        self.lbl_dash_win.pack(fill="x", pady=(6, 2))
        self.lbl_dash_win_sub = tk.Label(
            c_win.body, text="点击检测或前往设置切换", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 7), anchor="w"
        )
        self.lbl_dash_win_sub.pack(fill="x")

        # Card B: Aspect Pack
        c_mod = RoundedCard(cards_row, pad_x=14, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        c_mod.grid(row=0, column=1, sticky="nsew", padx=4)
        r_b = tk.Frame(c_mod.body, bg=BG_CARD)
        r_b.pack(fill="x")
        tk.Label(r_b, text="要素资源", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")
        lbl_scan = tk.Label(r_b, text="扫描 Mod", bg=BG_CARD, fg=ACCENT, font=(FONT_UI, 8, "bold"), cursor="hand2")
        lbl_scan.pack(side="right")
        lbl_scan.bind("<Button-1>", lambda _e: self._choose_mods_dir())
        self.lbl_dash_assets = tk.Label(
            c_mod.body, text="正在加载…", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w"
        )
        self.lbl_dash_assets.pack(fill="x", pady=(6, 2))
        self.lbl_dash_assets_sub = tk.Label(
            c_mod.body, text="支持改名 Mod 目录递归扫描", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 7), anchor="w"
        )
        self.lbl_dash_assets_sub.pack(fill="x")

        # Card C: Quick Jump to Direct Synthesis
        c_syn = RoundedCard(cards_row, pad_x=14, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        c_syn.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        r_c = tk.Frame(c_syn.body, bg=BG_CARD)
        r_c.pack(fill="x")
        tk.Label(r_c, text="快捷工具", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")
        lbl_go = tk.Label(r_c, text="前往 →", bg=BG_CARD, fg=ACCENT, font=(FONT_UI, 8, "bold"), cursor="hand2")
        lbl_go.pack(side="right")
        lbl_go.bind("<Button-1>", lambda _e: self._switch_page("synth"))
        lbl_syn_t = tk.Label(
            c_syn.body, text="定向合成要素", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w", cursor="hand2"
        )
        lbl_syn_t.pack(fill="x", pady=(6, 2))
        lbl_syn_t.bind("<Button-1>", lambda _e: self._switch_page("synth"))
        self.lbl_dash_speed = tk.Label(
            c_syn.body,
            text=f"搜索选要素 · 当前速度: {self.var_speed.get()}",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=(FONT_UI, 7),
            anchor="w",
            cursor="hand2",
        )
        self.lbl_dash_speed.pack(fill="x")
        self.lbl_dash_speed.bind("<Button-1>", lambda _e: self._switch_page("synth"))

        # Live Log Card
        log_card = RoundedCard(page, pad_x=16, pad_y=12, parent_bg=BG_CANVAS)
        log_card.pack(fill="both", expand=True)

        log_hdr = tk.Frame(log_card.body, bg=BG_CARD)
        log_hdr.pack(fill="x", pady=(0, 8))
        tk.Label(log_hdr, text="运行日志", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold")).pack(side="left")

        RoundedButton(
            log_hdr, "清空日志", self._clear_log, variant="subtle", height=24, width=68, radius=12, font_size=8, parent_bg=BG_CARD
        ).pack(side="right")
        RoundedButton(
            log_hdr, "核对棋盘", self.open_board_inspector, variant="soft", height=24, width=72, radius=12, font_size=8, parent_bg=BG_CARD
        ).pack(side="right", padx=(0, 6))

        self.txt_log = scrolledtext.ScrolledText(
            log_card.body,
            height=9,
            bg="#F9FAFC",
            fg=TEXT_PRIMARY,
            font=(FONT_MONO, 9),
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=DIVIDER,
            state="disabled",
            wrap="word",
            padx=10,
            pady=8,
        )
        self.txt_log.pack(fill="both", expand=True)
        self.txt_log.tag_configure("ok", foreground=SUCCESS)
        self.txt_log.tag_configure("warn", foreground=WARNING)
        self.txt_log.tag_configure("err", foreground=DANGER)
        self.txt_log.tag_configure("info", foreground=ACCENT)

        return page

    # -------------------------------------------------------------------------
    # Page 2: 定向合成 (Dedicated Prominent Search + Visual Icon Grid!)
    # -------------------------------------------------------------------------

    def _build_synth_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # 1. Prominent Search & Category Filter Card
        search_card = RoundedCard(page, pad_x=16, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        search_card.pack(fill="x", pady=(0, 10))

        self.search_bar_synth = SearchBar(
            search_card.body,
            self.var_synth_search,
            placeholder="搜索要素：中文名 / 英文名 / Tag / 合成原料（例如：工具、lux、火）",
            height=36,
            parent_bg=BG_CARD,
            on_return=self._select_first_filtered_synth,
        )
        self.search_bar_synth.pack(fill="x", pady=(0, 10))

        chip_row = tk.Frame(search_card.body, bg=BG_CARD)
        chip_row.pack(fill="x")

        self._synth_cat_chips: Dict[str, FilterChip] = {}
        for cat_key, cat_lbl in (
            ("all", "全部"),
            ("tier1", "1阶基础"),
            ("mid", "2-3阶"),
            ("high", "4阶+"),
            ("addon", "附属模组"),
        ):
            chip = FilterChip(
                chip_row,
                cat_lbl,
                lambda ck=cat_key: self._set_synth_category(ck),
                height=24,
                pad_x=10,
                parent_bg=BG_CARD,
            )
            chip.pack(side="left", padx=(0, 6))
            chip.set_active(cat_key == "all")
            self._synth_cat_chips[cat_key] = chip

        self.lbl_synth_count = tk.Label(chip_row, text="共 0 项", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8))
        self.lbl_synth_count.pack(side="right")

        # 2. Scrollable Clean White Aspect Icon Grid Card
        grid_card = RoundedCard(page, pad_x=10, pad_y=10, parent_bg=BG_CANVAS)
        grid_card.pack(fill="both", expand=True, pady=(0, 10))

        self.synth_canvas = tk.Canvas(grid_card.body, bg=BG_CARD, highlightthickness=0, bd=0)
        self.synth_sb = tk.Scrollbar(grid_card.body, orient="vertical", command=self.synth_canvas.yview)
        self.synth_inner = tk.Frame(self.synth_canvas, bg=BG_CARD)
        self.synth_inner.bind(
            "<Configure>",
            lambda _e: self.synth_canvas.configure(scrollregion=self.synth_canvas.bbox("all")),
        )
        self._synth_win_id = self.synth_canvas.create_window((0, 0), window=self.synth_inner, anchor="nw")
        self.synth_canvas.configure(yscrollcommand=self.synth_sb.set)
        self.synth_canvas.bind(
            "<Configure>",
            lambda e: self.synth_canvas.itemconfigure(self._synth_win_id, width=e.width),
        )
        self.synth_canvas.pack(side="left", fill="both", expand=True)
        self.synth_sb.pack(side="right", fill="y")

        # Bind wheel cleanly only when mouse hovers inside the grid
        def _bind_wheel(_e: tk.Event) -> None:
            if not self._synth_wheel_active:
                self._synth_wheel_active = True
                self.root.bind_all("<MouseWheel>", self._on_synth_wheel)

        def _unbind_wheel(_e: tk.Event) -> None:
            if self._synth_wheel_active:
                self._synth_wheel_active = False
                try:
                    self.root.unbind_all("<MouseWheel>")
                except Exception:
                    pass

        grid_card.bind("<Enter>", _bind_wheel)
        grid_card.bind("<Leave>", _unbind_wheel)

        # 3. Bottom Pinned Synthesis Control Card
        bar_card = RoundedCard(page, pad_x=16, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        bar_card.pack(fill="x")

        top_bar = tk.Frame(bar_card.body, bg=BG_CARD)
        top_bar.pack(fill="x", pady=(0, 8))

        self.lbl_sel_icon = tk.Label(top_bar, bg=BG_CARD)
        self.lbl_sel_icon.pack(side="left", padx=(0, 10))

        sel_txt = tk.Frame(top_bar, bg=BG_CARD)
        sel_txt.pack(side="left", fill="x", expand=True)
        self.lbl_sel_title = tk.Label(
            sel_txt, text="请选择要素", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 10, "bold"), anchor="w"
        )
        self.lbl_sel_title.pack(fill="x")
        self.lbl_synth_preview = tk.Label(
            sel_txt, text="", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w"
        )
        self.lbl_synth_preview.pack(fill="x")

        self.seg_synth_mode = SegmentedControl(
            top_bar,
            [("新合成", "add"), ("补足至", "total")],
            self.var_synth_mode,
            command=self._update_synth_preview,
            height=30,
            width=138,
            parent_bg=BG_CARD,
        )
        self.seg_synth_mode.pack(side="right")

        bot_bar = tk.Frame(bar_card.body, bg=BG_CARD)
        bot_bar.pack(fill="x")

        tk.Label(bot_bar, text="数量", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 9)).pack(side="left", padx=(0, 6))

        qty_wrap = tk.Frame(bot_bar, bg=BG_SUBTLE, highlightbackground=BORDER, highlightthickness=1)
        qty_wrap.pack(side="left", padx=(0, 10))
        self.spn_synth_qty = tk.Spinbox(
            qty_wrap,
            from_=1,
            to=9999,
            textvariable=self.var_synth_qty,
            width=5,
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            buttonbackground=BG_SUBTLE,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(FONT_UI, 9, "bold"),
            justify="center",
        )
        self.spn_synth_qty.pack(padx=3, pady=3)

        self._qty_chips: Dict[int, FilterChip] = {}
        for q_val in (1, 5, 10, 50):
            qc = FilterChip(
                bot_bar,
                f"×{q_val}",
                lambda v=q_val: self.var_synth_qty.set(str(v)),
                height=26,
                pad_x=9,
                parent_bg=BG_CARD,
            )
            qc.pack(side="left", padx=(0, 5))
            self._qty_chips[q_val] = qc

        self.btn_start_synth = RoundedButton(
            bot_bar,
            "开始合成",
            self.trigger_synthesize_mode,
            variant="primary",
            height=34,
            width=112,
            radius=9,
            font_size=9,
            bold=True,
            parent_bg=BG_CARD,
        )
        self.btn_start_synth.pack(side="right")

        self.var_synth_search.trace_add("write", lambda *_: self._render_synth_grid())
        self.var_synth_qty.trace_add("write", lambda *_: self._update_synth_preview())

        return page

    # -------------------------------------------------------------------------
    # Page 3: 设置 (Settings — Modern Toggle Switches & Segmented Speed)
    # -------------------------------------------------------------------------

    def _build_settings_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # Card 1: Window & Modpack
        c_win = RoundedCard(page, pad_x=18, pad_y=14, parent_bg=BG_CANVAS, auto_height=True)
        c_win.pack(fill="x", pady=(0, 12))

        tk.Label(c_win.body, text="游戏窗口与要素资源", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x", pady=(0, 8))

        r1 = tk.Frame(c_win.body, bg=BG_CARD)
        r1.pack(fill="x", pady=(0, 8))
        tk.Label(r1, text="窗口", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 9), width=5, anchor="w").pack(side="left")
        self.cmb_window = ttk.Combobox(r1, textvariable=self.var_window, state="readonly", style="Clean.TCombobox", width=28)
        self.cmb_window.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.cmb_window.bind("<<ComboboxSelected>>", self._on_window_selected)

        RoundedButton(r1, "检测", lambda: self._refresh_windows(auto_select=True), variant="soft", height=30, width=56, font_size=8, parent_bg=BG_CARD).pack(side="left", padx=(0, 6))
        RoundedButton(r1, "刷新", lambda: self._refresh_windows(auto_select=False), variant="secondary", height=30, width=52, font_size=8, parent_bg=BG_CARD).pack(side="left", padx=(0, 10))

        tk.Label(r1, text="缩放", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 9)).pack(side="left", padx=(0, 4))
        self.cmb_scale = ttk.Combobox(
            r1, textvariable=self.var_scale, values=["自动", "1x", "2x", "3x", "4x"], state="readonly", style="Clean.TCombobox", width=5
        )
        self.cmb_scale.pack(side="left")
        self.cmb_scale.bind("<<ComboboxSelected>>", lambda *_: self._persist_options())

        r2 = tk.Frame(c_win.body, bg=BG_CARD)
        r2.pack(fill="x")
        tk.Label(r2, text="模组", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 9), width=5, anchor="w").pack(side="left")
        init_mod = str(self.cfg.get("mods_dir") or "").strip()
        self.lbl_mods_path = tk.Label(
            r2,
            text=_truncate_path(init_mod) if init_mod else "已内置原版48要素（含附属服请扫描 Mods 目录）",
            bg=BG_CARD,
            fg=TEXT_PRIMARY if init_mod else TEXT_MUTED,
            font=(FONT_UI, 8),
            anchor="w",
        )
        self.lbl_mods_path.pack(side="left", fill="x", expand=True, padx=(0, 8))

        RoundedButton(r2, "扫描 Mod 目录", self._choose_mods_dir, variant="soft", height=28, width=102, font_size=8, bold=True, parent_bg=BG_CARD).pack(side="left", padx=(0, 6))
        RoundedButton(r2, "选 Jar", self._choose_tc_jar, variant="secondary", height=28, width=60, font_size=8, parent_bg=BG_CARD).pack(side="left")

        # Card 2: Execution Speed
        c_spd = RoundedCard(page, pad_x=18, pad_y=13, parent_bg=BG_CANVAS, auto_height=True)
        c_spd.pack(fill="x", pady=(0, 12))

        sr = tk.Frame(c_spd.body, bg=BG_CARD)
        sr.pack(fill="both", expand=True)
        st = tk.Frame(sr, bg=BG_CARD)
        st.pack(side="left", fill="x", expand=True)
        tk.Label(st, text="鼠标执行速度", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x")
        tk.Label(st, text="默认「极速」最优；如联机延迟高可切换至「快速」或「标准」", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w").pack(fill="x", pady=(2, 0))

        self.seg_speed = SegmentedControl(
            sr,
            [(p, p) for p in ("极速", "快速", "标准", "拟人")],
            self.var_speed,
            command=self._on_speed_changed,
            height=34,
            width=260,
            parent_bg=BG_CARD,
            font_size=9,
        )
        self.seg_speed.pack(side="right", pady=4)

        # Card 3: Automation Toggle Switches (clean balanced 2-column grid)
        c_opt = RoundedCard(page, pad_x=18, pad_y=14, parent_bg=BG_CANVAS, auto_height=True)
        c_opt.pack(fill="x", pady=(0, 12))

        tk.Label(c_opt.body, text="自动化选项", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x", pady=(0, 8))

        sw_grid = tk.Frame(c_opt.body, bg=BG_CARD)
        sw_grid.pack(fill="x")
        sw_grid.grid_columnconfigure(0, weight=1, uniform="sw_c")
        sw_grid.grid_columnconfigure(1, weight=1, uniform="sw_c")

        switches = [
            ("自动合成缺失要素", "缺少复合要素时自动递归合成", self.var_auto_synth),
            ("优先使用已有库存", "路径规划尽量复用现有要素", self.var_prefer_owned),
            ("自动清除冲突格子", "移开阻挡路径的已放置要素", self.var_clear_conflict),
            ("F7 快速预览", "按 F7 仅扫棋盘，跳过翻页", self.var_fast_preview),
            ("复用要素盘缓存", "连解或合成跳过重复翻页", self.var_reuse_palette_cache),
        ]
        for idx, (lbl, desc, var) in enumerate(switches):
            rr, cc = divmod(idx, 2)
            cell_pad = (0, 18) if cc == 0 else (18, 0)
            ToggleSwitch(sw_grid, lbl, var, desc=desc, command=self._persist_options, bg=BG_CARD).grid(
                row=rr, column=cc, sticky="ew", padx=cell_pad, pady=7
            )

        # Card 4: Maintenance
        c_util = RoundedCard(page, pad_x=18, pad_y=12, parent_bg=BG_CANVAS, auto_height=True)
        c_util.pack(fill="x")

        ur = tk.Frame(c_util.body, bg=BG_CARD)
        ur.pack(fill="both", expand=True)
        tk.Label(ur, text="维护与调试", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold")).pack(side="left")

        RoundedButton(ur, "清空运行日志", self._clear_log, variant="subtle", height=30, width=96, font_size=8, parent_bg=BG_CARD).pack(side="right")
        RoundedButton(ur, "清空要素盘缓存", self.reset_palette_cache, variant="secondary", height=30, width=108, font_size=8, parent_bg=BG_CARD).pack(side="right", padx=(0, 8))
        RoundedButton(ur, "核对 / 修正棋盘", self.open_board_inspector, variant="soft", height=30, width=114, font_size=8, parent_bg=BG_CARD).pack(side="right", padx=(0, 8))

        return page

    # -------------------------------------------------------------------------
    # Page 4: 关于与声明 (About & Explicit Free-Software Statement)
    # -------------------------------------------------------------------------

    def _build_about_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # Hero Card
        hero = RoundedCard(page, pad_x=22, pad_y=18, parent_bg=BG_CANVAS, auto_height=True)
        hero.pack(fill="x", pady=(0, 12))

        hr = tk.Frame(hero.body, bg=BG_CARD)
        hr.pack(fill="x")
        if self._brand_icon_46 is not None:
            tk.Label(hr, image=self._brand_icon_46, bg=BG_CARD).pack(side="left", padx=(0, 16))
        ht = tk.Frame(hr, bg=BG_CARD)
        ht.pack(side="left", fill="x", expand=True)

        title_line = tk.Frame(ht, bg=BG_CARD)
        title_line.pack(fill="x")
        tk.Label(title_line, text=APP_NAME, bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 15, "bold")).pack(side="left")
        PillBadge(
            title_line, APP_VERSION, fg=ACCENT, bg=ACCENT_SOFT, border=ACCENT_BORDER, parent_bg=BG_CARD, height=22, pad_x=9, font_size=8
        ).pack(side="left", padx=(10, 0), pady=(2, 0))
        PillBadge(
            title_line, f"作者: {APP_AUTHOR}", fg=TEXT_SECONDARY, bg=BG_SUBTLE, border=BORDER, parent_bg=BG_CARD, height=22, pad_x=9, font_size=8
        ).pack(side="left", padx=(6, 0), pady=(2, 0))

        tk.Label(
            ht,
            text="纯外部、免安装 Mod、不修改游戏文件的《神秘时代4》研究台辅助工具",
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=(FONT_UI, 9),
            anchor="w",
            wraplength=520,
            justify="left",
        ).pack(fill="x", pady=(6, 0))

        # Prominent Free Statement Card
        free_card = RoundedCard(
            page,
            fill=SUCCESS_SOFT,
            outline=SUCCESS_BORDER,
            pad_x=22,
            pad_y=18,
            parent_bg=BG_CANVAS,
            shadow=False,
            auto_height=True,
        )
        free_card.pack(fill="x", pady=(0, 12))

        tk.Label(
            free_card.body,
            text="✓  完全免费声明",
            bg=SUCCESS_SOFT,
            fg=SUCCESS,
            font=(FONT_UI, 11, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        tk.Label(
            free_card.body,
            text=FREE_NOTICE_FULL,
            bg=SUCCESS_SOFT,
            fg="#166534",
            font=(FONT_UI, 9),
            justify="left",
            anchor="w",
            wraplength=630,
        ).pack(fill="x")

        # Hotkey Reference Card
        hk_card = RoundedCard(page, pad_x=22, pad_y=16, parent_bg=BG_CANVAS, auto_height=True)
        hk_card.pack(fill="x", pady=(0, 12))

        tk.Label(hk_card.body, text="功能与快捷键速查", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 10, "bold"), anchor="w").pack(fill="x", pady=(0, 10))

        rows = [
            ("F8", "一键全自动扫描、递归合成缺失复合要素并完成研究笔记"),
            ("F7", "仅在研究台上方显示透明路线指引浮层（不操控鼠标）"),
            ("定向合成", "在左侧栏切换至「定向合成」，支持搜索/按原料筛选并指定数量合成"),
            ("F9 / ESC", "随时紧急停止所有自动操作并清除透明浮层（甩动鼠标同样急停）"),
        ]
        for idx, (k_txt, desc) in enumerate(rows):
            rr = tk.Frame(hk_card.body, bg=BG_CARD)
            rr.pack(fill="x", pady=4)
            PillBadge(
                rr, k_txt, fg=ACCENT, bg=ACCENT_SOFT, border=ACCENT_BORDER, parent_bg=BG_CARD, height=22, pad_x=10, font_size=8
            ).pack(side="left")
            tk.Label(rr, text=desc, bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 9), anchor="w").pack(side="left", padx=(12, 0))
            if idx + 1 < len(rows):
                tk.Frame(hk_card.body, height=1, bg=DIVIDER).pack(fill="x", pady=1)

        return page

    # -------------------------------------------------------------------------
    # Logging & Config Persistence
    # -------------------------------------------------------------------------

    def _clear_log(self) -> None:
        self.txt_log.config(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.config(state="disabled")

    def log(self, msg: str, level: str = "") -> None:
        ts = time.strftime("%H:%M:%S")

        def _append() -> None:
            self.txt_log.config(state="normal")
            self.txt_log.insert("end", f"[{ts}] {msg}\n", level or None)
            self.txt_log.see("end")
            self.txt_log.config(state="disabled")

        if threading.current_thread() is threading.main_thread():
            _append()
        else:
            self.root.after(0, _append)

    def _on_speed_changed(self) -> None:
        self._persist_options()
        self.lbl_dash_speed.config(text=f"搜索选要素 · 当前速度: {self.var_speed.get()}")

    def _persist_options(self) -> None:
        self.cfg["gui_scale"] = self.var_scale.get()
        self.cfg["speed_preset"] = self.var_speed.get()
        self.cfg["auto_synthesize"] = bool(self.var_auto_synth.get())
        self.cfg["prefer_owned"] = bool(self.var_prefer_owned.get())
        self.cfg["clear_conflicting_placed"] = bool(self.var_clear_conflict.get())
        self.cfg["fast_preview"] = bool(self.var_fast_preview.get())
        self.cfg["reuse_palette_cache"] = bool(self.var_reuse_palette_cache.get())
        save_config(self.cfg)

    def reset_palette_cache(self) -> None:
        self.cached_palette = None
        self.last_palette = None
        self.log("已清空要素盘缓存，下次 F8 / 合成将重新扫描要素盘", "info")

    def _get_force_scale(self) -> Optional[int]:
        v = self.var_scale.get()
        if v.endswith("x") and v[:-1].isdigit():
            return int(v[:-1])
        return None

    # -------------------------------------------------------------------------
    # Direct Synthesis Search Grid & Preview
    # -------------------------------------------------------------------------

    def _on_synth_wheel(self, event: tk.Event) -> None:
        if self._current_page == "synth" and self.synth_canvas.winfo_exists():
            self.synth_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _set_synth_category(self, category: str) -> None:
        self._synth_category = category
        for k, chip in self._synth_cat_chips.items():
            chip.set_active(k == category)
        self._render_synth_grid()

    def _select_first_filtered_synth(self) -> None:
        if self._synth_filtered_tags:
            self._select_synth_tag(self._synth_filtered_tags[0])

    def _get_synth_icon(self, tag: str, size: int = 24) -> Optional[ImageTk.PhotoImage]:
        cache = self._synth_icon_cache_30 if size >= 28 else self._synth_icon_cache_24
        if tag in cache:
            return cache[tag]
        tpl = self.assets.templates.get(tag)
        if tpl is None:
            return None
        src = tpl.tinted_rgba_32 if tpl.tinted_rgba_32.size == (32, 32) else tpl.tinted_rgba_16
        ph = ImageTk.PhotoImage(src.resize((size, size), Image.Resampling.LANCZOS))
        cache[tag] = ph
        return ph

    def _refresh_synth_aspects(self) -> None:
        self._synth_icon_cache_24.clear()
        self._synth_icon_cache_30.clear()
        graph = AspectGraph(self.assets.aspects)
        self._aspect_graph = graph
        self._synth_tags_all = sorted(
            graph.get_craftable_targets(),
            key=lambda t: (
                graph.tiers.get(t, 99),
                self.assets.aspects[t].short_cn if t in self.assets.aspects else t,
            ),
        )
        if self._selected_synth_tag not in self._synth_tags_all and self._synth_tags_all:
            self._selected_synth_tag = "lux" if "lux" in self._synth_tags_all else self._synth_tags_all[0]
        self._render_synth_grid()
        self._update_synth_preview()

    def _select_synth_tag(self, tag: str) -> None:
        old_tag = self._selected_synth_tag
        self._selected_synth_tag = tag
        # Fast highlight update without rebuilding entire grid
        for t, (tile, widgets) in ((old_tag, self._synth_tile_widgets.get(old_tag, (None, []))), (tag, self._synth_tile_widgets.get(tag, (None, [])))):
            if tile is None:
                continue
            is_sel = t == tag
            bg = ACCENT_SOFT if is_sel else BG_CARD
            bd = ACCENT if is_sel else BORDER
            tile.configure(bg=bg, highlightbackground=bd, highlightthickness=2 if is_sel else 1)
            for w in widgets:
                try:
                    w.configure(bg=bg)
                except Exception:
                    pass
        self._update_synth_preview()

    def _render_synth_grid(self) -> None:
        if not hasattr(self, "synth_inner") or self._aspect_graph is None:
            return
        for w in self.synth_inner.winfo_children():
            w.destroy()
        self._synth_tile_widgets.clear()

        query = self.var_synth_search.get()
        matched = filter_craftable_aspects(
            self._synth_tags_all, self.assets, self._aspect_graph, query=query, category=self._synth_category
        )
        self._synth_filtered_tags = matched
        total = len(self._synth_tags_all)
        if query.strip() or self._synth_category != "all":
            self.lbl_synth_count.config(text=f"匹配 {len(matched)} / {total} 项")
        else:
            self.lbl_synth_count.config(text=f"共 {total} 项可合成")

        if not matched:
            tk.Label(
                self.synth_inner,
                text="未找到匹配的复合要素\n试试清空搜索词或切换上方分类",
                bg=BG_CARD,
                fg=TEXT_MUTED,
                font=(FONT_UI, 9),
                pady=56,
            ).pack(fill="x")
            return

        cols = 4
        for c in range(cols):
            self.synth_inner.grid_columnconfigure(c, weight=1, uniform="syn_col")

        graph = self._aspect_graph
        for idx, tag in enumerate(matched):
            r, c = divmod(idx, cols)
            ad = self.assets.aspects[tag]
            comps = graph.components.get(tag)
            if comps:
                c1 = self.assets.aspects[comps[0]].short_cn if comps[0] in self.assets.aspects else comps[0]
                c2 = self.assets.aspects[comps[1]].short_cn if comps[1] in self.assets.aspects else comps[1]
                rec_txt = f"{c1} + {c2}"
            else:
                rec_txt = "-"

            is_sel = tag == self._selected_synth_tag
            tile_bg = ACCENT_SOFT if is_sel else BG_CARD
            tile_bd = ACCENT if is_sel else BORDER

            tile = tk.Frame(
                self.synth_inner,
                bg=tile_bg,
                highlightbackground=tile_bd,
                highlightthickness=2 if is_sel else 1,
                cursor="hand2",
            )
            tile.grid(row=r, column=c, sticky="nsew", padx=4, pady=4)

            child_list: List[tk.Widget] = []
            ph = self._get_synth_icon(tag, 24)
            if ph is not None:
                lbl_ic = tk.Label(tile, image=ph, bg=tile_bg, cursor="hand2")
                lbl_ic.pack(side="left", padx=(8, 6), pady=8)
                child_list.append(lbl_ic)

            tb = tk.Frame(tile, bg=tile_bg, cursor="hand2")
            tb.pack(side="left", fill="x", expand=True, padx=(0, 6), pady=6)
            ln = tk.Label(tb, text=_truncate_text(ad.short_cn, 6), bg=tile_bg, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"), anchor="w", cursor="hand2")
            ln.pack(fill="x")
            lr = tk.Label(tb, text=rec_txt, bg=tile_bg, fg=TEXT_MUTED, font=(FONT_UI, 7), anchor="w", cursor="hand2")
            lr.pack(fill="x")
            child_list.extend([tb, ln, lr])

            self._synth_tile_widgets[tag] = (tile, child_list)

            def _bind_tile(t_frame: tk.Frame, ws: List[tk.Widget], t_tag: str) -> None:
                def _on_enter(_e: tk.Event) -> None:
                    if t_tag != self._selected_synth_tag:
                        t_frame.configure(bg=BG_SUBTLE, highlightbackground=BORDER_STRONG)
                        for w in ws:
                            w.configure(bg=BG_SUBTLE)

                def _on_leave(_e: tk.Event) -> None:
                    if t_tag != self._selected_synth_tag:
                        t_frame.configure(bg=BG_CARD, highlightbackground=BORDER)
                        for w in ws:
                            w.configure(bg=BG_CARD)

                for w in [t_frame] + ws:
                    w.bind("<Button-1>", lambda _e, x=t_tag: self._select_synth_tag(x))
                    w.bind("<Enter>", _on_enter)
                    w.bind("<Leave>", _on_leave)

            _bind_tile(tile, child_list, tag)

        self.synth_canvas.yview_moveto(0.0)

    def _parse_synth_qty(self) -> Optional[int]:
        raw = self.var_synth_qty.get().strip()
        if not raw.isdigit():
            return None
        val = int(raw)
        return val if 1 <= val <= 9999 else None

    def _update_synth_preview(self) -> None:
        if not hasattr(self, "lbl_sel_title"):
            return
        qty = self._parse_synth_qty()
        for q_val, qc in self._qty_chips.items():
            qc.set_active(qty == q_val)

        graph = self._aspect_graph
        tag = self._selected_synth_tag
        if graph is None or not tag or tag not in self.assets.aspects:
            self.lbl_sel_title.config(text="请选择一个复合要素")
            self.lbl_synth_preview.config(text="", fg=TEXT_MUTED)
            self.lbl_sel_icon.configure(image="")
            return

        ad = self.assets.aspects[tag]
        ph = self._get_synth_icon(tag, 30)
        if ph is not None:
            self.lbl_sel_icon.configure(image=ph)
        self.lbl_sel_title.config(text=f"{ad.short_cn} ({tag})")

        if qty is None:
            self.lbl_synth_preview.config(text="数量请输入 1 ~ 9999 的正整数", fg=DANGER)
            return

        comps = graph.components.get(tag)
        if not comps:
            self.lbl_synth_preview.config(text="该要素暂无合成配方", fg=WARNING)
            return
        c1 = self.assets.aspects[comps[0]].short_cn if comps[0] in self.assets.aspects else comps[0]
        c2 = self.assets.aspects[comps[1]].short_cn if comps[1] in self.assets.aspects else comps[1]
        is_total = self.var_synth_mode.get() == "total"

        if is_total:
            txt = f"配方: {c1} + {c2} → 补足至 {qty}（扣除已有库存并递归合成）"
        else:
            p_cost, _uncraft = graph.get_raw_primal_cost(tag, qty)
            p_order = ("aer", "terra", "ignis", "aqua", "ordo", "perditio")
            parts = []
            for pt in p_order:
                if pt in p_cost:
                    pn = self.assets.aspects[pt].short_cn if pt in self.assets.aspects else pt
                    parts.append(f"{pn}×{p_cost[pt]}")
            for pt, cnt in sorted(p_cost.items()):
                if pt not in p_order:
                    pn = self.assets.aspects[pt].short_cn if pt in self.assets.aspects else pt
                    parts.append(f"{pn}×{cnt}")
            p_str = "、".join(parts)
            txt = f"{c1} + {c2} → ×{qty}  ·  原初折合: {p_str}" if p_str else f"{c1} + {c2} → ×{qty}"

        self.lbl_synth_preview.config(text=_truncate_display_width(txt, 56), fg=TEXT_MUTED)

    # -------------------------------------------------------------------------
    # Window & Asset Management
    # -------------------------------------------------------------------------

    def _refresh_windows(self, auto_select: bool = False) -> None:
        self.windows = list_windows()
        labels = [w.label for w in self.windows]
        self.cmb_window["values"] = labels

        if not self.windows:
            self.var_window.set("")
            self.selected_hwnd = None
            self.lbl_dash_win.config(text="未检测到窗口", fg=TEXT_MUTED)
            self.lbl_dash_win_sub.config(text="请先打开 Minecraft 再点检测")
            if auto_select:
                self.log("未检测到 Minecraft 窗口，请先打开游戏并点击检测", "warn")
            return

        chosen: Optional[WindowInfo] = None
        if auto_select:
            mc_wins = [w for w in self.windows if w.is_minecraft_candidate]
            chosen = mc_wins[0] if mc_wins else self.windows[0]
            self.selected_hwnd = chosen.hwnd
            self.var_window.set(chosen.label)
            if mc_wins:
                self.log(f"已锁定窗口: {chosen.title} ({chosen.width}x{chosen.height})", "ok")
            else:
                self.log(f"未发现标题含 Minecraft 的窗口，暂选: {chosen.title}", "warn")
        elif self.selected_hwnd:
            chosen = next((w for w in self.windows if w.hwnd == self.selected_hwnd), None)
            if chosen:
                self.var_window.set(chosen.label)
            else:
                chosen = self.windows[0]
                self.selected_hwnd = chosen.hwnd
                self.var_window.set(chosen.label)

        if chosen is not None:
            self.lbl_dash_win.config(text=_truncate_text(chosen.title, 18), fg=TEXT_PRIMARY)
            self.lbl_dash_win_sub.config(text=f"{chosen.width}×{chosen.height}" + (" · 已匹配 MC" if chosen.is_minecraft_candidate else " · 待确认"))

    def _on_window_selected(self, _event: tk.Event) -> None:
        idx = self.cmb_window.current()
        if 0 <= idx < len(self.windows):
            w = self.windows[idx]
            self.selected_hwnd = w.hwnd
            self.cached_palette = None
            self.lbl_dash_win.config(text=_truncate_text(w.title, 18), fg=TEXT_PRIMARY)
            self.lbl_dash_win_sub.config(text=f"{w.width}×{w.height}")
            self.log(f"已切换窗口: {w.title} ({w.width}x{w.height})", "info")

    def _choose_mods_dir(self) -> None:
        path = filedialog.askdirectory(title="选择 Mod 目录（自动递归扫描改名文件与子目录）")
        if not path:
            return
        self.cfg["mods_dir"] = path
        save_config(self.cfg)
        self.lbl_mods_path.config(text=_truncate_path(path), fg=TEXT_PRIMARY)
        self._reload_assets_async()

    def _choose_tc_jar(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 Thaumcraft 4 模组文件（可选，已内置原版资源）",
            filetypes=[("Mod Archives", "*.jar;*.zip;*.mod;*.litemod"), ("All Files", "*.*")],
        )
        if not path:
            return
        self.cfg["thaumcraft_jar"] = path
        save_config(self.cfg)
        self._reload_assets_async()

    def _reload_assets_async(self) -> None:
        self.cached_palette = None
        self.badge_assets.update_style("加载资源中…", fg=WARNING, bg=WARNING_SOFT, border=WARNING_BORDER)
        self.lbl_dash_assets.config(text="正在加载…", fg=WARNING)

        def _work() -> None:
            try:
                tc_jar = str(self.cfg.get("thaumcraft_jar") or "").strip() or None
                mods_dir = str(self.cfg.get("mods_dir") or "").strip() or None
                v_cnt, a_cnt = self.assets.load_all(thaumcraft_jar=tc_jar, mods_dir=mods_dir)
                tpl_cnt = len(self.assets.templates)
                if a_cnt > 0:
                    badge_txt = f"● {v_cnt}+{a_cnt} 要素就绪"
                    dash_txt = f"{v_cnt} 原版 + {a_cnt} 附属"
                else:
                    badge_txt = f"● {v_cnt} 原版就绪"
                    dash_txt = f"{v_cnt} 原版要素"

                def _ui_ok() -> None:
                    self.badge_assets.update_style(badge_txt, fg=SUCCESS, bg=SUCCESS_SOFT, border=SUCCESS_BORDER)
                    self.lbl_dash_assets.config(text=dash_txt, fg=TEXT_PRIMARY)
                    self.lbl_dash_assets_sub.config(text=f"视觉模板 {tpl_cnt} 个可用")
                    self._refresh_synth_aspects()

                self.root.after(0, _ui_ok)
                self.log(f"要素就绪: {v_cnt} 原版 + {a_cnt} 附属（视觉模板 {tpl_cnt} 个）", "ok")
                if self.assets.loaded_thaumcraft_jar:
                    self.log(f"贴图来源: {self.assets.loaded_thaumcraft_jar}", "info")
                elif self.assets.gui_research_table is None:
                    self.log("未找到 TC4 贴图资源，请在设置中点击 [选 Jar] 指定 Thaumcraft.jar", "err")
            except Exception as exc:
                def _ui_err() -> None:
                    self.badge_assets.update_style("资源加载失败", fg=DANGER, bg=DANGER_SOFT, border=DANGER_BORDER)
                    self.lbl_dash_assets.config(text="加载失败", fg=DANGER)

                self.root.after(0, _ui_err)
                self.log(f"资源加载失败: {exc}", "err")

        threading.Thread(target=_work, daemon=True).start()

    # -------------------------------------------------------------------------
    # Global Hotkey Polling
    # -------------------------------------------------------------------------

    def _poll_hotkeys(self) -> None:
        try:
            events = self._hotkey_poller.poll()
            for key in events:
                if key == "F7":
                    self.trigger_overlay_mode()
                elif key == "F8":
                    self.trigger_auto_solve_mode()
                elif key == "F9":
                    self.trigger_stop_and_clear()
                elif key == "ESC":
                    if self._worker_running or self.overlay.is_visible:
                        self.trigger_stop_and_clear()
        except Exception:
            pass
        self.root.after(45, self._poll_hotkeys)

    # -------------------------------------------------------------------------
    # Core Workflows: F7 Overlay / F8 Auto-Solve / Direct Synthesis / F9 Stop
    # -------------------------------------------------------------------------

    def _ensure_ready(self) -> Optional[int]:
        if self.assets.gui_research_table is None or len(self.assets.templates) < 6:
            self.log("要素资源尚未就绪，请等待加载完成或前往设置选择 TC4 Jar", "err")
            return None
        if not self.selected_hwnd or not is_window_valid(self.selected_hwnd):
            self._refresh_windows(auto_select=True)
        if not self.selected_hwnd or not is_window_valid(self.selected_hwnd):
            self.log("未找到有效的 Minecraft 窗口，请先打开游戏并进入研究台", "err")
            return None
        return self.selected_hwnd

    def trigger_stop_and_clear(self) -> None:
        self._cancel_event.set()
        if self._active_abort is not None:
            self._active_abort.request_abort("用户触发紧急停止 (F9/ESC)")
        if self.overlay.is_visible:
            self.overlay.clear()
            self.log("已清除屏幕指引浮层", "warn")
        elif self._worker_running:
            self.log("正在中止当前自动操作...", "warn")

    def trigger_overlay_mode(self) -> None:
        with self._worker_lock:
            if self._worker_running:
                self.log("已有任务运行中，请等待完成或按 F9/ESC 中止", "warn")
                return
            hwnd = self._ensure_ready()
            if not hwnd:
                return
            self._worker_running = True
            self._cancel_event.clear()

        self.overlay.clear()
        self._set_run_state(True, "● 扫描浮层中…")
        self.log("启动路线浮层模式 (F7)", "info")
        threading.Thread(target=self._run_overlay_worker, args=(hwnd,), daemon=True).start()

    def trigger_auto_solve_mode(self, override_board: Optional[BoardScanResult] = None) -> None:
        with self._worker_lock:
            if self._worker_running:
                self.log("已有任务运行中，请等待完成或按 F9/ESC 中止", "warn")
                return
            hwnd = self._ensure_ready()
            if not hwnd:
                return
            self._worker_running = True
            self._cancel_event.clear()

        self.overlay.clear()
        self._set_run_state(True, "● 自动解题中…")
        self.log("启动一键自动解题 (F8)", "info")
        threading.Thread(target=self._run_auto_solve_worker, args=(hwnd, override_board), daemon=True).start()

    def trigger_synthesize_mode(self) -> None:
        tag = self._selected_synth_tag
        if not tag or tag not in self.assets.aspects:
            self.log("请先在上方搜索或点击选择一个可合成的复合要素", "warn")
            return
        qty = self._parse_synth_qty()
        if qty is None:
            self.log("合成数量无效，请输入 1 ~ 9999 的正整数", "warn")
            return
        target_is_total = self.var_synth_mode.get() == "total"

        with self._worker_lock:
            if self._worker_running:
                self.log("已有任务运行中，请等待完成或按 F9/ESC 中止", "warn")
                return
            hwnd = self._ensure_ready()
            if not hwnd:
                return
            self._worker_running = True
            self._cancel_event.clear()

        self.overlay.clear()
        cn = self.assets.aspects[tag].short_cn
        mode_lbl = f"补足至 {qty}" if target_is_total else f"新增合成 ×{qty}"
        self._set_run_state(True, f"● 合成 {cn}…")
        self.log(f"启动定向合成: {cn} ({tag}) · {mode_lbl}", "info")
        threading.Thread(
            target=self._run_synthesize_worker,
            args=(hwnd, tag, qty, target_is_total),
            daemon=True,
        ).start()

    def _capture_and_locate_table(
        self,
        hwnd: int,
        move_cursor_idle: bool = False,
        abort_ctrl: Optional[AbortController] = None,
        require_note: bool = True,
    ) -> Tuple[TableGeometry, TableGeometry, object]:
        # Bring Minecraft to the foreground BEFORE capturing so clicking buttons inside our own
        # app window (sitting over MC) never causes BitBlt to capture our own UI instead of the game!
        was_fg = is_foreground(hwnd)
        if not was_fg:
            if move_cursor_idle:
                if not bring_to_front(hwnd):
                    raise AutomationAborted("无法置顶 Minecraft 窗口，已中止扫描")
                precise_sleep(0.085, abort_ctrl=abort_ctrl, check_mouse_jerk=False)
            elif bring_to_front(hwnd):
                precise_sleep(0.085, abort_ctrl=abort_ctrl, check_mouse_jerk=False)

        img1, (left, top, _w, _h) = capture_client(hwnd)
        geom = locate_research_table(
            img1,
            self.assets,
            client_left=left,
            client_top=top,
            force_scale=self._get_force_scale(),
        )
        if geom is None:
            raise RuntimeError("未识别到神秘时代4研究台界面，请确认已打开研究台且未被遮挡")
        scale_str = f"{geom.scale:g}x" if abs(geom.scale_x - geom.scale_y) < 0.01 else f"{geom.scale_x:.2f}x/{geom.scale_y:.2f}x"
        self.log(f"定位研究台成功: {scale_str}, 置信度 {geom.confidence * 100:.1f}%", "ok")
        if require_note and not geom.has_note:
            raise RuntimeError("右侧未检测到研究笔记羊皮纸，请先放入笔记和笔墨")

        scan_img = img1
        scan_geom = geom
        if move_cursor_idle:
            with HighPrecisionTimer():
                sx, sy = geom.gui_to_screen(*SAFE_IDLE_GUI_POS)
                move_smooth(sx, sy, duration=0.0, abort_ctrl=abort_ctrl)
                precise_sleep(0.025, abort_ctrl=abort_ctrl, check_mouse_jerk=False)
            scan_img, scan_geom = capture_table_region(hwnd, geom)
            if abort_ctrl is not None:
                # Clear expected pos while slow board scanning runs so normal hand rest never false-aborts
                abort_ctrl.clear_expected_pos()
        return geom, scan_geom, scan_img

    def _capture_and_scan_table_and_board(
        self,
        hwnd: int,
        move_cursor_idle: bool = False,
        abort_ctrl: Optional[AbortController] = None,
    ) -> Tuple[TableGeometry, BoardScanResult]:
        full_geom, scan_geom, scan_img = self._capture_and_locate_table(
            hwnd, move_cursor_idle=move_cursor_idle, abort_ctrl=abort_ctrl, require_note=True
        )
        board = scan_board(scan_img, scan_geom, self.assets)
        if board.ambiguous_rune_cells:
            with HighPrecisionTimer():
                precise_sleep(0.050, abort_ctrl=abort_ctrl, check_mouse_jerk=False)
            confirm_img, _ = capture_table_region(hwnd, full_geom)
            board = scan_board(scan_img, scan_geom, self.assets, frame2=confirm_img)

        self.log(
            f"棋盘识别: 有效格 {len(board.valid_hexes)}, 根节点 {len(board.roots)}, 已放 {len(board.placed)}",
            "info",
        )
        if board.unknown_roots:
            self.log(f"警告: 发现 {len(board.unknown_roots)} 个未探索要素根节点", "err")
        if board.low_confidence_cells:
            self.log(f"提示: 有 {len(board.low_confidence_cells)} 格置信度偏低，可点 [核对棋盘] 微调", "warn")
        return full_geom, board

    def _solve_current_board(
        self,
        board: BoardScanResult,
        palette: Optional[PaletteState],
    ) -> SolvePlan:
        graph = AspectGraph(self.assets.aspects)
        solver = UniversalResearchSolver(graph)
        plan = solver.solve(
            valid_hexes=board.valid_hexes,
            roots=board.roots,
            existing_placed=board.placed,
            stock_pool=palette.stock_map if palette else None,
            discovered_tags=palette.discovered_set if palette else None,
            prefer_owned=bool(self.var_prefer_owned.get()),
            clear_conflicting_placed=bool(self.var_clear_conflict.get()),
            allow_synthesis=bool(self.var_auto_synth.get()),
        )
        self.log(plan.message, "ok" if plan.success else "err")
        return plan

    def _run_overlay_worker(self, hwnd: int) -> None:
        abort_ctrl = AbortController(cancel_event=self._cancel_event, target_hwnd=hwnd, check_focus=False)
        self._active_abort = abort_ctrl
        try:
            geom, board = self._capture_and_scan_table_and_board(hwnd)
            palette: Optional[PaletteState] = None
            if not self.var_fast_preview.get():
                self.log("正在翻页扫描要素盘库存...", "info")
                automator = ResearchAutomator(
                    hwnd, geom, self.assets, preset_name=self.var_speed.get(), log_cb=self.log
                )
                palette = automator.scan_full_palette(abort_ctrl)

            plan = self._solve_current_board(board, palette)
            self.last_geom = geom
            self.last_board = board
            self.last_palette = palette
            self.last_plan = plan

            self.root.after(0, lambda: self.overlay.show_plan(hwnd, geom, board, plan, self.assets))
            self.log("路线浮层已显示（鼠标可穿透操作，按 F9/ESC 清除）", "ok")
        except AutomationAborted as exc:
            self.log(str(exc), "warn")
        except Exception as exc:
            self.log(f"浮层模式出错: {exc}", "err")
        finally:
            self._active_abort = None
            with self._worker_lock:
                self._worker_running = False
            self._set_run_state(False)

    def _format_primal_stock_summary(self, palette: PaletteState) -> str:
        primal_order = (
            ("aer", "风"),
            ("terra", "地"),
            ("ignis", "火"),
            ("aqua", "水"),
            ("ordo", "秩序"),
            ("perditio", "熵增"),
        )
        parts: List[str] = []
        for tag, cn in primal_order:
            exact = palette.exact_counts.get(tag)
            if exact is not None:
                parts.append(f"{cn}={exact}")
            elif tag in palette.in_stock_set:
                parts.append(f"{cn}>=1")
            elif tag in palette.discovered_set:
                parts.append(f"{cn}=0")
            else:
                parts.append(f"{cn}=未见")
        return "6原初库存: " + ", ".join(parts)

    def _run_synthesize_worker(
        self,
        hwnd: int,
        target_tag: str,
        qty: int,
        target_is_total: bool,
    ) -> None:
        abort_ctrl = AbortController(cancel_event=self._cancel_event, target_hwnd=hwnd, check_focus=True)
        self._active_abort = abort_ctrl
        try:
            t_start = time.perf_counter()
            geom, _scan_geom, _img = self._capture_and_locate_table(
                hwnd, move_cursor_idle=True, abort_ctrl=abort_ctrl, require_note=False
            )
            graph = AspectGraph(self.assets.aspects)
            automator = ResearchAutomator(
                hwnd, geom, self.assets, preset_name=self.var_speed.get(), log_cb=self.log
            )

            palette: Optional[PaletteState] = None
            used_cache = False
            if bool(self.var_reuse_palette_cache.get()) and self.cached_palette is not None:
                verified = automator.verify_cached_palette(self.cached_palette, abort_ctrl)
                if verified is not None:
                    t_batches, t_miss_p, t_miss_u = graph.plan_target_synthesis(
                        target_tag, qty, verified.stock_map, target_is_total=target_is_total
                    )
                    needed_tags = {b.comp1 for b in t_batches} | {b.comp2 for b in t_batches}
                    if (
                        not t_miss_p
                        and not t_miss_u
                        and all((t in verified.tag_to_index) and (verified.stock_map.get(t, 0) > 2) for t in needed_tags)
                    ):
                        palette = verified
                        used_cache = True
                        self.log("命中要素盘缓存，跳过全量翻页", "ok")
                    else:
                        self.log("缓存库存偏低或含未索引要素，刷新扫描...", "info")
                else:
                    self.log("要素盘已变化，重新扫描...", "info")

            if palette is None:
                palette = automator.scan_full_palette(abort_ctrl)

            self.log(self._format_primal_stock_summary(palette), "info")
            self.last_geom = geom
            self.last_palette = palette
            self.cached_palette = palette

            cn_target = self.assets.aspects[target_tag].short_cn if target_tag in self.assets.aspects else target_tag
            batches, miss_p, miss_u = graph.plan_target_synthesis(
                target_tag, qty, palette.stock_map, target_is_total=target_is_total
            )

            if miss_p:
                unreadable_in_stock = [
                    t for t in miss_p if (t in palette.in_stock_set) and (palette.exact_counts.get(t) is None)
                ]
                if len(unreadable_in_stock) == len(miss_p):
                    boosted_pool = dict(palette.stock_map)
                    for t in unreadable_in_stock:
                        boosted_pool[t] = max(boosted_pool.get(t, 0), 99999)
                    b2, mp2, mu2 = graph.plan_target_synthesis(
                        target_tag, qty, boosted_pool, target_is_total=target_is_total
                    )
                    if not mp2 and not mu2:
                        names = "/".join(
                            self.assets.aspects[t].short_cn if t in self.assets.aspects else t
                            for t in unreadable_in_stock
                        )
                        self.log(
                            f"提示: 原初 [{names}] 未能精确读取数值，按已有库存尝试合成（耗尽将自动安全停止）",
                            "warn",
                        )
                        batches, miss_p, miss_u = b2, mp2, mu2

            if miss_u:
                u_desc = ", ".join(
                    f"{self.assets.aspects[t].short_cn if t in self.assets.aspects else t}×{c}"
                    for t, c in sorted(miss_u.items())
                )
                self.log(f"无法完成合成：缺少无配方要素（{u_desc}）", "err")
                return

            if miss_p:
                p_desc = ", ".join(
                    f"{self.assets.aspects[t].short_cn if t in self.assets.aspects else t} 缺{c}"
                    for t, c in sorted(miss_p.items())
                )
                self.log(f"原初要素不足，无法合成目标数量（{p_desc}）", "err")
                return

            if not batches:
                have = palette.exact_counts.get(target_tag)
                if have is not None:
                    self.log(f"当前 [{cn_target}] 已有库存 {have}，已满足目标总数 {qty}，无需合成", "ok")
                elif target_tag in palette.in_stock_set:
                    self.log(
                        f"当前 [{cn_target}] 已有库存（估算≥{palette.stock_map.get(target_tag, 64)}），无需补足至 {qty}",
                        "ok",
                    )
                return

            step_desc = " → ".join(
                f"{self.assets.aspects[b.result].short_cn if b.result in self.assets.aspects else b.result}×{b.count}"
                for b in batches
            )
            self.log(f"合成计划 ({len(batches)} 批): {step_desc}", "info")

            palette = automator.execute_synthesis(batches, palette, abort_ctrl)
            self.cached_palette = palette
            self.last_palette = palette
            elapsed = time.perf_counter() - t_start
            cache_note = "（缓存命中）" if used_cache else ""
            crafted_total = sum(b.count for b in batches if b.result == target_tag)
            self.log(f"定向合成完成！新增 {cn_target} ×{crafted_total}，总耗时 {elapsed:.2f}s {cache_note}", "ok")
        except AutomationAborted as exc:
            self.log(str(exc), "warn")
        except Exception as exc:
            self.log(f"定向合成出错: {exc}", "err")
        finally:
            self._active_abort = None
            with self._worker_lock:
                self._worker_running = False
            self._set_run_state(False)

    def _run_auto_solve_worker(self, hwnd: int, override_board: Optional[BoardScanResult]) -> None:
        abort_ctrl = AbortController(cancel_event=self._cancel_event, target_hwnd=hwnd, check_focus=True)
        self._active_abort = abort_ctrl
        try:
            t_start = time.perf_counter()
            if override_board is not None and self.last_geom is not None:
                geom, board = self.last_geom, override_board
                self.log("使用人工修正后的棋盘执行解题...", "info")
            else:
                geom, board = self._capture_and_scan_table_and_board(
                    hwnd, move_cursor_idle=True, abort_ctrl=abort_ctrl
                )

            automator = ResearchAutomator(
                hwnd, geom, self.assets, preset_name=self.var_speed.get(), log_cb=self.log
            )

            palette: Optional[PaletteState] = None
            plan: Optional[SolvePlan] = None
            used_cache = False

            if bool(self.var_reuse_palette_cache.get()) and self.cached_palette is not None:
                verified = automator.verify_cached_palette(self.cached_palette, abort_ctrl)
                if verified is not None:
                    trial_plan = self._solve_current_board(board, verified)
                    needed_tags = set(trial_plan.required_counts.keys())
                    for b in trial_plan.craft_steps:
                        needed_tags.add(b.comp1)
                        needed_tags.add(b.comp2)
                    low_or_missing = (
                        not trial_plan.success
                        or bool(trial_plan.missing_primals)
                        or any(
                            (t not in verified.tag_to_index) or (verified.stock_map.get(t, 0) <= 2)
                            for t in needed_tags
                        )
                    )
                    if not low_or_missing:
                        palette = verified
                        plan = trial_plan
                        used_cache = True
                        self.log("命中要素盘缓存，跳过全量翻页", "ok")
                    else:
                        self.log("缓存库存偏低或含未索引要素，刷新扫描...", "info")
                else:
                    self.log("要素盘已变化，重新扫描...", "info")

            if palette is None or plan is None:
                palette = automator.scan_full_palette(abort_ctrl)
                self.log(self._format_primal_stock_summary(palette), "info")
                plan = self._solve_current_board(board, palette)
            else:
                self.log(self._format_primal_stock_summary(palette), "info")

            self.last_geom = geom
            self.last_board = board
            self.last_palette = palette
            self.cached_palette = palette
            self.last_plan = plan

            if not plan.success:
                self.root.after(0, lambda: self.overlay.show_plan(hwnd, geom, board, plan, self.assets))
                return

            if plan.missing_primals:
                miss_desc = ", ".join(
                    f"{self.assets.aspects[t].short_cn if t in self.assets.aspects else t} 缺{cnt}"
                    for t, cnt in sorted(plan.missing_primals.items())
                )
                self.log(f"原初要素不足（{miss_desc}），已切换为浮层指引模式", "err")
                self.root.after(0, lambda: self.overlay.show_plan(hwnd, geom, board, plan, self.assets))
                return

            palette = automator.execute_plan(
                plan=plan,
                palette=palette,
                abort_ctrl=abort_ctrl,
                auto_synthesize=bool(self.var_auto_synth.get()),
            )
            self.cached_palette = palette
            self.last_palette = palette
            elapsed = time.perf_counter() - t_start
            cache_note = "（缓存命中）" if used_cache else ""
            self.log(f"全部完成！总耗时 {elapsed:.2f}s {cache_note}", "ok")
        except AutomationAborted as exc:
            self.log(str(exc), "warn")
        except Exception as exc:
            self.log(f"自动解题出错: {exc}", "err")
        finally:
            self._active_abort = None
            with self._worker_lock:
                self._worker_running = False
            self._set_run_state(False)

    # -------------------------------------------------------------------------
    # Interactive Board Inspector Pop-up
    # -------------------------------------------------------------------------

    def open_board_inspector(self) -> None:
        if self.last_board is None or self.last_geom is None:
            messagebox.showinfo(
                "尚未扫描棋盘",
                "请先按 F7 或点击 [显示路线浮层 F7] 扫描一次研究台棋盘，再打开核对窗口。",
                parent=self.root,
            )
            return

        def _on_resolve(corrected: BoardScanResult) -> None:
            self.last_board = corrected
            plan = self._solve_current_board(corrected, self.last_palette)
            self.last_plan = plan
            if self.last_geom is not None:
                self.overlay.show_plan(self.selected_hwnd, self.last_geom, corrected, plan, self.assets)

        def _on_execute(corrected: BoardScanResult) -> None:
            self.last_board = corrected
            self.trigger_auto_solve_mode(override_board=corrected)

        BoardInspectorDialog(self.root, self.last_board, self.assets, _on_resolve, _on_execute)

    def _on_close(self) -> None:
        self._persist_options()
        self.trigger_stop_and_clear()
        self.root.destroy()


def run_app() -> None:
    root = tk.Tk()
    TC4ExternalApp(root)
    root.mainloop()
