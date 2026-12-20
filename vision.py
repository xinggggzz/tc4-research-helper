"""
vision.py - High-Accuracy, High-Speed Computer Vision Pipeline for Vanilla & Modded TC4 Research Table.

Pure Python + Pillow (optional numpy acceleration if present, zero extra dependencies required):
1. Fractional DPI-Aware Table Locator (`locate_research_table`):
   - Supports exact integer MC scales (1..6) AND Windows DWM DPI-stretched fractional scales
     (1.25x, 1.5x, 2.5x, 3.75x, 4.5x, ...) using exact ScaledResolution centered math +
     sub-pixel coordinate & scale hill-climbing (<0.5px error).
2. 32x32 High-Res & Pulsing-Orb-Immune Board Scanner (`scan_board`):
   - Two-stage coarse-to-fine pruning (8x8 -> Top-14 -> 32x32 when scale >= 1.8, else 16x16).
   - 3-term orb-immune scoring:
     (1) Opaque-core RGB L1 + Chroma/Hue error (alpha >= 225, 0% orb bleed-through),
     (2) 2D Spatial Gradient Normalized Cross-Correlation (`grad_ncc`, immune to smooth pulsing orbs),
     (3) Composite-diff silhouette match, plus +/-1px sub-pixel alignment polish.
   - Separates holes, empty hexes, decorative fading runes (zero wasted 150ms sleep),
     root terminals, and player-placed hexes (colored & disconnected monochrome).
3. Fast Incremental Palette Scanner + Soft-Viterbi Alphabetical DP (`scan_palette_page`):
   - Supports `cols_to_scan=(4,)` for 5x faster incremental right-column scanning.
   - Uses 32x32 templates when scale >= 1.8 with exact detected digit & sparkle pixel masking.
   - Keeps Top-12 candidates per slot and solves globally with Soft-Penalty Monotonic DP
     (survives unrecognized addon aspects without breaking the chain, zero duplicate tags).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

from assets_manager import (
    MC_DIGIT_BITMAPS,
    MC_UNICODE_DIGIT_BITMAPS,
    AspectTemplate,
    AssetsManager,
    alpha_composite_rgb_bytes,
)

# =============================================================================
# Verified TC4 GuiResearchTable Constants (from bytecode)
# =============================================================================

GUI_WIDTH = 255
GUI_HEIGHT = 255

HEX_SIZE = 9
HEX_ORIGIN_X = 169.0
HEX_ORIGIN_Y = 83.0
SQRT3 = math.sqrt(3.0)

PARCHMENT_X = 94
PARCHMENT_Y = 8
PARCHMENT_W = 150
PARCHMENT_H = 150

PALETTE_X = 10
PALETTE_Y = 40
PALETTE_COLS = 5
PALETTE_ROWS = 5
PALETTE_SLOT_SIZE = 16

LEFT_ARROW_RECT = (27, 121, 51, 129)    # 24x8, center (39, 125)
RIGHT_ARROW_RECT = (51, 121, 75, 129)   # 24x8, center (63, 125)
LEFT_ARROW_CENTER = (39.0, 125.0)
RIGHT_ARROW_CENTER = (63.0, 125.0)

SELECT1_DRAW_RECT = (13, 139, 29, 155)  # drawn at (10+3, 40+99)
SELECT2_DRAW_RECT = (71, 139, 87, 155)  # drawn at (10+61, 40+99)
SELECT1_DROP_CENTER = (20.0, 146.0)     # drop hitbox [-16,+16) around (20,146)
SELECT2_DROP_CENTER = (79.0, 146.0)     # drop hitbox [-16,+16) around (79,146)
SELECT1_CLEAR_CENTER = (19.0, 145.0)    # click hitbox [11..27, 137..153)
SELECT2_CLEAR_CENTER = (79.0, 145.0)    # click hitbox [71..87, 137..153)
COMBINE_BTN_CENTER = (51.0, 147.0)      # hitbox [35..67, 139..155)
SAFE_IDLE_GUI_POS = (248.0, 10.0)       # outside parchment & palette (no hover highlight/tooltip)

ALL_CANDIDATE_HEXES: Tuple[Tuple[int, int], ...] = tuple(
    (q, r)
    for q in range(-4, 5)
    for r in range(-4, 5)
    if max(abs(q), abs(r), abs(q + r)) <= 4
)


def hex_distance(q1: int, r1: int, q2: int = 0, r2: int = 0) -> int:
    dq = q1 - q2
    dr = r1 - r2
    return (abs(dq) + abs(dr) + abs(dq + dr)) // 2


def hex_to_gui_center(q: int, r: int) -> Tuple[float, float]:
    """Exact HexUtils$Hex.toPixel(9) translated by (169, 83)."""
    px = HEX_SIZE * 1.5 * q
    py = HEX_SIZE * SQRT3 * (r + q * 0.5)
    return (HEX_ORIGIN_X + px, HEX_ORIGIN_Y + py)


# =============================================================================
# Data Models
# =============================================================================

@dataclass
class TableGeometry:
    """
    Floating-point Research Table geometry in physical client pixels.
    Supports both integer MC GUI scales (1..6) and Windows DPI-stretched fractional scales
    (e.g. 1.25x, 1.5x, 2.5x, 3.75x) while retaining backward-compatible .gx/.gy/.scale properties.
    """
    client_left: int
    client_top: int
    client_width: int
    client_height: int
    origin_x: float
    origin_y: float
    scale_x: float
    scale_y: float
    confidence: float
    has_note: bool = True

    @property
    def scale(self) -> float:
        s = 0.5 * (self.scale_x + self.scale_y)
        rs = round(s)
        return float(rs) if abs(s - rs) < 0.02 else round(s, 4)

    @property
    def gx(self) -> int:
        return int(round(self.origin_x / max(1e-6, self.scale_x)))

    @property
    def gy(self) -> int:
        return int(round(self.origin_y / max(1e-6, self.scale_y)))

    def gui_to_client(self, ux: float, uy: float) -> Tuple[float, float]:
        return (self.origin_x + ux * self.scale_x, self.origin_y + uy * self.scale_y)

    def gui_to_screen(self, ux: float, uy: float) -> Tuple[int, int]:
        cx, cy = self.gui_to_client(ux, uy)
        return (int(round(self.client_left + cx)), int(round(self.client_top + cy)))


@dataclass
class HexCellScan:
    q: int
    r: int
    cell_type: str  # "hole", "empty", "root", "placed"
    aspect_tag: Optional[str] = None
    confidence: float = 1.0
    is_monochrome: bool = False
    candidates: List[Tuple[str, float]] = field(default_factory=list)


@dataclass
class BoardScanResult:
    cells: Dict[Tuple[int, int], HexCellScan]
    valid_hexes: List[Tuple[int, int]]
    roots: Dict[Tuple[int, int], str]
    placed: Dict[Tuple[int, int], str]
    unknown_roots: List[Tuple[int, int]]
    low_confidence_cells: List[HexCellScan]
    estimated_radius: int
    ambiguous_rune_cells: List[Tuple[int, int]] = field(default_factory=list)


@dataclass
class PaletteSlotScan:
    col: int
    row: int
    slot_index_in_page: int  # 0..24 (column-major)
    empty: bool
    aspect_tag: Optional[str] = None
    in_stock: bool = False
    stock_count: Optional[int] = None  # OCR count if cleanly readable, else None
    has_bonus: bool = False
    confidence: float = 1.0
    candidates: List[Tuple[str, float, bool]] = field(default_factory=list)  # (tag, dist, in_stock)


@dataclass
class PalettePageScan:
    slots: List[PaletteSlotScan]
    can_page_left: bool
    can_page_right: bool
    select1_occupied: bool
    select2_occupied: bool


# =============================================================================
# Fast Pure-Python Pixel & Sampling Helpers
# =============================================================================

def _mae_bytes(a: bytes | Sequence[int], b: bytes | Sequence[int]) -> float:
    n = len(a)
    if n == 0:
        return 255.0
    total = 0
    for i in range(n):
        d = a[i] - b[i]
        total += d if d >= 0 else -d
    return total / n


def _is_nearly_int(v: float, tol: float = 1e-3) -> bool:
    return abs(v - round(v)) <= tol


def _extract_gui_1x_float(
    img: Image.Image,
    ox: float,
    oy: float,
    sx: float,
    sy: float,
) -> Image.Image:
    """Extract the 255x255 GuiResearchTable area at arbitrary floating-point origin & scale with area-exact BOX."""
    x1 = ox + GUI_WIDTH * sx
    y1 = oy + GUI_HEIGHT * sy
    if ox < 0.0 or oy < 0.0 or x1 > img.width or y1 > img.height:
        return img.transform(
            (GUI_WIDTH, GUI_HEIGHT),
            Image.Transform.EXTENT,
            (ox, oy, x1, y1),
            resample=Image.Resampling.BILINEAR,
        ).convert("RGB")
    resample = Image.Resampling.BOX if (sx >= 1.0 and sy >= 1.0) else Image.Resampling.BILINEAR
    return img.resize((GUI_WIDTH, GUI_HEIGHT), resample=resample, box=(ox, oy, x1, y1)).convert("RGB")


def _extract_gui_patch_sized(
    img: Image.Image,
    geom: TableGeometry,
    ux: float,
    uy: float,
    uw: float,
    uh: float,
    out_w: int,
    out_h: int,
) -> Image.Image:
    """Sub-pixel accurate extraction of GUI rect (ux, uy, uw, uh) resampled to (out_w, out_h)."""
    px0, py0 = geom.gui_to_client(ux, uy)
    px1, py1 = geom.gui_to_client(ux + uw, uy + uh)
    if px0 < 0.0 or py0 < 0.0 or px1 > img.width or py1 > img.height:
        return img.transform(
            (out_w, out_h),
            Image.Transform.EXTENT,
            (px0, py0, px1, py1),
            resample=Image.Resampling.BILINEAR,
        ).convert("RGB")
    rw = px1 - px0
    rh = py1 - py0
    resample = Image.Resampling.BOX if (rw >= out_w and rh >= out_h) else Image.Resampling.BILINEAR
    return img.resize((out_w, out_h), resample=resample, box=(px0, py0, px1, py1)).convert("RGB")


def _extract_gui_patch_hires(
    img: Image.Image,
    geom: TableGeometry,
    ux: float,
    uy: float,
    uw: float,
    uh: float,
) -> Image.Image:
    px0, py0 = geom.gui_to_client(ux, uy)
    px1, py1 = geom.gui_to_client(ux + uw, uy + uh)
    ix0 = max(0, int(round(px0)))
    iy0 = max(0, int(round(py0)))
    ix1 = max(ix0 + 1, int(round(px1)))
    iy1 = max(iy0 + 1, int(round(py1)))
    return img.crop((ix0, iy0, ix1, iy1)).convert("RGB")


# =============================================================================
# 1. Fractional DPI-Aware Research Table Locator
# =============================================================================

# Static anchor boxes: (gui_rect, texture_uv_rect) guaranteed unobstructed on GuiResearchTable
_TABLE_ANCHORS: Tuple[Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]], ...] = (
    ((0, 0, 255, 8), (0, 0, 255, 8)),           # Top wooden border
    ((0, 31, 90, 39), (0, 31, 90, 39)),         # Bar above 5x5 palette
    ((0, 40, 9, 120), (0, 40, 9, 120)),         # Left rim beside palette
    ((246, 8, 255, 160), (246, 8, 255, 160)),   # Right rim beside parchment
    ((94, 159, 255, 167), (94, 159, 255, 167)), # Bottom rim below parchment
    ((40, 167, 224, 174), (0, 166, 184, 173)),  # Inventory top frame (drawn from UV 0,166)
)


def _score_table_candidate_float(
    img: Image.Image,
    ox: float,
    oy: float,
    sx: float,
    sy: float,
    anchor_refs: Sequence[Tuple[Tuple[int, int, int, int], Tuple[int, ...], Tuple[int, ...]]],
    parch_refs: Optional[Tuple[bytes, bytes]],
) -> Tuple[float, float, bool]:
    """
    Return (confidence in [0,1], avg_mae, has_note).
    Scores ONLY strictly opaque pixels (alpha >= 250) of guiresearchtable2.png frame anchors,
    making table localization 100% immune to whatever 3D Minecraft world sits behind transparent borders!
    """
    w, h = img.size
    if ox < -2.0 or oy < -2.0 or ox + GUI_WIDTH * sx > w + 2.0 or oy + GUI_HEIGHT * sy > h + 2.0:
        return 0.0, 255.0, False

    gui_1x = _extract_gui_1x_float(img, ox, oy, sx, sy)
    err_sum = 0.0
    weight_sum = 0
    for g_rect, opaque_idx, ref_rgb in anchor_refs:
        obs_b = gui_1x.crop(g_rect).tobytes()
        ae = 0
        for k, idx in enumerate(opaque_idx):
            o = idx * 3
            rk = k * 3
            dr = obs_b[o] - ref_rgb[rk]
            dg = obs_b[o + 1] - ref_rgb[rk + 1]
            db = obs_b[o + 2] - ref_rgb[rk + 2]
            ae += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
        err_sum += ae
        weight_sum += len(opaque_idx) * 3
    avg_mae = err_sum / max(1, weight_sum)
    confidence = max(0.0, min(1.0, 1.0 - avg_mae / 65.0))

    has_note = False
    if parch_refs is not None:
        p_obs1 = gui_1x.crop((97, 11, 113, 23)).tobytes()
        p_obs2 = gui_1x.crop((226, 11, 241, 23)).tobytes()
        p_mae = 0.5 * (_mae_bytes(p_obs1, parch_refs[0]) + _mae_bytes(p_obs2, parch_refs[1]))
        has_note = p_mae < 34.0
    return confidence, avg_mae, has_note


def locate_research_table(
    img: Image.Image,
    assets: AssetsManager,
    client_left: int = 0,
    client_top: int = 0,
    force_scale: Optional[float] = None,
    min_confidence: float = 0.55,
) -> Optional[TableGeometry]:
    """
    Locate vanilla/modded TC4 GuiResearchTable in a Minecraft client screenshot.
    Tests both exact integer MC scales (1..6) AND Windows DPI-stretched fractional scales
    (gui_s * dpi for dpi in {1.0, 1.25, 1.5, 1.75, 2.0}), followed by sub-pixel coordinate
    & scale hill-climbing (<0.5px error even on 125%/150% DPI laptops!).
    """
    if assets.gui_research_table is None:
        raise RuntimeError("缺少 guiresearchtable2.png 贴图资源，请先从 Thaumcraft.jar 加载资源")

    w, h = img.size
    gui_ref_rgba = assets.gui_research_table.convert("RGBA")
    anchor_refs: List[Tuple[Tuple[int, int, int, int], Tuple[int, ...], Tuple[int, ...]]] = []
    for g_rect, uv_rect in _TABLE_ANCHORS:
        raw = gui_ref_rgba.crop(uv_rect).tobytes()
        n_px = len(raw) // 4
        op_idx: List[int] = []
        op_rgb: List[int] = []
        for i in range(n_px):
            o = i * 4
            if raw[o + 3] >= 250:
                op_idx.append(i)
                op_rgb.extend((raw[o], raw[o + 1], raw[o + 2]))
        if op_idx:
            anchor_refs.append((g_rect, tuple(op_idx), tuple(op_rgb)))

    parch_refs: Optional[Tuple[bytes, bytes]] = None
    if assets.parchment3 is not None:
        pr = assets.parchment3.convert("RGB")
        parch_refs = (
            pr.crop((3, 3, 19, 15)).tobytes(),
            pr.crop((132, 3, 147, 15)).tobytes(),
        )

    dpi_factors = (1.0, 1.25, 1.5, 1.75, 2.0)
    if force_scale and force_scale > 0:
        if _is_nearly_int(float(force_scale)):
            gui_scales = [int(round(float(force_scale)))]
            candidate_pairs = [(gs, dpi) for gs in gui_scales for dpi in dpi_factors]
        else:
            candidate_pairs = [(float(force_scale), 1.0)]
    else:
        gui_scales = [2, 3, 4, 1, 5, 6]
        candidate_pairs = [(gs, dpi) for gs in gui_scales for dpi in dpi_factors]

    # Build deduplicated candidate list (ox, oy, sx, sy)
    candidates: List[Tuple[float, float, float, float]] = []

    def _add_cand(ox: float, oy: float, sx: float, sy: float) -> None:
        if ox < -2.0 or oy < -2.0 or ox + GUI_WIDTH * sx > w + 2.0 or oy + GUI_HEIGHT * sy > h + 2.0:
            return
        for ex, ey, esx, esy in candidates:
            if abs(ox - ex) < 0.45 and abs(oy - ey) < 0.45 and abs(sx - esx) < 0.015 and abs(sy - esy) < 0.015:
                return
        candidates.append((ox, oy, sx, sy))

    for gs, dpi in candidate_pairs:
        sx = float(gs) * dpi
        sy = float(gs) * dpi
        if GUI_WIDTH * sx > w + 2.5 or GUI_HEIGHT * sy > h + 2.5:
            continue
        # Exact MC 1.7.10 ScaledResolution under Windows DWM DPI stretch
        logical_w = max(1, int(round(w / dpi)))
        logical_h = max(1, int(round(h / dpi)))
        # Actual effective stretch factor (handles +/-1px DWM rounding on logical size)
        eff_dpi_x = w / logical_w if dpi != 1.0 else 1.0
        eff_dpi_y = h / logical_h if dpi != 1.0 else 1.0
        sw = math.ceil(logical_w / gs)
        sh = math.ceil(logical_h / gs)
        gx0 = (sw - GUI_WIDTH) // 2
        gy0 = (sh - GUI_HEIGHT) // 2
        if gx0 >= 0 and gy0 >= 0:
            _add_cand(gx0 * gs * eff_dpi_x, gy0 * gs * eff_dpi_y, gs * eff_dpi_x, gs * eff_dpi_y)
            if dpi != 1.0:
                _add_cand(gx0 * sx, gy0 * sy, sx, sy)
        # Centered fallback
        _add_cand((w - GUI_WIDTH * sx) * 0.5, (h - GUI_HEIGHT * sy) * 0.5, sx, sy)

    if not candidates:
        return None

    scored: List[Tuple[float, float, bool, float, float, float, float]] = []
    for ox, oy, sx, sy in candidates:
        conf, avg_mae, has_note = _score_table_candidate_float(img, ox, oy, sx, sy, anchor_refs, parch_refs)
        scored.append((avg_mae, conf, has_note, ox, oy, sx, sy))

    scored.sort(key=lambda t: t[0])
    best_mae, best_conf, best_note, best_ox, best_oy, best_sx, best_sy = scored[0]

    # If not already an exact near-zero-error lock (avg_mae < 1.2), refine top candidates with hill-climbing
    already_locked = best_mae < 1.2
    if not already_locked and best_conf >= 0.30:
        seeds = [scored[0]]
        if len(scored) > 1 and scored[1][0] < scored[0][0] + 6.0:
            seeds.append(scored[1])
        for s_mae, s_conf, s_note, ox, oy, sx, sy in seeds:
            if s_conf < 0.30:
                continue
            cur_mae, cur_conf, cur_note = s_mae, s_conf, s_note
            cur_ox, cur_oy, cur_sx, cur_sy = ox, oy, sx, sy

            pos_steps = (0.5, 0.25) if cur_mae < 4.5 else (2.0, 1.0, 0.5, 0.25)
            scale_steps = (0.008, 0.003) if cur_mae < 4.5 else (0.025, 0.008, 0.003)

            # Stage 1: Coordinate refinement (origin_x, origin_y)
            for step in pos_steps:
                improved = True
                iters = 0
                while improved and iters < 5:
                    improved = False
                    iters += 1
                    for dx, dy in ((-step, 0.0), (step, 0.0), (0.0, -step), (0.0, step)):
                        c, m, hn = _score_table_candidate_float(
                            img, cur_ox + dx, cur_oy + dy, cur_sx, cur_sy, anchor_refs, parch_refs
                        )
                        if m + 0.04 < cur_mae:
                            cur_mae, cur_conf, cur_note = m, c, hn
                            cur_ox += dx
                            cur_oy += dy
                            improved = True

            # Stage 2: Coupled scale refinement (keep table center stationary while tuning scale)
            for s_step in scale_steps:
                improved = True
                iters = 0
                while improved and iters < 4:
                    improved = False
                    iters += 1
                    for ds in (-s_step, s_step):
                        nsx = cur_sx + ds
                        nsy = cur_sy + ds
                        nox = cur_ox - ds * (GUI_WIDTH * 0.5)
                        noy = cur_oy - ds * (GUI_HEIGHT * 0.5)
                        c, m, hn = _score_table_candidate_float(
                            img, nox, noy, nsx, nsy, anchor_refs, parch_refs
                        )
                        if m + 0.04 < cur_mae:
                            cur_mae, cur_conf, cur_note = m, c, hn
                            cur_ox, cur_oy, cur_sx, cur_sy = nox, noy, nsx, nsy
                            improved = True

            # Stage 3: Independent X/Y fine scale + micro-position polish
            for s_step in (0.004, 0.002):
                for dsx, dsy in ((-s_step, 0.0), (s_step, 0.0), (0.0, -s_step), (0.0, s_step)):
                    nsx = cur_sx + dsx
                    nsy = cur_sy + dsy
                    nox = cur_ox - dsx * (GUI_WIDTH * 0.5)
                    noy = cur_oy - dsy * (GUI_HEIGHT * 0.5)
                    c, m, hn = _score_table_candidate_float(
                        img, nox, noy, nsx, nsy, anchor_refs, parch_refs
                    )
                    if m + 0.04 < cur_mae:
                        cur_mae, cur_conf, cur_note = m, c, hn
                        cur_ox, cur_oy, cur_sx, cur_sy = nox, noy, nsx, nsy

            for step in (0.25,):
                for dx, dy in ((-step, 0.0), (step, 0.0), (0.0, -step), (0.0, step)):
                    c, m, hn = _score_table_candidate_float(
                        img, cur_ox + dx, cur_oy + dy, cur_sx, cur_sy, anchor_refs, parch_refs
                    )
                    if m + 0.04 < cur_mae:
                        cur_mae, cur_conf, cur_note = m, c, hn
                        cur_ox += dx
                        cur_oy += dy

            if cur_mae < best_mae:
                best_mae, best_conf, best_note = cur_mae, cur_conf, cur_note
                best_ox, best_oy, best_sx, best_sy = cur_ox, cur_oy, cur_sx, cur_sy

    if best_conf < min_confidence:
        return None

    return TableGeometry(
        client_left=client_left,
        client_top=client_top,
        client_width=w,
        client_height=h,
        origin_x=best_ox,
        origin_y=best_oy,
        scale_x=best_sx,
        scale_y=best_sy,
        confidence=best_conf,
        has_note=best_note,
    )


# =============================================================================
# 2. 32x32 High-Res & Pulsing-Orb-Immune Board Scanner (61 Axial Hexes)
# =============================================================================

class _BoardMatcherContext:
    """Precomputed masks & multi-res orb/hex1 textures for fast, orb-immune board scanning."""

    def __init__(self, assets: AssetsManager):
        self.assets = assets
        self.hex1_alpha_16 = assets.hex1_alpha_16 if len(assets.hex1_alpha_16) == 256 else (0,) * 256
        self.hex1_alpha_32 = assets.hex1_alpha_32 if len(assets.hex1_alpha_32) == 1024 else (0,) * 1024
        self.hex2_rgb_16 = assets.hex2_rgb_16 if len(assets.hex2_rgb_16) == 256 * 3 else ()
        self.hex2_alpha_16 = assets.hex2_alpha_16 if len(assets.hex2_alpha_16) == 256 else ()

        # 16x16 ring/inner/outer masks for rapid empty/hole/rune/hex2-hover classification
        self.ring_indices_16 = tuple(i for i in range(256) if self.hex1_alpha_16[i] >= 55)
        self.ring_indices_32 = tuple(i for i in range(1024) if self.hex1_alpha_32[i] >= 55)
        self.hex2_ring_indices_16 = tuple(
            i for i in range(256) if self.hex2_alpha_16 and self.hex2_alpha_16[i] >= 50
        )
        self.hex2_center_indices_16 = tuple(
            y * 16 + x
            for y in range(16)
            for x in range(16)
            if (not self.hex2_alpha_16 or self.hex2_alpha_16[y * 16 + x] < 15)
            and (x - 7.5) ** 2 + (y - 7.5) ** 2 <= 22.0
        )

        inner = []
        for y in range(16):
            for x in range(16):
                idx = y * 16 + x
                if self.hex1_alpha_16[idx] < 35 and (x - 7.5) ** 2 + (y - 7.5) ** 2 <= 32.0:
                    inner.append(idx)
        self.inner_indices_16 = tuple(inner)

        # Outer band outside the 10x10 [-5,+5] drawRune box
        self.outer_band_16 = tuple(
            y * 16 + x
            for y in range(16)
            for x in range(16)
            if x < 2 or x > 13 or y < 2 or y > 13
        )

        # Average drawOrb sprite (neutral pastel midpoint 216) at 16x16 and 32x32
        if assets.particles_orb_32 is not None:
            ob32 = assets.particles_orb_32.tobytes()
            self.orb_rgb_32 = tuple((ob32[i * 4 + c] * 216) // 255 for i in range(1024) for c in range(3))
            self.orb_alpha_32 = tuple(ob32[i * 4 + 3] for i in range(1024))
        else:
            self.orb_rgb_32 = (216, 216, 216) * 1024
            self.orb_alpha_32 = tuple(
                max(0, int(220 * (1.0 - math.hypot(x - 15.5, y - 15.5) / 16.0)))
                for y in range(32)
                for x in range(32)
            )

        if assets.particles_orb_16 is not None:
            ob16 = assets.particles_orb_16.tobytes()
            self.orb_rgb_16 = tuple((ob16[i * 4 + c] * 216) // 255 for i in range(256) for c in range(3))
            self.orb_alpha_16 = tuple(ob16[i * 4 + 3] for i in range(256))
        else:
            self.orb_rgb_16 = (216, 216, 216) * 256
            self.orb_alpha_16 = tuple(
                max(0, int(220 * (1.0 - math.hypot(x - 7.5, y - 7.5) / 8.0)))
                for y in range(16)
                for x in range(16)
            )

        self.unknown_alpha_16 = tuple(assets.unknown_16.tobytes()[3::4]) if assets.unknown_16 is not None else ()
        self.unknown_alpha_32 = tuple(assets.unknown_32.tobytes()[3::4]) if assets.unknown_32 is not None else ()


def _sample_parchment_patch(parchment_rgb: Image.Image, cx: float, cy: float, sz: int) -> Tuple[int, ...]:
    """Sub-pixel aligned sz x sz parchment3.png background at GUI hex center (cx, cy)."""
    x0 = cx - 8.0 - PARCHMENT_X
    y0 = cy - 8.0 - PARCHMENT_Y
    patch = parchment_rgb.transform(
        (sz, sz),
        Image.Transform.EXTENT,
        (x0, y0, x0 + 16.0, y0 + 16.0),
        resample=Image.Resampling.BILINEAR,
    )
    return tuple(patch.tobytes())


def _compute_luma_grad(vals: Sequence[float], sz: int) -> Tuple[List[float], List[float], float]:
    """Compute 2D central-difference gradient (gx, gy) and L2 norm of a sz x sz scalar grid."""
    n = sz * sz
    gx = [0.0] * n
    gy = [0.0] * n
    sq = 0.0
    for y in range(1, sz - 1):
        row = y * sz
        up = row - sz
        dn = row + sz
        for x in range(1, sz - 1):
            i = row + x
            dx = vals[i + 1] - vals[i - 1]
            dy = vals[dn + x] - vals[up + x]
            gx[i] = dx
            gy[i] = dy
            sq += dx * dx + dy * dy
    return gx, gy, math.sqrt(sq)


def _crop_shifted_32_from_34(obs_34: Sequence[int], dx: int, dy: int) -> Tuple[int, ...]:
    """Extract a 32x32 flat RGB tuple from a 34x34 flat RGB tuple shifted by (dx, dy) in {-1, 0, +1}."""
    x0 = 1 + dx
    y0 = 1 + dy
    out: List[int] = []
    stride = 34 * 3
    row_len = 32 * 3
    for y in range(32):
        start = (y0 + y) * stride + x0 * 3
        out.extend(obs_34[start: start + row_len])
    return tuple(out)


def _stage1_coarse_prune_board(
    obs_8: Sequence[int],
    parch_8: Sequence[int],
    templates: Dict[str, AspectTemplate],
    top_k_color: int = 14,
    top_k_mono: int = 10,
) -> Tuple[List[str], List[str]]:
    """
    Fast Stage-1 8x8 coarse pruning for board hexes (~4x speedup when 48+ templates exist).
    Always retains semi-transparent templates (e.g., spiritus) so recall is 100%.
    """
    if len(templates) <= top_k_color + 2:
        all_tags = list(templates.keys())
        return all_tags, all_tags

    # Compute 8x8 observed gradient magnitude vector over |obs - parch|
    obs_diff_8 = [
        0.299 * (obs_8[i * 3] - parch_8[i * 3])
        + 0.587 * (obs_8[i * 3 + 1] - parch_8[i * 3 + 1])
        + 0.114 * (obs_8[i * 3 + 2] - parch_8[i * 3 + 2])
        for i in range(64)
    ]
    obs_g8_x, obs_g8_y, obs_g8_norm = _compute_luma_grad(obs_diff_8, 8)
    obs_g8_abs = [math.hypot(obs_g8_x[i], obs_g8_y[i]) for i in range(64)]
    obs_g8_abs_norm = math.sqrt(sum(v * v for v in obs_g8_abs))

    color_scores: List[Tuple[float, str]] = []
    mono_scores: List[Tuple[float, str]] = []
    always_keep: List[str] = []

    for tag, tpl in templates.items():
        if not tpl.core_is_strict_32 or not tpl.coarse_core_strict_8:
            always_keep.append(tag)
            continue

        c_rgb = tpl.coarse_rgb_8
        c_alpha = tpl.coarse_alpha_8
        c_core = tpl.coarse_core_8

        # Color core error + silhouette edge alignment
        c_err = 0.0
        for idx in c_core:
            b3 = idx * 3
            af = c_alpha[idx] / 255.0
            ia = 1.0 - af
            pr = c_rgb[b3] * af + parch_8[b3] * ia
            pg = c_rgb[b3 + 1] * af + parch_8[b3 + 1] * ia
            pb = c_rgb[b3 + 2] * af + parch_8[b3 + 2] * ia
            c_err += abs(obs_8[b3] - pr) + abs(obs_8[b3 + 1] - pg) + abs(obs_8[b3 + 2] - pb)
        c_err /= max(1, len(c_core) * 3)

        # Coarse gradient overlap (unsigned edge alignment, invariant to orb brightness & sign!)
        g_tpl = tpl.coarse_grad_8
        g_dot = 0.0
        g_mag_sq = 0.0
        if obs_g8_abs_norm > 1e-3 and len(g_tpl) == 128:
            for idx in range(64):
                tm = math.hypot(g_tpl[idx * 2], g_tpl[idx * 2 + 1])
                g_dot += obs_g8_abs[idx] * tm
                g_mag_sq += tm * tm
            g_corr = g_dot / (obs_g8_abs_norm * math.sqrt(g_mag_sq)) if g_mag_sq > 1e-6 else 0.0
        else:
            g_corr = 0.0

        color_scores.append((c_err * (1.20 - 0.35 * g_corr), tag))

        # Monochrome core error (darkening relative to parchment)
        m_err = 0.0
        for idx in c_core:
            b3 = idx * 3
            af = (c_alpha[idx] / 255.0) * 0.528
            ia = 1.0 - af
            pr = 25.0 * af + parch_8[b3] * ia
            pg = 25.0 * af + parch_8[b3 + 1] * ia
            pb = 25.0 * af + parch_8[b3 + 2] * ia
            m_err += abs(obs_8[b3] - pr) + abs(obs_8[b3 + 1] - pg) + abs(obs_8[b3 + 2] - pb)
        m_err /= max(1, len(c_core) * 3)
        mono_scores.append((m_err * (1.20 - 0.35 * g_corr), tag))

    color_scores.sort(key=lambda x: x[0])
    mono_scores.sort(key=lambda x: x[0])

    c_keep = list(always_keep)
    for _, t in color_scores[:top_k_color]:
        if t not in c_keep:
            c_keep.append(t)

    m_keep = list(always_keep)
    for _, t in mono_scores[:top_k_mono]:
        if t not in m_keep:
            m_keep.append(t)

    return c_keep, m_keep


def _score_board_template_3term(
    obs_rgb: Sequence[int],
    obs_gx: Sequence[float],
    obs_gy: Sequence[float],
    obs_g_norm: float,
    bg_rgb: Sequence[int],
    parch_luma: Sequence[float],
    tpl: AspectTemplate,
    sz: int,
    is_root_mode: bool,
    monochrome: bool = False,
) -> float:
    """
    3-Term Pulsing-Orb-Immune Board Template Score (lower = better match):
      1. Opaque-core RGB L1 + Chroma/Hue error (alpha >= 225 -> 0% orb/parchment bleed-through!).
      2. 2D Spatial Gradient NCC (`grad_ncc`) of background-subtracted luminance (immune to smooth
         pulsing orbs, pastel shifts, & additive glow; eliminates small-icon bias).
      3. Composite-diff RGB MAE across full patch (down-weighted on root transparent pixels so
         pulsing orb frames never override icon core & gradient).
    """
    n = sz * sz
    if sz == 32:
        t_rgb = tpl.tinted_rgb_32
        t_alpha = tpl.alpha_32
        m_alpha = tpl.mono_alpha_32
        core_idx = tpl.core_indices_32
        core_strict = tpl.core_is_strict_32
    else:
        t_rgb = tpl.tinted_rgb
        t_alpha = tpl.alpha
        m_alpha = tpl.mono_alpha
        core_idx = tpl.core_indices_16
        core_strict = tpl.core_is_strict_16

    # ---- Term 1: Opaque-Core RGB L1 + Chroma/Hue Error ----
    core_l1 = 0.0
    core_chroma = 0.0
    cn = len(core_idx)
    if cn > 0:
        if not monochrome:
            if core_strict:
                # Strictly opaque pixels (alpha >= 225): direct pure icon color comparison!
                for idx in core_idx:
                    b3 = idx * 3
                    dr = obs_rgb[b3] - t_rgb[b3]
                    dg = obs_rgb[b3 + 1] - t_rgb[b3 + 1]
                    db = obs_rgb[b3 + 2] - t_rgb[b3 + 2]
                    core_l1 += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
                    dm = (dr + dg + db) / 3.0
                    core_chroma += abs(dr - dm) + abs(dg - dm) + abs(db - dm)
            else:
                # Semi-transparent icon (e.g., spiritus): blend against bg_rgb
                for idx in core_idx:
                    b3 = idx * 3
                    af = t_alpha[idx] / 255.0
                    ia = 1.0 - af
                    pr = t_rgb[b3] * af + bg_rgb[b3] * ia
                    pg = t_rgb[b3 + 1] * af + bg_rgb[b3 + 1] * ia
                    pb = t_rgb[b3 + 2] * af + bg_rgb[b3 + 2] * ia
                    dr = obs_rgb[b3] - pr
                    dg = obs_rgb[b3 + 1] - pg
                    db = obs_rgb[b3 + 2] - pb
                    core_l1 += abs(dr) + abs(dg) + abs(db)
                    dm = (dr + dg + db) / 3.0
                    core_chroma += abs(dr - dm) + abs(dg - dm) + abs(db - dm)
        else:
            for idx in core_idx:
                b3 = idx * 3
                af = m_alpha[idx]
                ia = 1.0 - af
                pr = 25.0 * af + bg_rgb[b3] * ia
                pg = 25.0 * af + bg_rgb[b3 + 1] * ia
                pb = 25.0 * af + bg_rgb[b3 + 2] * ia
                dr = obs_rgb[b3] - pr
                dg = obs_rgb[b3 + 1] - pg
                db = obs_rgb[b3 + 2] - pb
                core_l1 += abs(dr) + abs(dg) + abs(db)
                dm = (dr + dg + db) / 3.0
                core_chroma += abs(dr - dm) + abs(dg - dm) + abs(db - dm)

        core_err = (0.68 * core_l1 + 0.32 * core_chroma) / (cn * 3.0)
    else:
        core_err = 60.0

    # ---- Term 2 & 3: Predicted Patch Luminance Diff (for 2D Gradient NCC) + Composite Error ----
    pred_diff = [0.0] * n
    comp_sum = 0.0
    w_sum = 0.0
    bg_w = 0.45 if is_root_mode else 1.0

    if not monochrome:
        for i in range(n):
            a_byte = t_alpha[i]
            b3 = i * 3
            br, bg, bb = bg_rgb[b3], bg_rgb[b3 + 1], bg_rgb[b3 + 2]
            if a_byte == 0:
                pr, pg, pb = br, bg, bb
                w = bg_w
            elif a_byte >= 248:
                pr, pg, pb = t_rgb[b3], t_rgb[b3 + 1], t_rgb[b3 + 2]
                w = 2.6
            else:
                af = a_byte / 255.0
                ia = 1.0 - af
                pr = t_rgb[b3] * af + br * ia
                pg = t_rgb[b3 + 1] * af + bg * ia
                pb = t_rgb[b3 + 2] * af + bb * ia
                w = 2.0 if a_byte >= 120 else 1.1

            pred_diff[i] = (0.299 * pr + 0.587 * pg + 0.114 * pb) - parch_luma[i]

            dr = obs_rgb[b3] - pr
            dg = obs_rgb[b3 + 1] - pg
            db = obs_rgb[b3 + 2] - pb
            err = (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
            comp_sum += err * w
            w_sum += w * 3.0
    else:
        for i in range(n):
            af = m_alpha[i]
            b3 = i * 3
            br, bg, bb = bg_rgb[b3], bg_rgb[b3 + 1], bg_rgb[b3 + 2]
            if af <= 0.001:
                pr, pg, pb = br, bg, bb
                w = 1.0
            else:
                ia = 1.0 - af
                pr = 25.0 * af + br * ia
                pg = 25.0 * af + bg * ia
                pb = 25.0 * af + bb * ia
                w = 2.5 if af >= 0.25 else 1.2

            pred_diff[i] = (0.299 * pr + 0.587 * pg + 0.114 * pb) - parch_luma[i]
            err = abs(obs_rgb[b3] - pr) + abs(obs_rgb[b3 + 1] - pg) + abs(obs_rgb[b3 + 2] - pb)
            comp_sum += err * w
            w_sum += w * 3.0

    comp_err = comp_sum / max(1.0, w_sum)

    # 2D Spatial Gradient Normalized Cross-Correlation over interior [1..sz-2]
    g_dot = 0.0
    pg_sq = 0.0
    for y in range(1, sz - 1):
        row = y * sz
        up = row - sz
        dn = row + sz
        for x in range(1, sz - 1):
            i = row + x
            pdx = pred_diff[i + 1] - pred_diff[i - 1]
            pdy = pred_diff[dn + x] - pred_diff[up + x]
            g_dot += obs_gx[i] * pdx + obs_gy[i] * pdy
            pg_sq += pdx * pdx + pdy * pdy

    if obs_g_norm > 1e-3 and pg_sq > 1e-3:
        grad_ncc = g_dot / (obs_g_norm * math.sqrt(pg_sq))
    else:
        grad_ncc = 0.0
    grad_penalty = 1.0 - max(-0.25, min(1.0, grad_ncc))

    if is_root_mode:
        # On pulsing root hexes, opaque core & 2D spatial gradient dominate over noisy orb background!
        return 0.48 * core_err + 0.20 * comp_err + 38.0 * grad_penalty
    return 0.36 * core_err + 0.36 * comp_err + 30.0 * grad_penalty


def _score_unknown_template(
    obs_rgb: Sequence[int],
    bg_rgb: Sequence[int],
    unknown_alpha: Sequence[int],
) -> float:
    """Score _unknown.png (black at alpha=0.5) on a root cell."""
    n = len(unknown_alpha)
    if n == 0:
        return 999.0
    err_sum = 0.0
    w_sum = 0.0
    for i in range(n):
        af = (unknown_alpha[i] / 255.0) * 0.5
        ia = 1.0 - af
        b3 = i * 3
        pr = bg_rgb[b3] * ia
        pg = bg_rgb[b3 + 1] * ia
        pb = bg_rgb[b3 + 2] * ia
        w = 2.0 if af > 0.15 else 0.7
        err = abs(obs_rgb[b3] - pr) + abs(obs_rgb[b3 + 1] - pg) + abs(obs_rgb[b3 + 2] - pb)
        err_sum += err * w
        w_sum += w * 3.0
    return err_sum / max(1.0, w_sum)


def scan_board(
    frame1: Image.Image,
    geom: TableGeometry,
    assets: AssetsManager,
    frame2: Optional[Image.Image] = None,
    low_conf_threshold: float = 0.56,
) -> BoardScanResult:
    """
    Scan all 61 axial hex cells within radius 4 on the Research Table parchment.
    Uses 32x32 templates + +/-1px sub-pixel alignment when scale >= 1.8 (16x16 otherwise).
    Classifies each cell into: "hole", "empty" (type=0), "root" (type=1), or "placed" (type=2),
    and recognizes the aspect icon on all occupied cells with orb-immune 3-term scoring.
    """
    if assets.parchment3 is None:
        raise RuntimeError("缺少 parchment3.png 贴图资源")

    ctx = _BoardMatcherContext(assets)
    parch_rgb_img = assets.parchment3.convert("RGB")
    use_32 = min(geom.scale_x, geom.scale_y) >= 1.8
    sz = 32 if use_32 else 16
    zero_black_16 = (0, 0, 0) * 256
    zero_black_sz = (0, 0, 0) * (sz * sz)

    cells: Dict[Tuple[int, int], HexCellScan] = {}
    valid_hexes: List[Tuple[int, int]] = []
    roots: Dict[Tuple[int, int], str] = {}
    placed: Dict[Tuple[int, int], str] = {}
    unknown_roots: List[Tuple[int, int]] = []
    low_conf: List[HexCellScan] = []
    ambiguous_runes: List[Tuple[int, int]] = []

    for q, r in ALL_CANDIDATE_HEXES:
        cx, cy = hex_to_gui_center(q, r)
        # Rapid 16x16 extraction for empty/hole/rune gating
        obs16_img = _extract_gui_patch_sized(frame1, geom, cx - 8.0, cy - 8.0, 16.0, 16.0, 16, 16)
        obs16 = tuple(obs16_img.tobytes())

        parch16 = _sample_parchment_patch(parch_rgb_img, cx, cy, 16)
        parch_hex1_16 = alpha_composite_rgb_bytes(zero_black_16, ctx.hex1_alpha_16, parch16, alpha_scale=0.25)

        # ---- Step 1: Ring, inner, and outer-band diagnostics (at 16x16) ----
        ring_err_bare = 0.0
        ring_err_hex1 = 0.0
        ring_dark = 0.0
        for idx in ctx.ring_indices_16:
            b3 = idx * 3
            or_, og, ob = obs16[b3], obs16[b3 + 1], obs16[b3 + 2]
            pr, pg, pb = parch16[b3], parch16[b3 + 1], parch16[b3 + 2]
            hr, hg, hb = parch_hex1_16[b3], parch_hex1_16[b3 + 1], parch_hex1_16[b3 + 2]
            ring_err_bare += abs(or_ - pr) + abs(og - pg) + abs(ob - pb)
            ring_err_hex1 += abs(or_ - hr) + abs(og - hg) + abs(ob - hb)
            ring_dark += 0.299 * (pr - or_) + 0.587 * (pg - og) + 0.114 * (pb - ob)
        rn = max(1, len(ctx.ring_indices_16))
        ring_err_bare /= (rn * 3.0)
        ring_err_hex1 /= (rn * 3.0)
        ring_dark /= rn

        outer_band_mae = 0.0
        for idx in ctx.outer_band_16:
            b3 = idx * 3
            outer_band_mae += (
                abs(obs16[b3] - parch16[b3])
                + abs(obs16[b3 + 1] - parch16[b3 + 1])
                + abs(obs16[b3 + 2] - parch16[b3 + 2])
            )
        outer_band_mae /= max(1, len(ctx.outer_band_16) * 3.0)

        inner_mae = 0.0
        inner_chroma_shift = 0.0
        max_inner_dark = 0.0
        for idx in ctx.inner_indices_16:
            b3 = idx * 3
            or_, og, ob = obs16[b3], obs16[b3 + 1], obs16[b3 + 2]
            pr, pg, pb = parch16[b3], parch16[b3 + 1], parch16[b3 + 2]
            inner_mae += abs(or_ - pr) + abs(og - pg) + abs(ob - pb)
            ol = 0.299 * or_ + 0.587 * og + 0.114 * ob
            pl = 0.299 * pr + 0.587 * pg + 0.114 * pb
            dark = pl - ol
            if dark > max_inner_dark:
                max_inner_dark = dark
            if pr > 10 and pg > 10 and pb > 10:
                k = min(1.0, max(0.0, (or_ / pr + og / pg + ob / pb) / 3.0))
                inner_chroma_shift += (
                    abs(or_ - pr * k) + abs(og - pg * k) + abs(ob - pb * k)
                ) / 3.0
        inn = max(1, len(ctx.inner_indices_16))
        inner_mae /= (inn * 3.0)
        inner_chroma_shift /= inn

        # Bright/blue/pastel orb pixels INSIDE the hex interior (not outer corners where neighbor orbs overlap!)
        orb_blue_px = 0
        orb_bright_px = 0
        for idx in ctx.inner_indices_16:
            b3 = idx * 3
            ob, pb = obs16[b3 + 2], parch16[b3 + 2]
            if ob > pb + 18:
                orb_blue_px += 1
            ol = 0.299 * obs16[b3] + 0.587 * obs16[b3 + 1] + 0.114 * ob
            pl = 0.299 * parch16[b3] + 0.587 * parch16[b3 + 1] + 0.114 * pb
            if ol > pl + 9.0:
                orb_bright_px += 1

        has_hex1_ring = (ring_err_hex1 + 1.0 < ring_err_bare) and (ring_dark >= 5.5)
        has_orb_glow = (orb_blue_px >= 10) or (orb_bright_px >= 10 and inner_chroma_shift >= 5.0)

        # Explicit hovered empty hex (hex2.png additive yellow ring over hex1 + bare parchment center)
        ring_err_hex2 = 999.0
        hex2_center_mae = inner_mae
        has_hex2_ring = False
        has_hex2_hover = False
        if ctx.hex2_ring_indices_16 and ctx.hex2_rgb_16:
            h2_n = len(ctx.hex2_ring_indices_16) * 3.0
            for strength in (0.45, 0.70, 0.95):
                s_err = 0.0
                for idx in ctx.hex2_ring_indices_16:
                    af = (ctx.hex2_alpha_16[idx] / 255.0) * strength
                    b3 = idx * 3
                    pr = parch_hex1_16[b3] + ctx.hex2_rgb_16[b3] * af
                    pg = parch_hex1_16[b3 + 1] + ctx.hex2_rgb_16[b3 + 1] * af
                    pb = parch_hex1_16[b3 + 2] + ctx.hex2_rgb_16[b3 + 2] * af
                    if pr > 255.0:
                        pr = 255.0
                    if pg > 255.0:
                        pg = 255.0
                    if pb > 255.0:
                        pb = 255.0
                    s_err += abs(obs16[b3] - pr) + abs(obs16[b3 + 1] - pg) + abs(obs16[b3 + 2] - pb)
                m_h2 = s_err / h2_n
                if m_h2 < ring_err_hex2:
                    ring_err_hex2 = m_h2

            c_err = 0.0
            for idx in ctx.hex2_center_indices_16:
                b3 = idx * 3
                c_err += (
                    abs(obs16[b3] - parch16[b3])
                    + abs(obs16[b3 + 1] - parch16[b3 + 1])
                    + abs(obs16[b3 + 2] - parch16[b3 + 2])
                )
            hex2_center_mae = c_err / max(1, len(ctx.hex2_center_indices_16) * 3.0)

            has_hex2_ring = (
                ring_dark < 6.0
                and ring_err_bare >= 8.0
                and ring_err_hex2 + 3.0 < ring_err_bare
                and ring_err_hex2 + 2.0 < ring_err_hex1
                and ring_err_hex2 < 24.0
            )
            has_hex2_hover = has_hex2_ring and (hex2_center_mae < 10.5)

        # ---- Step 2: Classify hovered-empty / empty / hole / decorative-rune before template matching ----
        if has_hex2_hover:
            cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="empty", confidence=0.96)
            valid_hexes.append((q, r))
            continue

        if inner_mae < 9.5 and not has_orb_glow:
            if has_hex1_ring:
                cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="empty", confidence=0.98)
                valid_hexes.append((q, r))
            else:
                cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="hole", confidence=0.98)
            continue

        # Decorative fading black rune filter (drawRune ONLY spawns on outside/hole hexes inside [-5,+5]):
        # Bare parchment on outer band & ring, no orb glow, purely dark achromatic fade (alpha <= 0.35 -> dark < 85)
        is_rune_like = (
            (ring_err_bare < 6.5)
            and (outer_band_mae < 6.5)
            and (not has_orb_glow)
            and inner_chroma_shift < 7.5
            and orb_bright_px < 10
            and max_inner_dark < 90.0
        )
        if is_rune_like:
            # If frame2 is provided, confirm fading/transient rune vs static icon
            if frame2 is not None:
                obs2_16 = tuple(
                    _extract_gui_patch_sized(frame2, geom, cx - 8.0, cy - 8.0, 16.0, 16.0, 16, 16).tobytes()
                )
                delta12 = _mae_bytes(obs16, obs2_16)
                if delta12 > 1.2 or max_inner_dark < 78.0:
                    cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="hole", confidence=0.96)
                    continue
            else:
                # Clearly faint rune on bare outer parchment -> classify immediately as hole
                if max_inner_dark < 72.0 and ring_err_bare < 5.0:
                    cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="hole", confidence=0.95)
                    continue
                # Borderline dark-rune candidate -> mark for optional quick 50ms confirmation if desired
                ambiguous_runes.append((q, r))
                cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="hole", confidence=0.88)
                continue

        # ---- Step 3: Occupied hex -> Extract 32x32 (+1px border = 34x34) or 16x16 & Stage-1 Prune ----
        if use_32:
            # 34x34 spans [-8.5 .. +8.5] GUI units around (cx, cy), giving center 32x32 AND +/-1px shifts!
            obs34_img = _extract_gui_patch_sized(frame1, geom, cx - 8.5, cy - 8.5, 17.0, 17.0, 34, 34)
            obs34 = tuple(obs34_img.tobytes())
            obs_sz = _crop_shifted_32_from_34(obs34, 0, 0)
            parch_sz = _sample_parchment_patch(parch_rgb_img, cx, cy, 32)
            parch_hex1_sz = alpha_composite_rgb_bytes(zero_black_sz, ctx.hex1_alpha_32, parch_sz, alpha_scale=0.25)
            orb_bg_sz = alpha_composite_rgb_bytes(ctx.orb_rgb_32, ctx.orb_alpha_32, parch_sz, alpha_scale=1.0)
            ring_idx_sz = ctx.ring_indices_32
            unk_alpha_sz = ctx.unknown_alpha_32
        else:
            obs34 = ()
            obs_sz = obs16
            parch_sz = parch16
            parch_hex1_sz = parch_hex1_16
            orb_bg_sz = alpha_composite_rgb_bytes(ctx.orb_rgb_16, ctx.orb_alpha_16, parch16, alpha_scale=1.0)
            ring_idx_sz = ctx.ring_indices_16
            unk_alpha_sz = ctx.unknown_alpha_16

        # 8x8 Stage-1 coarse pruning
        obs_8 = tuple(obs16_img.resize((8, 8), Image.Resampling.BOX).tobytes())
        parch_8 = _sample_parchment_patch(parch_rgb_img, cx, cy, 8)
        cand_color_tags, cand_mono_tags = _stage1_coarse_prune_board(
            obs_8, parch_8, assets.templates, top_k_color=10, top_k_mono=6
        )

        # Precompute observed luminance-minus-parchment 2D gradient once for this cell
        n_sz = sz * sz
        parch_luma = [
            0.299 * parch_sz[i * 3] + 0.587 * parch_sz[i * 3 + 1] + 0.114 * parch_sz[i * 3 + 2]
            for i in range(n_sz)
        ]

        def _obs_grad(patch_rgb: Sequence[int]) -> Tuple[List[float], List[float], float]:
            diff_l = [
                (0.299 * patch_rgb[i * 3] + 0.587 * patch_rgb[i * 3 + 1] + 0.114 * patch_rgb[i * 3 + 2])
                - parch_luma[i]
                for i in range(n_sz)
            ]
            return _compute_luma_grad(diff_l, sz)

        obs_gx, obs_gy, obs_g_norm = _obs_grad(obs_sz)

        # ---- Step 4: Stage-2 Fine 3-Term Scoring on Shortlist ----
        scored_root: List[Tuple[float, str]] = []
        scored_placed_col: List[Tuple[float, str]] = []
        scored_placed_mono: List[Tuple[float, str]] = []

        for tag in cand_color_tags:
            tpl = assets.templates[tag]
            sc_r = _score_board_template_3term(
                obs_sz, obs_gx, obs_gy, obs_g_norm, orb_bg_sz, parch_luma, tpl, sz, is_root_mode=True, monochrome=False
            )
            sc_pc = _score_board_template_3term(
                obs_sz, obs_gx, obs_gy, obs_g_norm, parch_hex1_sz, parch_luma, tpl, sz, is_root_mode=False, monochrome=False
            )
            scored_root.append((sc_r, tag))
            scored_placed_col.append((sc_pc, tag))

        # Only score monochrome disconnected hypothesis when patch is low-chroma (bright colored icons are never mono!)
        if inner_chroma_shift < 16.0:
            for tag in cand_mono_tags:
                tpl = assets.templates[tag]
                sc_pm = _score_board_template_3term(
                    obs_sz, obs_gx, obs_gy, obs_g_norm, parch_hex1_sz, parch_luma, tpl, sz, is_root_mode=False, monochrome=True
                )
                scored_placed_mono.append((sc_pm, tag))

        scored_root.sort(key=lambda x: x[0])
        scored_placed_col.sort(key=lambda x: x[0])
        scored_placed_mono.sort(key=lambda x: x[0])

        # ---- Step 5: Adaptive +/-1px Sub-Pixel Alignment Polish (only when borderline/noisy!) ----
        if use_32 and obs34:
            def _needs_polish(sl: List[Tuple[float, str]]) -> bool:
                if not sl:
                    return False
                b0 = sl[0][0]
                b1 = sl[1][0] if len(sl) > 1 else 999.0
                return b0 > 13.0 or (b1 - b0) < max(5.0, b0 * 0.45)

            need_r = _needs_polish(scored_root)
            need_pc = _needs_polish(scored_placed_col)
            need_pm = bool(scored_placed_mono) and _needs_polish(scored_placed_mono)

            if need_r or need_pc or need_pm:
                # Start with 4 cardinal shifts (fast!)
                cardinal_views: List[Tuple[Tuple[int, ...], List[float], List[float], float]] = []
                for ddx, ddy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    sh_rgb = _crop_shifted_32_from_34(obs34, ddx, ddy)
                    sgx, sgy, sgn = _obs_grad(sh_rgb)
                    cardinal_views.append((sh_rgb, sgx, sgy, sgn))

                def _polish_top(
                    scored_list: List[Tuple[float, str]],
                    bg_ref: Sequence[int],
                    root_mode: bool,
                    mono: bool,
                ) -> List[Tuple[float, str]]:
                    top_n = min(3, len(scored_list))
                    polished: List[Tuple[float, str]] = []
                    for base_sc, tag in scored_list[:top_n]:
                        tpl = assets.templates[tag]
                        best_s = base_sc
                        for sh_rgb, sgx, sgy, sgn in cardinal_views:
                            s_val = _score_board_template_3term(
                                sh_rgb, sgx, sgy, sgn, bg_ref, parch_luma, tpl, 32, is_root_mode=root_mode, monochrome=mono
                            )
                            if s_val < best_s:
                                best_s = s_val
                        polished.append((best_s, tag))
                    polished.extend(scored_list[top_n:])
                    polished.sort(key=lambda x: x[0])
                    return polished

                if need_r:
                    scored_root = _polish_top(scored_root, orb_bg_sz, True, False)
                if need_pc:
                    scored_placed_col = _polish_top(scored_placed_col, parch_hex1_sz, False, False)
                if need_pm:
                    scored_placed_mono = _polish_top(scored_placed_mono, parch_hex1_sz, False, True)

        best_r_sc, best_r_tag = scored_root[0] if scored_root else (999.0, "")
        best_pc_sc, best_pc_tag = scored_placed_col[0] if scored_placed_col else (999.0, "")
        best_pm_sc, best_pm_tag = scored_placed_mono[0] if scored_placed_mono else (999.0, "")

        # Check _unknown.png on root background
        unk_score = _score_unknown_template(obs_sz, orb_bg_sz, unk_alpha_sz)
        if unk_score < 22.0 and unk_score + 2.5 < min(best_r_sc, best_pc_sc, best_pm_sc) and has_orb_glow:
            cell = HexCellScan(
                q=q,
                r=r,
                cell_type="root",
                aspect_tag="_unknown",
                confidence=max(0.5, min(0.99, 1.0 - unk_score / 55.0)),
                candidates=[("_unknown", round(unk_score, 2))] + [(t, round(s, 2)) for s, t in scored_root[:4]],
            )
            cells[(q, r)] = cell
            valid_hexes.append((q, r))
            unknown_roots.append((q, r))
            low_conf.append(cell)
            continue

        # ---- Step 6: Decide Root (type=1) vs Placed_Color vs Placed_Mono (type=2) ----
        best_placed_sc = best_pc_sc
        best_placed_list = scored_placed_col
        is_mono = False
        if best_pm_sc + 1.5 < best_pc_sc:
            best_placed_sc = best_pm_sc
            best_placed_list = scored_placed_mono
            is_mono = True

        # Exact composited residual test over all non-opaque pixels (alpha < 225):
        # Comparing obs against `tpl over parch` (pred_bare), `tpl over parch+hex1` (pred_hex),
        # and `tpl over parch+orb` (pred_orb) accounts 100% for the icon's own anti-aliased edges!
        ref_tag = best_r_tag if best_r_sc <= best_placed_sc else (best_placed_list[0][1] if best_placed_list else "")
        ref_tpl = assets.templates.get(ref_tag)
        e_hex_nonop = 999.0
        e_orb_nonop = 999.0
        ring_dark_res = 0.0
        ring_hex_res = 999.0
        ring_bare_res = 999.0
        ring_cnt = 0
        orb_bright_res = 0.0
        orb_blue_res = 0.0

        if ref_tpl is not None:
            ref_a = ref_tpl.alpha_32 if use_32 else ref_tpl.alpha
            ref_rgb = ref_tpl.tinted_rgb_32 if use_32 else ref_tpl.tinted_rgb
            if is_mono:
                mono_a_bytes = tuple(int(round(a * 0.528)) for a in ref_a)
                mono_rgb = (25, 25, 25) * n_sz
                pred_bare = alpha_composite_rgb_bytes(mono_rgb, mono_a_bytes, parch_sz, alpha_scale=1.0)
                pred_hex = alpha_composite_rgb_bytes(mono_rgb, mono_a_bytes, parch_hex1_sz, alpha_scale=1.0)
                pred_orb = alpha_composite_rgb_bytes(ref_rgb, ref_a, orb_bg_sz, alpha_scale=1.0)
            else:
                pred_bare = alpha_composite_rgb_bytes(ref_rgb, ref_a, parch_sz, alpha_scale=1.0)
                pred_hex = alpha_composite_rgb_bytes(ref_rgb, ref_a, parch_hex1_sz, alpha_scale=1.0)
                pred_orb = alpha_composite_rgb_bytes(ref_rgb, ref_a, orb_bg_sz, alpha_scale=1.0)

            non_op_cnt = 0
            low_a_cnt = 0
            sum_e_hex = 0.0
            sum_e_orb = 0.0
            sum_bright = 0.0
            sum_blue = 0.0
            for idx in range(n_sz):
                if ref_a[idx] < 225:
                    b3 = idx * 3
                    or_, og, ob = obs_sz[b3], obs_sz[b3 + 1], obs_sz[b3 + 2]
                    sum_e_hex += abs(or_ - pred_hex[b3]) + abs(og - pred_hex[b3 + 1]) + abs(ob - pred_hex[b3 + 2])
                    sum_e_orb += abs(or_ - pred_orb[b3]) + abs(og - pred_orb[b3 + 1]) + abs(ob - pred_orb[b3 + 2])
                    non_op_cnt += 1
                    # Measure pure orb glow ONLY on low-alpha pixels (avoiding sub-pixel icon edge jitter!)
                    if ref_a[idx] < 35:
                        dl = (
                            0.299 * (or_ - pred_bare[b3])
                            + 0.587 * (og - pred_bare[b3 + 1])
                            + 0.114 * (ob - pred_bare[b3 + 2])
                        )
                        if dl > 6.0:
                            sum_bright += dl
                        if ob > pred_bare[b3 + 2] + 10:
                            sum_blue += (ob - pred_bare[b3 + 2])
                        low_a_cnt += 1

            sum_r_dark = 0.0
            sum_r_hex = 0.0
            sum_r_bare = 0.0
            for idx in ring_idx_sz:
                if ref_a[idx] < 225:
                    b3 = idx * 3
                    or_, og, ob = obs_sz[b3], obs_sz[b3 + 1], obs_sz[b3 + 2]
                    sum_r_dark += (
                        0.299 * (pred_bare[b3] - or_)
                        + 0.587 * (pred_bare[b3 + 1] - og)
                        + 0.114 * (pred_bare[b3 + 2] - ob)
                    )
                    sum_r_hex += abs(or_ - pred_hex[b3]) + abs(og - pred_hex[b3 + 1]) + abs(ob - pred_hex[b3 + 2])
                    sum_r_bare += abs(or_ - pred_bare[b3]) + abs(og - pred_bare[b3 + 1]) + abs(ob - pred_bare[b3 + 2])
                    ring_cnt += 1

            if non_op_cnt > 0:
                e_hex_nonop = sum_e_hex / (non_op_cnt * 3.0)
                e_orb_nonop = sum_e_orb / (non_op_cnt * 3.0)
            if low_a_cnt > 0:
                orb_bright_res = sum_bright / low_a_cnt
                orb_blue_res = sum_blue / low_a_cnt
            if ring_cnt > 0:
                ring_dark_res = sum_r_dark / ring_cnt
                ring_hex_res = sum_r_hex / (ring_cnt * 3.0)
                ring_bare_res = sum_r_bare / (ring_cnt * 3.0)

        # Physical separation:
        # Placed hex ALWAYS has hex1.png border darkening ring_dark_res (~8..25) and matches pred_hex better than pred_bare.
        # Root hex NEVER has hex1.png darkening (ring_dark_res <= ~2) and has bright/pastel drawOrb glow!
        placed_ring_evidence = (
            ring_cnt >= 4
            and (ring_dark_res >= 5.0)
            and (ring_hex_res + 1.0 < ring_bare_res)
            and (orb_bright_res < 3.0)
            and (orb_blue_res < 3.5)
        )
        root_orb_evidence = (
            (ring_dark_res < 3.5 and (orb_bright_res >= 1.5 or orb_blue_res >= 1.8 or e_orb_nonop + 1.0 < e_hex_nonop))
            or (ring_dark_res < 5.0 and (orb_bright_res >= 4.0 or orb_blue_res >= 5.0))
        )

        if is_mono and (placed_ring_evidence or (ring_dark_res >= 4.5 and e_hex_nonop < e_orb_nonop)):
            is_root = False
        elif placed_ring_evidence and not root_orb_evidence:
            is_root = False
        elif root_orb_evidence and not placed_ring_evidence:
            is_root = True
        else:
            is_root = e_orb_nonop < e_hex_nonop

        if is_root:
            chosen_list = scored_root
            is_mono = False
        else:
            chosen_list = best_placed_list

        best_score, best_tag = chosen_list[0] if chosen_list else (999.0, "")
        second_score = chosen_list[1][0] if len(chosen_list) > 1 else 999.0

        # Hard quality gate: never emit garbage low-confidence fake roots (e.g. hovered/noisy hexes).
        if best_score > 30.0:
            if has_hex1_ring or has_hex2_ring or placed_ring_evidence:
                cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="empty", confidence=0.85)
                valid_hexes.append((q, r))
            else:
                cells[(q, r)] = HexCellScan(q=q, r=r, cell_type="hole", confidence=0.85)
            continue

        margin = (second_score - best_score) / max(1.0, best_score)
        fit_conf = max(0.0, min(1.0, 1.0 - best_score / 58.0))
        conf = max(0.05, min(0.99, fit_conf * 0.70 + min(1.0, margin * 1.4) * 0.30))

        cell_type = "root" if is_root else "placed"
        cell = HexCellScan(
            q=q,
            r=r,
            cell_type=cell_type,
            aspect_tag=best_tag,
            confidence=conf,
            is_monochrome=is_mono,
            candidates=[(t, round(s, 2)) for s, t in chosen_list[:5]],
        )
        cells[(q, r)] = cell
        valid_hexes.append((q, r))
        if is_root:
            roots[(q, r)] = best_tag
        else:
            placed[(q, r)] = best_tag
        if conf < low_conf_threshold:
            low_conf.append(cell)

    est_radius = max((hex_distance(q, r) for (q, r) in valid_hexes), default=2)
    return BoardScanResult(
        cells=cells,
        valid_hexes=valid_hexes,
        roots=roots,
        placed=placed,
        unknown_roots=unknown_roots,
        low_confidence_cells=low_conf,
        estimated_radius=est_radius,
        ambiguous_rune_cells=ambiguous_runes,
    )


# =============================================================================
# 3. Fast Incremental Palette Scanner + Digit OCR + Soft-Viterbi Alphabetical DP
# =============================================================================

def detect_arrow_from_patch(
    patch_img: Image.Image,
    assets: AssetsManager,
    side: str,
) -> bool:
    """
    Ultra-fast (<0.2ms) arrow visibility check on a directly captured 24x8 GUI subrect patch.
    `side` is "left" or "right".
    """
    on_rgb = assets.left_arrow_on_rgb if side == "left" else assets.right_arrow_on_rgb
    off_rgb = assets.left_arrow_off_rgb if side == "left" else assets.right_arrow_off_rgb
    if not on_rgb or not off_rgb:
        return False
    p24 = patch_img.resize((24, 8), Image.Resampling.BILINEAR).convert("RGB").tobytes()
    return _mae_bytes(p24, on_rgb) + 2.0 < _mae_bytes(p24, off_rgb)


def _detect_arrow_visible(
    img: Image.Image,
    geom: TableGeometry,
    rect: Tuple[int, int, int, int],
    on_rgb: Sequence[int],
    off_rgb: Sequence[int],
) -> bool:
    if not on_rgb or not off_rgb:
        return False
    ux, uy, ux1, uy1 = rect
    patch = _extract_gui_patch_sized(img, geom, ux, uy, ux1 - ux, uy1 - uy, 24, 8)
    obs = patch.tobytes()
    return _mae_bytes(obs, on_rgb) + 2.0 < _mae_bytes(obs, off_rgb)


def _detect_select_slot_occupied(
    img: Image.Image,
    geom: TableGeometry,
    assets: AssetsManager,
    rect: Tuple[int, int, int, int],
) -> bool:
    if assets.gui_research_table is None:
        return False
    ux, uy, ux1, uy1 = rect
    obs = _extract_gui_patch_sized(img, geom, ux, uy, ux1 - ux, uy1 - uy, ux1 - ux, uy1 - uy).tobytes()
    ref = assets.gui_research_table.convert("RGB").crop(rect).tobytes()
    return _mae_bytes(obs, ref) > 8.0


def _match_digit_5x7(
    mask: Sequence[Sequence[int]],
    grid_w: int,
    x0: int,
    x1: int,
    y0: int,
) -> Tuple[Optional[str], int]:
    best_d: Optional[str] = None
    best_err = 999
    for d_char, bmp in MC_DIGIT_BITMAPS.items():
        d_min_err = 999
        for dx in range(-1, 2):
            err = 0
            for ry in range(7):
                gy = y0 + ry
                row_bits = bmp[ry]
                for rx in range(5):
                    expected = (row_bits >> (4 - rx)) & 1
                    gx = x0 + rx + dx
                    actual = mask[gy][gx] if (0 <= gy < 32 and x0 <= gx < x1) else 0
                    if actual != expected:
                        err += 1
            if err < d_min_err:
                d_min_err = err
        if d_min_err < best_err:
            best_err = d_min_err
            best_d = d_char
    return best_d, best_err


def _match_digit_unicode(
    mask: Sequence[Sequence[int]],
    grid_w: int,
    x0: int,
    x1: int,
    y0: int,
) -> Tuple[Optional[str], int, int]:
    best_d: Optional[str] = None
    best_err = 999
    best_cells = 60
    touches_right = x1 >= grid_w
    for d_char, (bmp_w, bmp) in MC_UNICODE_DIGIT_BITMAPS.items():
        d_min_err = 999
        d_cells = bmp_w * 10
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                err = 0
                cells = 0
                for ry in range(10):
                    gy = y0 + ry + dy
                    row_bits = bmp[ry]
                    for rx in range(bmp_w):
                        gx = x0 + rx + dx
                        # Gracefully handle right-edge 1px clipping if caller passed a square 32x32 slot crop
                        if touches_right and gx >= grid_w:
                            continue
                        cells += 1
                        expected = (row_bits >> (bmp_w - 1 - rx)) & 1
                        actual = mask[gy][gx] if (0 <= gy < 32 and x0 <= gx < x1) else 0
                        if actual != expected:
                            err += 1
                if cells >= 35 and err < d_min_err:
                    d_min_err = err
                    d_cells = cells
        if d_min_err < best_err:
            best_err = d_min_err
            best_d = d_char
            best_cells = d_cells
    return best_d, best_err, best_cells


def ocr_slot_count(slot_hires: Image.Image, scale: float) -> Optional[int]:
    """
    Lightweight Minecraft digit OCR for UtilsFX.drawTag stock counts (1..5 digits, e.g. 1..99999).
    Supports BOTH:
    - English ASCII 5x7 font (`MC_DIGIT_BITMAPS`)
    - Chinese/Unicode 6x10 GNU Unifont (`MC_UNICODE_DIGIT_BITMAPS`, used by zh_CN MC 1.7.10)
    Scans the full bottom width x in [0..grid_w) so 4-5 digit counts (like `1249`) read cleanly.
    """
    if scale < 1.8:
        return None
    w, h = slot_hires.size
    if h <= 0 or w <= 0:
        return None
    if w == h:
        grid_w = 32
    else:
        grid_w = max(32, min(40, int(round(32.0 * w / h))))

    if (w, h) == (grid_w, 32):
        grid = slot_hires
    else:
        grid = slot_hires.resize((grid_w, 32), Image.Resampling.NEAREST)

    raw = grid.tobytes()
    is_int_scale = _is_nearly_int(scale)
    # Pure white UtilsFX.drawTag digits (#FFFFFF with #000000 4-neighbor outline) have high RGB and low chroma:
    # R,G,B >= 232 & chroma <= 18 cleanly separates bright tinted icons (ordo, aer, aqua, gelum, perfodio)
    # while remaining tolerant to JPEG compression; 8-neighbor dark outline check excludes solid white icon interiors (tempestas).
    white_thr = 232 if is_int_scale else 172
    chroma_max = 18
    dark_nb_thr = 28 if is_int_scale else 95
    luma = [0.299 * raw[i * 3] + 0.587 * raw[i * 3 + 1] + 0.114 * raw[i * 3 + 2] for i in range(grid_w * 32)]
    white_cols = [0] * grid_w
    mask = [[0] * grid_w for _ in range(32)]
    for y in range(19, 32):
        row_off = y * grid_w * 3
        for x in range(0, grid_w):
            o = row_off + x * 3
            r_v, g_v, b_v = raw[o], raw[o + 1], raw[o + 2]
            mn = r_v if (r_v <= g_v and r_v <= b_v) else (g_v if g_v <= b_v else b_v)
            mx = r_v if (r_v >= g_v and r_v >= b_v) else (g_v if g_v >= b_v else b_v)
            if mn >= white_thr and (mx - mn) <= chroma_max:
                has_dark = False
                for dy in (-1, 0, 1):
                    ny = y + dy
                    if 0 <= ny < 32:
                        rn = ny * grid_w
                        for dx in (-1, 0, 1):
                            if dx == 0 and dy == 0:
                                continue
                            nx = x + dx
                            if 0 <= nx < grid_w and luma[rn + nx] <= dark_nb_thr:
                                has_dark = True
                                break
                    if has_dark:
                        break
                if has_dark:
                    mask[y][x] = 1
                    white_cols[x] += 1

    spans: List[Tuple[int, int]] = []
    x = 0
    while x < grid_w:
        if white_cols[x] > 0:
            x0 = x
            while x < grid_w and white_cols[x] > 0:
                x += 1
            if 1 <= (x - x0) <= 7:
                spans.append((x0, x))
        else:
            x += 1

    if not spans:
        return None

    # Anchor on rightmost span near right slot edge and chain contiguous digits leftward (up to 5 digits)
    if spans[-1][1] < 26:
        return None
    kept = [spans[-1]]
    for sp in reversed(spans[:-1]):
        if kept[0][0] - sp[1] <= 3 and len(kept) < 5:
            kept.insert(0, sp)
        else:
            break

    if not kept or len(kept) > 5:
        return None

    digits: List[str] = []
    for x0, x1 in kept:
        ys = [y for y in range(19, 32) if any(mask[y][xx] for xx in range(x0, x1))]
        if not ys:
            return None
        y0, y1 = min(ys), max(ys) + 1
        h_span = y1 - y0
        if h_span < 5 or h_span > 11:
            return None

        best_d: Optional[str] = None
        if h_span <= 7:
            d5, err5 = _match_digit_5x7(mask, grid_w, x0, x1, y0)
            if d5 is not None and err5 <= 5:
                best_d = d5
        elif h_span >= 9:
            du, erru, cells_u = _match_digit_unicode(mask, grid_w, x0, x1, y0)
            if du is not None and erru <= max(6, int(round(cells_u * 0.16))):
                best_d = du
        else:
            # Borderline 8px height (possible at fractional scale): compare both fonts by normalized error rate
            d5, err5 = _match_digit_5x7(mask, grid_w, x0, x1, y0)
            du, erru, cells_u = _match_digit_unicode(mask, grid_w, x0, x1, y0)
            r5 = err5 / 35.0 if (d5 is not None and err5 <= 5) else 9.0
            ru = erru / max(1, cells_u) if (du is not None and erru <= max(6, int(round(cells_u * 0.16)))) else 9.0
            if r5 <= ru and r5 < 1.0:
                best_d = d5
            elif ru < 1.0:
                best_d = du

        if best_d is None:
            return None
        digits.append(best_d)

    try:
        val = int("".join(digits))
        return val if val > 0 else None
    except ValueError:
        return None


class _PaletteSlotCache:
    """Lazy per-slot cache of composited 16x16 / 32x32 / 8x8 normal & faded templates + luma diffs."""

    def __init__(self, assets: AssetsManager):
        self.assets = assets
        self._slot_bgs: Dict[Tuple[int, int, int], Tuple[int, ...]] = {}
        self._slot_tpls: Dict[
            Tuple[int, int, int, str],
            Tuple[Tuple[int, ...], Tuple[int, ...], Tuple[float, ...]],
        ] = {}

    def get_bg(self, col: int, row: int, size: int = 16) -> Tuple[int, ...]:
        key = (col, row, size)
        bg = self._slot_bgs.get(key)
        if bg is None:
            bg = self.assets.get_gui_slot_bg_rgb(col, row, size=size)
            self._slot_bgs[key] = bg
        return bg

    def get_triple(
        self,
        col: int,
        row: int,
        tpl: AspectTemplate,
        size: int = 16,
    ) -> Tuple[Tuple[int, ...], Tuple[int, ...], Tuple[float, ...]]:
        key = (col, row, size, tpl.tag)
        triple = self._slot_tpls.get(key)
        if triple is None:
            bg = self.get_bg(col, row, size=size)
            if size == 32:
                norm = alpha_composite_rgb_bytes(tpl.tinted_rgb_32, tpl.alpha_32, bg, alpha_scale=1.0)
                fade = alpha_composite_rgb_bytes(tpl.tinted_rgb_32, tpl.alpha_32, bg, alpha_scale=0.33)
                n_px = 1024
            elif size == 8:
                norm = alpha_composite_rgb_bytes(tpl.coarse_rgb_8, tpl.coarse_alpha_8, bg, alpha_scale=1.0)
                fade = alpha_composite_rgb_bytes(tpl.coarse_rgb_8, tpl.coarse_alpha_8, bg, alpha_scale=0.33)
                n_px = 64
            else:
                norm = alpha_composite_rgb_bytes(tpl.tinted_rgb, tpl.alpha, bg, alpha_scale=1.0)
                fade = alpha_composite_rgb_bytes(tpl.tinted_rgb, tpl.alpha, bg, alpha_scale=0.33)
                n_px = 256
            luma_diff = tuple(
                0.299 * (norm[i * 3] - bg[i * 3])
                + 0.587 * (norm[i * 3 + 1] - bg[i * 3 + 1])
                + 0.114 * (norm[i * 3 + 2] - bg[i * 3 + 2])
                for i in range(n_px)
            )
            triple = (norm, fade, luma_diff)
            self._slot_tpls[key] = triple
        return triple

    def get_pair(self, col: int, row: int, tpl: AspectTemplate, size: int = 16) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
        n, f, _ = self.get_triple(col, row, tpl, size=size)
        return n, f


_PALETTE_CACHES: Dict[int, _PaletteSlotCache] = {}


def _get_palette_cache(assets: AssetsManager) -> _PaletteSlotCache:
    key = hash((id(assets), len(assets.templates)))
    cache = _PALETTE_CACHES.get(key)
    if cache is None:
        if len(_PALETTE_CACHES) > 8:
            _PALETTE_CACHES.clear()
        cache = _PaletteSlotCache(assets)
        _PALETTE_CACHES[key] = cache
    return cache


def _build_smart_slot_mask(
    obs_sz: Sequence[int],
    sz: int,
    scale: float,
    extra_masked: Optional[Sequence[bool]] = None,
) -> Tuple[List[int], bool, bool, int, int]:
    """
    Detect ACTUAL white digit pixels + black 4-neighbor outlines (bottom width) and
    bonus sparkle hint pixels (cyan halo / bright white core in top-left [0..20, 0..20]).
    Note: top-left bonus sparkle pixels are NOT masked in Pass 1 (preventing false positives
    on clean bright/cyan icons like tempestas, aqua, gelum, vitreus); instead `has_bonus_hint`
    triggers Pass 2 exact `particles.png` sparkle-footprint masking ONLY if Pass 1 fails!
    Returns (active_pixel_indices, has_digits, has_bonus_hint, cyan_px, white_core_px).
    """
    n = sz * sz
    masked = list(extra_masked) if (extra_masked is not None and len(extra_masked) == n) else [False] * n
    is_int_scale = _is_nearly_int(scale)

    # 1. Detect white digits across FULL bottom width (x >= 0, y >= ~0.62*sz -> 19 on 32x32, 10 on 16x16)
    #    so 4-5 digit counts (like `4877`, `1249`) AND any 1px right-overflow from the left neighbor are masked out!
    #    However, `has_digits` (meaning THIS slot has a stock count) requires right-anchored white pixels
    #    (x >= 20 on 32x32, x >= 10 on 16x16), preventing left-neighbor spillover from marking a 0-stock slot in-stock!
    y_br0 = 19 if sz == 32 else 10
    x_anchor = 20 if sz == 32 else 10
    digit_thr = 232 if is_int_scale else 182
    chroma_max = 18
    dilate_r = 2 if sz == 32 else 1
    luma_grid = (
        [0.299 * obs_sz[i * 3] + 0.587 * obs_sz[i * 3 + 1] + 0.114 * obs_sz[i * 3 + 2] for i in range(n)]
        if sz == 32
        else None
    )
    dark_nb_thr = 28 if is_int_scale else 100

    digit_seeds: List[Tuple[int, int]] = []
    right_anchor_px = 0
    for y in range(y_br0, sz):
        row_off = y * sz * 3
        for x in range(0, sz):
            o = row_off + x * 3
            r_v, g_v, b_v = obs_sz[o], obs_sz[o + 1], obs_sz[o + 2]
            mn = r_v if (r_v <= g_v and r_v <= b_v) else (g_v if g_v <= b_v else b_v)
            mx = r_v if (r_v >= g_v and r_v >= b_v) else (g_v if g_v >= b_v else b_v)
            if mn >= digit_thr and (mx - mn) <= chroma_max:
                if luma_grid is not None:
                    has_dark = False
                    for dy in (-1, 0, 1):
                        ny = y + dy
                        if 0 <= ny < sz:
                            rn = ny * sz
                            for dx in (-1, 0, 1):
                                if dx == 0 and dy == 0:
                                    continue
                                nx = x + dx
                                if 0 <= nx < sz and luma_grid[rn + nx] <= dark_nb_thr:
                                    has_dark = True
                                    break
                        if has_dark:
                            break
                    if not has_dark:
                        continue
                digit_seeds.append((x, y))
                if x >= x_anchor:
                    right_anchor_px += 1

    min_digit_px = 4 if sz == 32 else 2
    has_digits = right_anchor_px >= min_digit_px
    if len(digit_seeds) >= min_digit_px:
        for sx, sy in digit_seeds:
            y0 = max(y_br0 - 1, sy - dilate_r)
            y1 = min(sz - 1, sy + dilate_r)
            x0 = max(0, sx - dilate_r)
            x1 = min(sz - 1, sx + dilate_r)
            for yy in range(y0, y1 + 1):
                ro = yy * sz
                for xx in range(x0, x1 + 1):
                    masked[ro + xx] = True

    # 2. Detect top-left bonus sparkle hint:
    #    TC4 UtilsFX.drawTag draws particles.png row 5 (16x16 cyan-white star: R=124..255, G=255, B=255)
    #    at (slot_x - 4, slot_y - 4), covering [0..11, 0..10] in 16x16 / [0..22, 0..20] in 32x32.
    #    Checking BOTH cyan halo (G,B high & G-R,B-R >= gap) AND white star core catches all 16 frames,
    #    bonus=1..99 (even when top-left bonus digits sit on the center), and recolored resource packs!
    tl_lim = 20 if sz == 32 else 10
    core_lo = 2 if sz == 32 else 1
    core_hi = 15 if sz == 32 else 7
    cyan_gb_thr = 160 if is_int_scale else 142
    cyan_gap_thr = 20 if is_int_scale else 15
    white_r_thr = 216 if is_int_scale else 182
    white_g_thr = 210 if is_int_scale else 176
    white_b_thr = 198 if is_int_scale else 168

    cyan_px = 0
    white_core_px = 0
    for y in range(tl_lim):
        row_off = y * sz * 3
        in_cy = core_lo <= y <= core_hi
        for x in range(tl_lim):
            o = row_off + x * 3
            r_v, g_v, b_v = obs_sz[o], obs_sz[o + 1], obs_sz[o + 2]
            if g_v >= cyan_gb_thr and b_v >= cyan_gb_thr and (g_v - r_v) >= cyan_gap_thr and (b_v - r_v) >= cyan_gap_thr:
                cyan_px += 1
            if in_cy and core_lo <= x <= core_hi and r_v >= white_r_thr and g_v >= white_g_thr and b_v >= white_b_thr:
                white_core_px += 1

    min_cyan = 12 if sz == 32 else 3
    min_white = 6 if sz == 32 else 2
    has_bonus_hint = (cyan_px >= min_cyan) or (white_core_px >= min_white)

    active_px = [i for i in range(n) if not masked[i]]
    return active_px, has_digits, has_bonus_hint, cyan_px, white_core_px


def _stage1_coarse_prune_palette(
    obs_8: Sequence[int],
    col: int,
    row: int,
    has_digits: bool,
    has_bonus: bool,
    assets: AssetsManager,
    cache: _PaletteSlotCache,
    top_k: int = 16,
) -> List[str]:
    """Fast 8x8 Stage-1 pruning for palette slot matching (~4x faster in pure Python)."""
    if len(assets.templates) <= top_k + 2:
        return list(assets.templates.keys())

    act_8 = [
        y * 8 + x
        for y in range(8)
        for x in range(8)
        if not (has_digits and y >= 5) and not (has_bonus and x <= 2 and y <= 2)
    ]
    scored: List[Tuple[float, str]] = []
    for tag, tpl in assets.templates.items():
        norm_8, fade_8 = cache.get_pair(col, row, tpl, size=8)
        if has_digits or has_bonus:
            err = 0
            for p in act_8:
                o = p * 3
                err += abs(obs_8[o] - norm_8[o]) + abs(obs_8[o + 1] - norm_8[o + 1]) + abs(obs_8[o + 2] - norm_8[o + 2])
            scored.append((float(err), tag))
        else:
            err_n = 0
            err_f = 0
            for p in act_8:
                o = p * 3
                or_, og, ob = obs_8[o], obs_8[o + 1], obs_8[o + 2]
                err_n += abs(or_ - norm_8[o]) + abs(og - norm_8[o + 1]) + abs(ob - norm_8[o + 2])
                err_f += abs(or_ - fade_8[o]) + abs(og - fade_8[o + 1]) + abs(ob - fade_8[o + 2])
            scored.append((float(err_n if err_n < err_f else err_f), tag))

    scored.sort(key=lambda x: x[0])
    return [t for _, t in scored[:top_k]]


def _compute_palette_norm_dist(best_d: float, in_stock: bool, ncc: float) -> float:
    """
    Compute alpha-normalized comparability distance (`norm_d`) so zero-stock (`alpha=0.33`) and
    in-stock (`alpha=1.0`) slots live on the exact same scale for Soft-Viterbi unknown-addon isolation:
    - Real zero-stock vanilla slots (`best_d=2.4..6.6`, `ncc>=0.65`) -> `norm_d=6.3..17.4`
    - Unknown unloaded addon slots (`best_d>=7.2`, `ncc<0.62`) -> `norm_d=25..60` (cleanly skipped!)
    """
    if in_stock:
        return best_d + 12.0 * max(0.0, 0.55 - ncc)
    return (best_d / 0.38) + 22.0 * max(0.0, 0.58 - ncc)


def _get_sparkle_self_alpha(assets: AssetsManager, sz: int) -> Tuple[int, ...]:
    sp = assets.sparkle_self_alpha_32 if sz == 32 else assets.sparkle_self_alpha_16
    if len(sp) == sz * sz:
        return sp
    lim = 21 if sz == 32 else 10
    cx = 8.0 if sz == 32 else 4.0
    rad = 14.4 if sz == 32 else 7.2
    return tuple(
        255 if (x <= lim and y <= lim and math.hypot(x - cx, y - cx) <= rad) else 0
        for y in range(sz)
        for x in range(sz)
    )


def _score_palette_candidates(
    obs_sz: Sequence[int],
    bg_sz: Sequence[int],
    active_px: Sequence[int],
    shortlist: Sequence[str],
    col: int,
    row: int,
    sz: int,
    force_in_stock: bool,
    assets: AssetsManager,
    cache: _PaletteSlotCache,
) -> List[Tuple[float, float, str, bool, float, float, float]]:
    """Score `shortlist` templates over `active_px` and return sorted `(norm_d, best_d, tag, in_stock, mae_n, mae_f, ncc)`."""
    n_act = max(1, len(active_px))
    obs_diff = [0.0] * n_act
    obs_diff_sq = 0.0
    for k, p in enumerate(active_px):
        o = p * 3
        d = (
            0.299 * (obs_sz[o] - bg_sz[o])
            + 0.587 * (obs_sz[o + 1] - bg_sz[o + 1])
            + 0.114 * (obs_sz[o + 2] - bg_sz[o + 2])
        )
        obs_diff[k] = d
        obs_diff_sq += d * d
    obs_diff_norm = math.sqrt(obs_diff_sq)

    cand_list: List[Tuple[float, float, str, bool, float, float, float]] = []
    abs_ = abs
    for tag in shortlist:
        tpl = assets.templates[tag]
        norm_rgb, fade_rgb, pd_arr = cache.get_triple(col, row, tpl, size=sz)
        err_n = 0
        err_f = 0
        dot_n = 0.0
        sq_n = 0.0
        if force_in_stock:
            for k, p in enumerate(active_px):
                o = p * 3
                err_n += abs_(obs_sz[o] - norm_rgb[o]) + abs_(obs_sz[o + 1] - norm_rgb[o + 1]) + abs_(obs_sz[o + 2] - norm_rgb[o + 2])
                pd = pd_arr[p]
                dot_n += obs_diff[k] * pd
                sq_n += pd * pd
            mae_n = err_n / (n_act * 3.0)
            mae_f = 999.0
            ncc = (dot_n / (obs_diff_norm * math.sqrt(sq_n))) if (obs_diff_norm > 1e-3 and sq_n > 1e-3) else 0.0
            shape_factor = 1.14 - 0.34 * max(-0.2, min(1.0, ncc))
            in_stock = True
            best_d = mae_n * shape_factor
        else:
            for k, p in enumerate(active_px):
                o = p * 3
                or_, og, ob = obs_sz[o], obs_sz[o + 1], obs_sz[o + 2]
                err_n += abs_(or_ - norm_rgb[o]) + abs_(og - norm_rgb[o + 1]) + abs_(ob - norm_rgb[o + 2])
                err_f += abs_(or_ - fade_rgb[o]) + abs_(og - fade_rgb[o + 1]) + abs_(ob - fade_rgb[o + 2])
                pd = pd_arr[p]
                dot_n += obs_diff[k] * pd
                sq_n += pd * pd
            mae_n = err_n / (n_act * 3.0)
            mae_f = err_f / (n_act * 3.0)
            ncc = (dot_n / (obs_diff_norm * math.sqrt(sq_n))) if (obs_diff_norm > 1e-3 and sq_n > 1e-3) else 0.0
            shape_factor = 1.14 - 0.34 * max(-0.2, min(1.0, ncc))
            if mae_n + 0.45 < mae_f:
                in_stock = True
                best_d = mae_n * shape_factor
            else:
                in_stock = False
                best_d = mae_f * shape_factor

        norm_d = _compute_palette_norm_dist(best_d, in_stock, ncc)
        cand_list.append((norm_d, best_d, tag, in_stock, mae_n, mae_f, ncc))

    cand_list.sort(key=lambda x: x[0])
    return cand_list


def _score_palette_slot_patch(
    obs_img: Image.Image,
    col: int,
    row: int,
    sz: int,
    eff_scale: float,
    assets: AssetsManager,
    cache: _PaletteSlotCache,
    top_k: int = 12,
    force_include_tag: Optional[str] = None,
    extra_masked: Optional[Sequence[bool]] = None,
) -> Tuple[bool, bool, bool, List[Tuple[float, float, str, bool, float, float, float]]]:
    """
    Shared core palette-slot scorer for both `scan_palette_page` and `verify_palette_slot`.
    Two-pass bonus-sparkle immune architecture:
    - Pass 1: Digit-masked full-icon match (fast, zero false positives on clean cyan/white icons).
    - Pass 2: If top-left sparkle pixels exist AND Pass 1 `best_norm_d > 10.5`, masks the EXACT
      16-frame `particles.png` bonus-sparkle footprint (`union_alpha >= 22`, covering both the
      cyan-white star and any `bonus > 1` top-left digit), scores ALL templates on the remaining
      clean pixels (~1.5ms), and verifies genuine additive brightness in the masked sparkle zone.
    Returns `(is_empty, has_digits, has_bonus, sorted_candidates)` where each candidate is
    `(norm_d, raw_best_d, tag, in_stock, mae_n, mae_f, ncc)`.
    """
    obs_sz = tuple(obs_img.tobytes())
    bg_sz = cache.get_bg(col, row, size=sz)

    # 1. Fast empty slot check
    n_bytes = sz * sz * 3
    top_n = 80 if sz == 32 else 30
    slot_diffs = [abs(obs_sz[i] - bg_sz[i]) for i in range(n_bytes)]
    empty_mae = sum(slot_diffs) / n_bytes
    slot_diffs.sort(reverse=True)
    top_mae = sum(slot_diffs[:top_n]) / top_n
    if top_mae < 2.8 and empty_mae < 1.25:
        return True, False, False, []

    # 2. Exact detected white digit (full bottom width) & bonus sparkle hint detection
    active_px, has_digits, has_bonus_hint, _cyan_px, _white_px = _build_smart_slot_mask(
        obs_sz, sz, eff_scale, extra_masked=extra_masked
    )

    # 3. Pass 1: Stage-1 8x8 coarse pruning -> Stage-2 Full-Res scoring
    obs_8 = tuple(obs_img.resize((8, 8), Image.Resampling.BOX).tobytes())
    shortlist = _stage1_coarse_prune_palette(obs_8, col, row, has_digits, False, assets, cache, top_k=top_k)
    if force_include_tag and force_include_tag in assets.templates and force_include_tag not in shortlist:
        shortlist.append(force_include_tag)

    cand_list = _score_palette_candidates(
        obs_sz, bg_sz, active_px, shortlist, col, row, sz, has_digits, assets, cache
    )
    if not cand_list:
        return True, has_digits, False, []

    has_bonus = False
    p1_nd = cand_list[0][0]

    # 4. Pass 2: Exact particles.png Bonus-Sparkle Rescue (only on slots with sparkle hint & poor Pass-1 fit!)
    if has_bonus_hint and p1_nd > 10.5:
        sp_alpha = _get_sparkle_self_alpha(assets, sz)
        active_sp = [p for p in active_px if sp_alpha[p] < 22]
        min_act_sp = 64 if sz == 32 else 16
        if len(active_sp) >= min_act_sp:
            # Score ALL templates directly (~1.5ms on ~230 active px) -> 100% recall across all primals & addons!
            all_tags = list(assets.templates.keys())
            cand_sp = _score_palette_candidates(
                obs_sz, bg_sz, active_sp, all_tags, col, row, sz, True, assets, cache
            )
            if cand_sp:
                p2_nd, _p2_bd, p2_tag, _p2_st, _p2_mn, _p2_mf, p2_ncc = cand_sp[0]
                if p2_nd <= 17.5 and p2_ncc >= 0.72 and (p2_nd + 4.0 < p1_nd):
                    # Verify genuine sparkle brightening inside the masked sparkle zone (prevents unknown-icon spoofing)
                    y_br0 = 19 if sz == 32 else 10
                    p2_norm, _, _ = cache.get_triple(col, row, assets.templates[p2_tag], size=sz)
                    gain_sum = 0.0
                    gain_cnt = 0
                    for p in range(y_br0 * sz):
                        if sp_alpha[p] >= 60:
                            o = p * 3
                            gr = obs_sz[o] - p2_norm[o]
                            gg = obs_sz[o + 1] - p2_norm[o + 1]
                            gb = obs_sz[o + 2] - p2_norm[o + 2]
                            gain_sum += (gr if gr > 0 else 0) + (gg if gg > 0 else 0) + (gb if gb > 0 else 0)
                            gain_cnt += 3
                    mean_pos_gain = gain_sum / max(1, gain_cnt)
                    if mean_pos_gain >= 22.0:
                        cand_list = cand_sp
                        has_bonus = True

    _best_nd, _best_d, _best_tag, _best_st, mae_n, mae_f, best_ncc = cand_list[0]
    best_raw_mae = mae_n if mae_n < mae_f else mae_f
    # Bayesian empty-slot check for DPI-stretched/bilinear trailing empty slots
    if (not has_digits) and (not has_bonus) and empty_mae < 3.0 and best_raw_mae > empty_mae - 0.05 and best_ncc < 0.35:
        return True, False, False, []

    return False, has_digits, has_bonus, cand_list


def scan_palette_page(
    img: Image.Image,
    geom: TableGeometry,
    assets: AssetsManager,
    cols_to_scan: Sequence[int] = (0, 1, 2, 3, 4),
    check_select_slots: bool = True,
) -> PalettePageScan:
    """
    Scan the visible 5x5 column-major aspect palette + left/right page arrows + optional select slots.
    - Pass `cols_to_scan=(4,)` when stepping right page-by-page to scan ONLY the 5 newly-revealed slots (5x faster!).
    - Uses 32x32 templates when scale >= 1.8 (16x16 otherwise) with full-width bottom digit & sparkle masking.
    - Retains Top-12 alpha-normalized candidates per slot for Soft-Penalty Monotonic Viterbi DP.
    """
    can_left = _detect_arrow_visible(img, geom, LEFT_ARROW_RECT, assets.left_arrow_on_rgb, assets.left_arrow_off_rgb)
    can_right = _detect_arrow_visible(img, geom, RIGHT_ARROW_RECT, assets.right_arrow_on_rgb, assets.right_arrow_off_rgb)
    sel1_occ = _detect_select_slot_occupied(img, geom, assets, SELECT1_DRAW_RECT) if check_select_slots else False
    sel2_occ = _detect_select_slot_occupied(img, geom, assets, SELECT2_DRAW_RECT) if check_select_slots else False

    eff_scale = float(0.5 * (geom.scale_x + geom.scale_y))
    use_32 = min(geom.scale_x, geom.scale_y) >= 1.8
    sz = 32 if use_32 else 16

    cols_set = set(cols_to_scan)
    cache = _get_palette_cache(assets)
    slots: List[PaletteSlotScan] = []
    obs_imgs: Dict[int, Image.Image] = {}
    bonus_coords: List[Tuple[int, int]] = []

    def _finalize_slot(
        idx: int,
        col: int,
        row: int,
        ux: int,
        uy: int,
        has_digits: bool,
        has_bonus: bool,
        cand_list: List[Tuple[float, float, str, bool, float, float, float]],
        existing_stock_count: Optional[int] = None,
        run_ocr: bool = True,
    ) -> PaletteSlotScan:
        best_norm_d, _best_d, best_tag, _best_st, mae_n, mae_f, _best_ncc = cand_list[0]
        second_norm_d = cand_list[1][0] if len(cand_list) > 1 else 999.0

        final_in_stock = has_digits or has_bonus or (mae_n + 0.45 < mae_f)
        if not run_ocr:
            stock_count = existing_stock_count
        elif has_digits:
            # Capture +1 GUI unit on right edge so 1px-overflow Unicode digits (e.g. `1249`) stay unclipped
            ocr_w = 17 if (ux + 17 <= GUI_WIDTH) else 16
            slot_hi = _extract_gui_patch_hires(img, geom, ux, uy, ocr_w, 16)
            stock_count = ocr_slot_count(slot_hi, eff_scale)
            if stock_count is None and ocr_w != 16:
                stock_count = ocr_slot_count(_extract_gui_patch_hires(img, geom, ux, uy, 16, 16), eff_scale)
        else:
            stock_count = None if final_in_stock else 0
        if stock_count is not None and stock_count > 0:
            final_in_stock = True

        # Reject glaring single-page mismatches (`norm_d > 19.5`) so unloaded addon slots never steal vanilla tags
        if best_norm_d > 19.5:
            out_tag: Optional[str] = f"_unknown_slot_{idx}"
            conf = max(0.05, min(0.45, 1.0 - best_norm_d / 48.0))
        else:
            out_tag = best_tag
            margin = (second_norm_d - best_norm_d) / max(1.0, best_norm_d)
            conf = max(0.05, min(0.99, (1.0 - best_norm_d / 45.0) * 0.70 + min(1.0, margin * 1.5) * 0.30))

        return PaletteSlotScan(
            col=col,
            row=row,
            slot_index_in_page=idx,
            empty=False,
            aspect_tag=out_tag,
            in_stock=final_in_stock,
            stock_count=stock_count,
            has_bonus=has_bonus,
            confidence=conf,
            candidates=[(t, round(nd, 2), st) for nd, _bd, t, st, _, _, _ in cand_list[:12]],
        )

    for idx in range(25):
        col = idx // 5
        row = idx % 5
        if col not in cols_set:
            slots.append(PaletteSlotScan(col=col, row=row, slot_index_in_page=idx, empty=True))
            continue

        ux = PALETTE_X + col * PALETTE_SLOT_SIZE
        uy = PALETTE_Y + row * PALETTE_SLOT_SIZE
        obs_img = _extract_gui_patch_sized(img, geom, ux, uy, 16.0, 16.0, sz, sz)
        obs_imgs[idx] = obs_img

        is_empty, has_digits, has_bonus, cand_list = _score_palette_slot_patch(
            obs_img, col, row, sz, eff_scale, assets, cache, top_k=12
        )
        if is_empty or not cand_list:
            slots.append(PaletteSlotScan(col=col, row=row, slot_index_in_page=idx, empty=True))
            continue

        if has_bonus:
            bonus_coords.append((col, row))
        slots.append(_finalize_slot(idx, col, row, ux, uy, has_digits, has_bonus, cand_list))

    # Neighbor 4px bonus-sparkle spillover rescue:
    # UtilsFX.drawTag draws the 16x16 sparkle at (slot_x - 4, slot_y - 4), spilling 4 GUI px into
    # (col, row-1), (col-1, row), and (col-1, row-1). Mask exact spillover on affected visible neighbors!
    if bonus_coords:
        top_sp = assets.sparkle_top_spill_alpha_32 if sz == 32 else assets.sparkle_top_spill_alpha_16
        left_sp = assets.sparkle_left_spill_alpha_32 if sz == 32 else assets.sparkle_left_spill_alpha_16
        corner_sp = assets.sparkle_corner_spill_alpha_32 if sz == 32 else assets.sparkle_corner_spill_alpha_16
        n_px = sz * sz
        spill_masks: Dict[int, List[bool]] = {}
        for bcol, brow in bonus_coords:
            for ncol, nrow, sp_arr in (
                (bcol, brow - 1, top_sp),
                (bcol - 1, brow, left_sp),
                (bcol - 1, brow - 1, corner_sp),
            ):
                if 0 <= ncol < 5 and 0 <= nrow < 5 and ncol in cols_set and len(sp_arr) == n_px:
                    nidx = ncol * 5 + nrow
                    if not slots[nidx].empty and not slots[nidx].has_bonus:
                        m = spill_masks.get(nidx)
                        if m is None:
                            m = [False] * n_px
                            spill_masks[nidx] = m
                        for p in range(n_px):
                            if sp_arr[p] >= 22:
                                m[p] = True

        for nidx, m in spill_masks.items():
            old_slot = slots[nidx]
            old_nd = old_slot.candidates[0][1] if old_slot.candidates else 999.0
            if old_nd <= 6.5:
                continue
            ncol, nrow = nidx // 5, nidx % 5
            ux = PALETTE_X + ncol * PALETTE_SLOT_SIZE
            uy = PALETTE_Y + nrow * PALETTE_SLOT_SIZE
            is_e, hd, hb, cand_list = _score_palette_slot_patch(
                obs_imgs[nidx], ncol, nrow, sz, eff_scale, assets, cache, top_k=12, extra_masked=m
            )
            if not is_e and cand_list and (cand_list[0][0] + 0.5 < old_nd):
                slots[nidx] = _finalize_slot(
                    nidx,
                    ncol,
                    nrow,
                    ux,
                    uy,
                    hd,
                    hb,
                    cand_list,
                    existing_stock_count=old_slot.stock_count,
                    run_ocr=False,
                )

    return PalettePageScan(
        slots=slots,
        can_page_left=can_left,
        can_page_right=can_right,
        select1_occupied=sel1_occ,
        select2_occupied=sel2_occ,
    )


def verify_palette_slot(
    slot_img: Image.Image,
    col: int,
    row: int,
    expected_tag: str,
    geom: TableGeometry,
    assets: AssetsManager,
) -> Tuple[bool, Optional[str], bool, float]:
    """
    Fast closed-loop verification (~2ms) of a directly captured 16x16 palette slot image at `(col, row)`.
    Immune to TC4 bonus sparkles (self & adjacent 4px neighbor spillover).
    Returns `(matches_expected, best_tag, in_stock, norm_dist)`.
    """
    eff_scale = float(0.5 * (geom.scale_x + geom.scale_y))
    sz = 32 if min(geom.scale_x, geom.scale_y) >= 1.8 else 16
    resample = Image.Resampling.BOX if (slot_img.width >= sz and slot_img.height >= sz) else Image.Resampling.BILINEAR
    obs_img = slot_img.resize((sz, sz), resample).convert("RGB") if slot_img.size != (sz, sz) else slot_img.convert("RGB")

    cache = _get_palette_cache(assets)
    is_empty, has_digits, has_bonus, cand_list = _score_palette_slot_patch(
        obs_img,
        col,
        row,
        sz,
        eff_scale,
        assets,
        cache,
        top_k=8,
        force_include_tag=expected_tag,
    )
    if is_empty or not cand_list:
        return False, None, False, 999.0

    best_nd, _best_d, best_tag, _best_st, mae_n, mae_f, _best_ncc = cand_list[0]

    # Single-slot spillover fallback: if a below/right neighbor's bonus sparkle spilled 4px onto this slot's
    # bottom or right edge and pushed best_nd > 10.5 (or mismatched expected_tag), retry with edge spillover masked!
    if (not has_bonus) and (best_nd > 10.5 or best_tag != expected_tag):
        obs_sz = obs_img.tobytes()
        n_px = sz * sz
        top_sp = assets.sparkle_top_spill_alpha_32 if sz == 32 else assets.sparkle_top_spill_alpha_16
        left_sp = assets.sparkle_left_spill_alpha_32 if sz == 32 else assets.sparkle_left_spill_alpha_16
        edge_lo = 24 if sz == 32 else 12
        b_cyan = 0
        r_cyan = 0
        for y in range(edge_lo, sz):
            ro = y * sz * 3
            for x in range(0, edge_lo):
                o = ro + x * 3
                if obs_sz[o + 1] >= 120 and obs_sz[o + 2] >= 120 and (obs_sz[o + 1] - obs_sz[o]) >= 14 and (obs_sz[o + 2] - obs_sz[o]) >= 14:
                    b_cyan += 1
        for y in range(0, edge_lo):
            ro = y * sz * 3
            for x in range(edge_lo, sz):
                o = ro + x * 3
                if obs_sz[o + 1] >= 120 and obs_sz[o + 2] >= 120 and (obs_sz[o + 1] - obs_sz[o]) >= 14 and (obs_sz[o + 2] - obs_sz[o]) >= 14:
                    r_cyan += 1
        min_edge = 6 if sz == 32 else 2
        if (b_cyan >= min_edge and len(top_sp) == n_px) or (r_cyan >= min_edge and len(left_sp) == n_px):
            extra_m = [False] * n_px
            if b_cyan >= min_edge and len(top_sp) == n_px:
                for p in range(n_px):
                    if top_sp[p] >= 22:
                        extra_m[p] = True
            if r_cyan >= min_edge and len(left_sp) == n_px:
                for p in range(n_px):
                    if left_sp[p] >= 22:
                        extra_m[p] = True
            is_e2, hd2, hb2, cand2 = _score_palette_slot_patch(
                obs_img, col, row, sz, eff_scale, assets, cache, top_k=8, force_include_tag=expected_tag, extra_masked=extra_m
            )
            if not is_e2 and cand2 and (cand2[0][0] + 1.0 < best_nd):
                has_digits, has_bonus, cand_list = hd2, hb2, cand2
                best_nd, _best_d, best_tag, _best_st, mae_n, mae_f, _best_ncc = cand_list[0]

    in_stock = has_digits or has_bonus or (mae_n + 0.45 < mae_f)

    # Locate expected_tag's score if present
    exp_nd = 999.0
    for nd, _bd, tag, _st, _en, _ef, _ncc in cand_list:
        if tag == expected_tag:
            exp_nd = nd
            break

    if best_nd > 19.5:
        return False, None, in_stock, round(exp_nd if exp_nd < 999.0 else best_nd, 2)

    matches = (best_tag == expected_tag) and (best_nd <= 19.5)
    return matches, best_tag, in_stock, round(best_nd if matches else exp_nd, 2)


def verify_select_slot(
    slot_img: Image.Image,
    expected_tag: str,
    geom: TableGeometry,
    assets: AssetsManager,
    slot_index: Optional[int] = None,
) -> Tuple[bool, bool]:
    """
    Fast closed-loop verification (~2ms) of a directly captured 16x16 crop of
    `SELECT1_DRAW_RECT` or `SELECT2_DRAW_RECT`.
    Returns `(is_occupied, matches_expected)`.
    """
    if assets.gui_research_table is None:
        return False, False

    gui_rgb = assets.gui_research_table.convert("RGB")
    sz = 32 if min(geom.scale_x, geom.scale_y) >= 1.8 else 16
    resample = Image.Resampling.BOX if (slot_img.width >= sz and slot_img.height >= sz) else Image.Resampling.BILINEAR
    obs_img = slot_img.resize((sz, sz), resample).convert("RGB") if slot_img.size != (sz, sz) else slot_img.convert("RGB")
    obs_sz = tuple(obs_img.tobytes())

    rects = (
        [SELECT1_DRAW_RECT]
        if slot_index == 1
        else [SELECT2_DRAW_RECT]
        if slot_index == 2
        else [SELECT1_DRAW_RECT, SELECT2_DRAW_RECT]
    )

    bg_options: List[Tuple[int, ...]] = []
    empty_maes: List[float] = []
    for rect in rects:
        bg_crop = gui_rgb.crop(rect)
        bg_sz = tuple(bg_crop.resize((sz, sz), Image.Resampling.NEAREST).tobytes()) if sz != 16 else tuple(bg_crop.tobytes())
        bg_options.append(bg_sz)
        empty_maes.append(_mae_bytes(obs_sz, bg_sz))

    # Definitely empty check against the socket's own resting wooden rune background
    min_empty_mae = min(empty_maes)
    if min_empty_mae <= 3.0:
        return False, False

    if expected_tag not in assets.templates:
        return (min_empty_mae > 7.5), False

    # Select-slot icon is drawn at full alpha=1.0 with zero digits and zero sparkles!
    # Pick the background giving the lowest residual for expected_tag (handles unspecified slot_index cleanly).
    exp_tpl = assets.templates[expected_tag]
    n_px = sz * sz

    def _score_tpl_on_bg(
        tpl: AspectTemplate, bg_sz: Tuple[int, ...], obs_diff: Sequence[float], obs_dn: float
    ) -> Tuple[float, float, float]:
        t_rgb = tpl.tinted_rgb_32 if sz == 32 else tpl.tinted_rgb
        t_a = tpl.alpha_32 if sz == 32 else tpl.alpha
        comp = alpha_composite_rgb_bytes(t_rgb, t_a, bg_sz, alpha_scale=1.0)
        err = 0
        dot = 0.0
        sq = 0.0
        for p in range(n_px):
            o = p * 3
            err += abs(obs_sz[o] - comp[o]) + abs(obs_sz[o + 1] - comp[o + 1]) + abs(obs_sz[o + 2] - comp[o + 2])
            pd = (
                0.299 * (comp[o] - bg_sz[o])
                + 0.587 * (comp[o + 1] - bg_sz[o + 1])
                + 0.114 * (comp[o + 2] - bg_sz[o + 2])
            )
            dot += obs_diff[p] * pd
            sq += pd * pd
        mae = err / (n_px * 3.0)
        ncc = (dot / (obs_dn * math.sqrt(sq))) if (obs_dn > 1e-3 and sq > 1e-3) else 0.0
        sf = 1.14 - 0.34 * max(-0.2, min(1.0, ncc))
        return _compute_palette_norm_dist(mae * sf, True, ncc), ncc, mae

    best_bg = bg_options[0]
    best_exp_nd = 999.0
    best_exp_ncc = -1.0
    best_exp_mae = 999.0
    best_obs_diff: List[float] = []
    best_obs_dn = 0.0
    for bg_sz in bg_options:
        od = [
            0.299 * (obs_sz[p * 3] - bg_sz[p * 3])
            + 0.587 * (obs_sz[p * 3 + 1] - bg_sz[p * 3 + 1])
            + 0.114 * (obs_sz[p * 3 + 2] - bg_sz[p * 3 + 2])
            for p in range(n_px)
        ]
        odn = math.sqrt(sum(v * v for v in od))
        nd, ncc, mae = _score_tpl_on_bg(exp_tpl, bg_sz, od, odn)
        if nd < best_exp_nd:
            best_exp_nd = nd
            best_exp_ncc = ncc
            best_exp_mae = mae
            best_bg = bg_sz
            best_obs_diff = od
            best_obs_dn = odn

    # Distinguish noisy/stretched empty socket (3.0 < min_empty_mae <= 8.5) from dark aspects (tenebrae/night/sombre)
    if min_empty_mae <= 8.5 and (best_exp_mae + 1.2 >= min_empty_mae):
        return False, False

    # Fast accept if expected_tag fits cleanly; also guard against wrong-aspect drops via coarse 8x8 shortlist
    if best_exp_nd > 22.0 or best_exp_ncc < 0.48:
        return True, False

    obs_8 = tuple(obs_img.resize((8, 8), Image.Resampling.BOX).tobytes())
    bg_8 = tuple(
        Image.frombytes("RGB", (sz, sz), bytes(best_bg)).resize((8, 8), Image.Resampling.BOX).tobytes()
    )
    coarse_scores: List[Tuple[int, str]] = []
    for tag, tpl in assets.templates.items():
        c_norm = alpha_composite_rgb_bytes(tpl.coarse_rgb_8, tpl.coarse_alpha_8, bg_8, alpha_scale=1.0)
        ce = sum(abs(obs_8[i] - c_norm[i]) for i in range(64 * 3))
        coarse_scores.append((ce, tag))
    coarse_scores.sort(key=lambda x: x[0])

    for _, cand_tag in coarse_scores[:6]:
        if cand_tag == expected_tag:
            continue
        cand_nd, _, _ = _score_tpl_on_bg(assets.templates[cand_tag], best_bg, best_obs_diff, best_obs_dn)
        if cand_nd + 1.5 < best_exp_nd:
            return True, False

    return True, True


def check_board_hexes_empty(
    img: Image.Image,
    geom: TableGeometry,
    hex_coords: Sequence[Tuple[int, int]],
    assets: AssetsManager,
) -> List[Tuple[int, int]]:
    """
    Ultra-fast (<2ms) post-placement verification over ONLY `hex_coords`.
    Returns the subset of coordinates that are still visually EMPTY (including hovered `hex2.png`),
    so `automator.py` can re-drag only missed hexes without rescanning all 61 cells.
    """
    if assets.parchment3 is None or not hex_coords:
        return []
    ctx = _BoardMatcherContext(assets)
    parch_rgb_img = assets.parchment3.convert("RGB")
    zero_black_16 = (0, 0, 0) * 256
    still_empty: List[Tuple[int, int]] = []

    for q, r in hex_coords:
        cx, cy = hex_to_gui_center(q, r)
        obs16 = tuple(_extract_gui_patch_sized(img, geom, cx - 8.0, cy - 8.0, 16.0, 16.0, 16, 16).tobytes())
        parch16 = _sample_parchment_patch(parch_rgb_img, cx, cy, 16)
        parch_hex1_16 = alpha_composite_rgb_bytes(zero_black_16, ctx.hex1_alpha_16, parch16, alpha_scale=0.25)

        inner_err = 0.0
        for idx in ctx.hex2_center_indices_16:
            b3 = idx * 3
            inner_err += (
                abs(obs16[b3] - parch16[b3])
                + abs(obs16[b3 + 1] - parch16[b3 + 1])
                + abs(obs16[b3 + 2] - parch16[b3 + 2])
            )
        center_mae = inner_err / max(1, len(ctx.hex2_center_indices_16) * 3.0)

        ring_err_bare = 0.0
        ring_err_hex1 = 0.0
        ring_dark = 0.0
        for idx in ctx.ring_indices_16:
            b3 = idx * 3
            or_, og, ob = obs16[b3], obs16[b3 + 1], obs16[b3 + 2]
            pr, pg, pb = parch16[b3], parch16[b3 + 1], parch16[b3 + 2]
            hr, hg, hb = parch_hex1_16[b3], parch_hex1_16[b3 + 1], parch_hex1_16[b3 + 2]
            ring_err_bare += abs(or_ - pr) + abs(og - pg) + abs(ob - pb)
            ring_err_hex1 += abs(or_ - hr) + abs(og - hg) + abs(ob - hb)
            ring_dark += 0.299 * (pr - or_) + 0.587 * (pg - og) + 0.114 * (pb - ob)
        rn = max(1, len(ctx.ring_indices_16))
        ring_err_bare /= (rn * 3.0)
        ring_err_hex1 /= (rn * 3.0)
        ring_dark /= rn

        has_hex1_ring = (ring_err_hex1 + 1.0 < ring_err_bare) and (ring_dark >= 5.5)
        has_hex2_hover = False
        if not has_hex1_ring and ctx.hex2_ring_indices_16 and ctx.hex2_rgb_16 and center_mae < 10.5:
            h2_n = len(ctx.hex2_ring_indices_16) * 3.0
            best_h2 = 999.0
            for strength in (0.45, 0.70, 0.95):
                s_err = 0.0
                for idx in ctx.hex2_ring_indices_16:
                    af = (ctx.hex2_alpha_16[idx] / 255.0) * strength
                    b3 = idx * 3
                    pr = min(255.0, parch_hex1_16[b3] + ctx.hex2_rgb_16[b3] * af)
                    pg = min(255.0, parch_hex1_16[b3 + 1] + ctx.hex2_rgb_16[b3 + 1] * af)
                    pb = min(255.0, parch_hex1_16[b3 + 2] + ctx.hex2_rgb_16[b3 + 2] * af)
                    s_err += abs(obs16[b3] - pr) + abs(obs16[b3 + 1] - pg) + abs(obs16[b3 + 2] - pb)
                m = s_err / h2_n
                if m < best_h2:
                    best_h2 = m
            if ring_dark < 6.0 and ring_err_bare >= 8.0 and best_h2 + 3.0 < ring_err_bare and best_h2 < 24.0:
                has_hex2_hover = True

        if center_mae < 9.5 and (has_hex1_ring or has_hex2_hover):
            still_empty.append((q, r))

    return still_empty


def refine_palette_sequence_alphabetical(
    slots: List[PaletteSlotScan],
    skip_penalty: float = 19.0,
) -> List[PaletteSlotScan]:
    """
    TC4 `AspectList.getAspectsSorted()` ALWAYS orders palette items strictly alphabetically by tag.
    Soft-Penalty Monotonic Viterbi DP over Top-12 candidates per slot:
    - Finds the global minimum-cost strictly increasing alphabetical tag assignment.
    - Allows skipping individual unrecognized/missing-addon slots (paying `skip_penalty`)
      instead of collapsing the entire sequence to greedy when 1+ addon slots are unknown!
    - Guarantees ZERO duplicate tags across all non-empty slots and preserves physical indices.
    """
    non_empty = [s for s in slots if not s.empty and s.candidates]
    n = len(non_empty)
    if n == 0:
        return slots
    if n == 1:
        tag, dist, st = non_empty[0].candidates[0]
        if dist <= skip_penalty:
            non_empty[0].aspect_tag = tag
        else:
            non_empty[0].aspect_tag = "_unknown_slot_0"
        return slots

    # dp[i][k] = (min_cost up to slot i where slot i uses candidate k, prev_slot_p, prev_cand_pk)
    # Skipping slot m incurs `skip_penalty`.
    dp_cost: List[List[float]] = []
    dp_prev: List[List[Tuple[int, int]]] = []

    for i in range(n):
        cands_i = non_empty[i].candidates
        row_cost: List[float] = []
        row_prev: List[Tuple[int, int]] = []
        base_skip_all_before = i * skip_penalty
        for k, (tag_i, dist_i, _st_i) in enumerate(cands_i):
            best_c = base_skip_all_before + dist_i
            best_p = -1
            best_pk = -1
            # Transition from any earlier non-skipped slot p < i with tag(p, pk) < tag_i
            for p in range(i - 1, -1, -1):
                gap_cost = (i - p - 1) * skip_penalty
                # Prune early if gap alone exceeds current best
                if gap_cost + dist_i >= best_c:
                    break
                cands_p = non_empty[p].candidates
                costs_p = dp_cost[p]
                for pk, (tag_p, _dp, _stp) in enumerate(cands_p):
                    if tag_p < tag_i:
                        cand_c = costs_p[pk] + gap_cost + dist_i
                        if cand_c < best_c:
                            best_c = cand_c
                            best_p = p
                            best_pk = pk
            row_cost.append(best_c)
            row_prev.append((best_p, best_pk))
        dp_cost.append(row_cost)
        dp_prev.append(row_prev)

    # Choose optimal terminal state (including possibly skipping trailing unknown slots)
    best_total = n * skip_penalty
    best_end_i = -1
    best_end_k = -1
    for i in range(n):
        tail_skip = (n - 1 - i) * skip_penalty
        for k, c in enumerate(dp_cost[i]):
            tot = c + tail_skip
            if tot < best_total:
                best_total = tot
                best_end_i = i
                best_end_k = k

    # Backtrack matched (slot_idx -> cand_idx)
    matched: Dict[int, int] = {}
    ci, ck = best_end_i, best_end_k
    while ci >= 0 and ck >= 0:
        matched[ci] = ck
        ci, ck = dp_prev[ci][ck]

    for i, slot in enumerate(non_empty):
        if i in matched:
            tag, _dist, st = slot.candidates[matched[i]]
            slot.aspect_tag = tag
            if slot.stock_count == 0:
                slot.in_stock = False
            elif slot.stock_count is not None and slot.stock_count > 0:
                slot.in_stock = True
            else:
                slot.in_stock = slot.in_stock or st
        else:
            # Unrecognized/missing-addon slot: assign unique placeholder preserving physical slot index
            slot.aspect_tag = f"_unknown_slot_{i}"
            slot.confidence = 0.0

    return slots
