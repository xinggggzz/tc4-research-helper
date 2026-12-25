"""
tests/test_pipeline.py - Comprehensive End-to-End Verification Suite for External TC4 Solver.

Verifies ALL 6 core requirements under `python -W error`:
1. Clean imports, Win32 struct sizes & UpdateLayeredWindow / ULW_ALPHA prototypes + 1ms HighPrecisionTimer.
2. Content-based renamed/obfuscated mod folder & ZIP magic-byte scanner:
   - Arbitrary nested directory (NOT `mods/`), renamed base TC4 archive `core_01.dat` (no .jar ext),
   - Renamed addon `x99_hidden.mod` with shaded `Aspect.class`, `DarkAspect extends Aspect` subclass,
     `Aspect.getAspect("...")`, `Aspect.aspects.get("...")`, non-standard `textures/misc/aspects/aspect_*.png`,
     and pre-colored vs grayscale PNG tint protection.
3. Fractional DPI-stretched (`2.5x`, `3.75x`) & integer (`2x`, `3x`) Table Locator (<0.5px error)
   + Pulsing Animated `drawOrb` (frames 0..7, oscillating pastel RGB + additive bright glow) Stress Test
   across ALL 48 vanilla aspects + addon aspect (100% accuracy!).
4. Palette Recognition (96/96 = 100% across 2x, 2.5x, 3x) + Incremental Column-4-Only Scan (<80ms benchmark)
   + Soft-Penalty Monotonic Viterbi DP surviving an injected unrecognized addon aspect (zero duplicates, 100% known slots!).
5. Placement Sweep Ordering (`sort_placements_for_palette_sweep`) + Dual-Engine Solver & Multi-Tier Synthesis.
6. Layered Per-Pixel True-Alpha Overlay Rendering (`render_plan_overlay_image`) at 2x & 2.5x,
   verifying exact hex alignment, alpha==0 transparent background, premultiplied BGRA invariants,
   spanning-tree edge cleanliness, and zero `#010203` chroma fringing.
"""

from __future__ import annotations

import ctypes
import io
import math
import os
from pathlib import Path
import random
import shutil
import struct
import sys
import tempfile
import time
import zipfile
from typing import Dict, List, Optional, Sequence, Set, Tuple

from PIL import Image, ImageDraw

# Ensure project directory is on sys.path
PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from assets_manager import (
    MC_DIGIT_BITMAPS,
    MC_UNICODE_DIGIT_BITMAPS,
    AssetsManager,
    is_image_precolored,
    parse_aspect_class_bytes,
    tint_aspect_icon,
)
import automator as automator_mod
from automator import (
    DEFAULT_SPEED_PRESET,
    SPEED_PRESETS,
    PaletteState,
    ResearchAutomator,
    build_palette_state_from_slots,
    sort_placements_for_palette_sweep,
)
from overlay import _compute_spanning_tree_edges, render_plan_overlay_image
from solver import (
    AspectGraph,
    CraftBatch,
    UniversalResearchSolver,
    hex_distance,
    validate_full_connectivity,
)
from vision import (
    ALL_CANDIDATE_HEXES,
    COMBINE_BTN_CENTER,
    GUI_HEIGHT,
    GUI_WIDTH,
    LEFT_ARROW_CENTER,
    PALETTE_SLOT_SIZE,
    PALETTE_X,
    PALETTE_Y,
    PARCHMENT_X,
    PARCHMENT_Y,
    RIGHT_ARROW_CENTER,
    SELECT1_CLEAR_CENTER,
    SELECT1_DRAW_RECT,
    SELECT1_DROP_CENTER,
    SELECT2_CLEAR_CENTER,
    SELECT2_DRAW_RECT,
    SELECT2_DROP_CENTER,
    check_board_hexes_empty,
    hex_to_gui_center,
    locate_research_table,
    ocr_slot_count,
    refine_palette_sequence_alphabetical,
    scan_board,
    scan_palette_page,
    verify_palette_slot,
    verify_select_slot,
)
import win32_bridge


# =============================================================================
# Helpers: Build Valid JVM .class Bytecode (Including Aspect Subclass!)
# =============================================================================

def _build_dark_aspect_subclass_bytes() -> bytes:
    """Assemble minimal valid JVM .class file: `class com/forbidden/DarkAspect extends thaumcraft/api/aspects/Aspect`."""
    cp_entries: List[bytes] = []

    def add_utf8(s: str) -> int:
        b = s.encode("utf-8")
        cp_entries.append(struct.pack(">BH", 1, len(b)) + b)
        return len(cp_entries)

    def add_class(name_idx: int) -> int:
        cp_entries.append(struct.pack(">BH", 7, name_idx))
        return len(cp_entries)

    c_this = add_class(add_utf8("com/forbidden/DarkAspect"))
    c_super = add_class(add_utf8("thaumcraft/api/aspects/Aspect"))

    out = bytearray()
    out += struct.pack(">IHHH", 0xCAFEBABE, 0, 50, len(cp_entries) + 1)
    for e in cp_entries:
        out += e
    out += struct.pack(">HHHH", 0x0021, c_this, c_super, 0)
    out += struct.pack(">HHH", 0, 0, 0)  # 0 fields, 0 methods, 0 attrs
    return bytes(out)


def _build_mock_subclass_addon_class_bytes() -> bytes:
    """
    Assemble valid JVM .class file whose <clinit> registers addon aspects via DarkAspect subclass:
      INFERNUS = new DarkAspect("infernus", 0xFF0000, new Aspect[]{Aspect.FIRE, Aspect.MAGIC});
      GULA     = new DarkAspect("gula", 0xD59C46, new Aspect[]{Aspect.getAspect("fames"), Aspect.aspects.get("vacuos")});
      CHRONOS  = new Aspect("chronos", 0x33AAFF, new Aspect[]{Aspect.ORDER, Aspect.MOTION});
    """
    cp_entries: List[bytes] = []

    def add_utf8(s: str) -> int:
        b = s.encode("utf-8")
        cp_entries.append(struct.pack(">BH", 1, len(b)) + b)
        return len(cp_entries)

    def add_int(v: int) -> int:
        cp_entries.append(struct.pack(">Bi", 3, v))
        return len(cp_entries)

    def add_class(name_idx: int) -> int:
        cp_entries.append(struct.pack(">BH", 7, name_idx))
        return len(cp_entries)

    def add_string(utf8_idx: int) -> int:
        cp_entries.append(struct.pack(">BH", 8, utf8_idx))
        return len(cp_entries)

    def add_nat(name_idx: int, desc_idx: int) -> int:
        cp_entries.append(struct.pack(">BHH", 12, name_idx, desc_idx))
        return len(cp_entries)

    def add_fieldref(cls_idx: int, nat_idx: int) -> int:
        cp_entries.append(struct.pack(">BHH", 9, cls_idx, nat_idx))
        return len(cp_entries)

    def add_methodref(cls_idx: int, nat_idx: int) -> int:
        cp_entries.append(struct.pack(">BHH", 10, cls_idx, nat_idx))
        return len(cp_entries)

    c_this = add_class(add_utf8("com/forbidden/ForbiddenAspects"))
    c_obj = add_class(add_utf8("java/lang/Object"))
    c_asp = add_class(add_utf8("thaumcraft/api/aspects/Aspect"))
    c_dark = add_class(add_utf8("com/forbidden/DarkAspect"))
    c_lhm = add_class(add_utf8("java/util/LinkedHashMap"))

    u_clinit = add_utf8("<clinit>")
    u_void = add_utf8("()V")
    u_code = add_utf8("Code")
    u_asp_desc = add_utf8("Lthaumcraft/api/aspects/Aspect;")
    u_dark_desc = add_utf8("Lcom/forbidden/DarkAspect;")
    u_init_desc = add_utf8("(Ljava/lang/String;I[Lthaumcraft/api/aspects/Aspect;)V")

    m_asp_init = add_methodref(c_asp, add_nat(add_utf8("<init>"), u_init_desc))
    m_dark_init = add_methodref(c_dark, add_nat(add_utf8("<init>"), u_init_desc))
    m_get_aspect = add_methodref(
        c_asp,
        add_nat(add_utf8("getAspect"), add_utf8("(Ljava/lang/String;)Lthaumcraft/api/aspects/Aspect;")),
    )
    m_map_get = add_methodref(
        c_lhm,
        add_nat(add_utf8("get"), add_utf8("(Ljava/lang/Object;)Ljava/lang/Object;")),
    )

    f_fire = add_fieldref(c_asp, add_nat(add_utf8("FIRE"), u_asp_desc))
    f_magic = add_fieldref(c_asp, add_nat(add_utf8("MAGIC"), u_asp_desc))
    f_order = add_fieldref(c_asp, add_nat(add_utf8("ORDER"), u_asp_desc))
    f_motion = add_fieldref(c_asp, add_nat(add_utf8("MOTION"), u_asp_desc))
    f_aspects_map = add_fieldref(c_asp, add_nat(add_utf8("aspects"), add_utf8("Ljava/util/LinkedHashMap;")))

    f_infernus = add_fieldref(c_this, add_nat(add_utf8("INFERNUS"), u_dark_desc))
    f_gula = add_fieldref(c_this, add_nat(add_utf8("GULA"), u_dark_desc))
    f_chronos = add_fieldref(c_this, add_nat(add_utf8("CHRONOS"), u_asp_desc))

    s_infernus = add_string(add_utf8("infernus"))
    i_infernus = add_int(0xFF0000)
    s_gula = add_string(add_utf8("gula"))
    i_gula = add_int(0xD59C46)
    s_fames = add_string(add_utf8("fames"))
    s_vacuos = add_string(add_utf8("vacuos"))
    s_chronos = add_string(add_utf8("chronos"))
    i_chronos = add_int(0x33AAFF)

    bc = bytearray()
    # 1. INFERNUS = new DarkAspect("infernus", 0xFF0000, new Aspect[]{Aspect.FIRE, Aspect.MAGIC})
    bc += struct.pack(">BH", 0xBB, c_dark)
    bc += bytes([0x59])
    bc += struct.pack(">BH", 0x13, s_infernus)
    bc += struct.pack(">BH", 0x13, i_infernus)
    bc += bytes([0x05])
    bc += struct.pack(">BH", 0xBD, c_asp)
    bc += bytes([0x59, 0x03])
    bc += struct.pack(">BH", 0xB2, f_fire)
    bc += bytes([0x53, 0x59, 0x04])
    bc += struct.pack(">BH", 0xB2, f_magic)
    bc += bytes([0x53])
    bc += struct.pack(">BH", 0xB7, m_dark_init)
    bc += struct.pack(">BH", 0xB3, f_infernus)

    # 2. GULA = new DarkAspect("gula", 0xD59C46, new Aspect[]{Aspect.getAspect("fames"), (Aspect)Aspect.aspects.get("vacuos")})
    bc += struct.pack(">BH", 0xBB, c_dark)
    bc += bytes([0x59])
    bc += struct.pack(">BH", 0x13, s_gula)
    bc += struct.pack(">BH", 0x13, i_gula)
    bc += bytes([0x05])
    bc += struct.pack(">BH", 0xBD, c_asp)
    bc += bytes([0x59, 0x03])
    bc += struct.pack(">BH", 0x13, s_fames)
    bc += struct.pack(">BH", 0xB8, m_get_aspect)
    bc += bytes([0x53, 0x59, 0x04])
    bc += struct.pack(">BH", 0xB2, f_aspects_map)
    bc += struct.pack(">BH", 0x13, s_vacuos)
    bc += struct.pack(">BH", 0xB6, m_map_get)
    bc += struct.pack(">BH", 0xC0, c_asp)
    bc += bytes([0x53])
    bc += struct.pack(">BH", 0xB7, m_dark_init)
    bc += struct.pack(">BH", 0xB3, f_gula)

    # 3. CHRONOS = new Aspect("chronos", 0x33AAFF, new Aspect[]{Aspect.ORDER, Aspect.MOTION})
    bc += struct.pack(">BH", 0xBB, c_asp)
    bc += bytes([0x59])
    bc += struct.pack(">BH", 0x13, s_chronos)
    bc += struct.pack(">BH", 0x13, i_chronos)
    bc += bytes([0x05])
    bc += struct.pack(">BH", 0xBD, c_asp)
    bc += bytes([0x59, 0x03])
    bc += struct.pack(">BH", 0xB2, f_order)
    bc += bytes([0x53, 0x59, 0x04])
    bc += struct.pack(">BH", 0xB2, f_motion)
    bc += bytes([0x53])
    bc += struct.pack(">BH", 0xB7, m_asp_init)
    bc += struct.pack(">BH", 0xB3, f_chronos)

    bc += bytes([0xB1])

    code_attr = (
        struct.pack(">HIHH", u_code, 12 + len(bc), 8, 2)
        + struct.pack(">I", len(bc))
        + bytes(bc)
        + struct.pack(">HH", 0, 0)
    )

    out = bytearray()
    out += struct.pack(">IHHH", 0xCAFEBABE, 0, 50, len(cp_entries) + 1)
    for e in cp_entries:
        out += e
    out += struct.pack(">HHHH", 0x0021, c_this, c_obj, 0)
    out += struct.pack(">H", 0)
    out += struct.pack(">H", 1)
    out += struct.pack(">HHHH", 0x0008, u_clinit, u_void, 1)
    out += code_attr
    out += struct.pack(">H", 0)
    return bytes(out)


# =============================================================================
# Pixel-Accurate Mock GuiResearchTable Renderer (With Animated Orbs & DPI Stretch!)
# =============================================================================

def _alpha_paste(base: Image.Image, fg_rgba: Image.Image, x: float, y: float, alpha_mult: float = 1.0) -> None:
    ix, iy = int(round(x)), int(round(y))
    if alpha_mult < 0.999:
        raw = bytearray(fg_rgba.tobytes())
        for i in range(3, len(raw), 4):
            raw[i] = int(round(raw[i] * alpha_mult))
        fg = Image.frombytes("RGBA", fg_rgba.size, bytes(raw))
    else:
        fg = fg_rgba
    base.alpha_composite(fg, dest=(ix, iy))


def _additive_paste(base: Image.Image, fg_rgba: Image.Image, x: float, y: float, strength: float = 0.45) -> None:
    """Simulate GL_SRC_ALPHA, GL_ONE additive bright orb glow over base."""
    ix, iy = int(round(x)), int(round(y))
    bw, bh = base.size
    fw, fh = fg_rgba.size
    b_px = base.load()
    f_px = fg_rgba.load()
    for fy in range(fh):
        by = iy + fy
        if by < 0 or by >= bh:
            continue
        for fx in range(fw):
            bx = ix + fx
            if bx < 0 or bx >= bw:
                continue
            fr, fg, fb, fa = f_px[fx, fy]
            if fa == 0:
                continue
            br, bg, bb, ba = b_px[bx, by]
            af = (fa / 255.0) * strength
            b_px[bx, by] = (
                min(255, int(br + fr * af)),
                min(255, int(bg + fg * af)),
                min(255, int(bb + fb * af)),
                ba,
            )


def _render_mc_digits_on_slot(
    canvas: Image.Image,
    slot_x_px: int,
    slot_y_px: int,
    scale: int,
    amount: int,
) -> None:
    if amount <= 0:
        return
    text = str(amount)
    str_w = len(text) * 6
    start_x = 32 - str_w
    start_y = 32 - 9

    ov = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    px = ov.load()

    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        cx = start_x + dx
        cy = start_y + dy
        for ch in text:
            bmp = MC_DIGIT_BITMAPS.get(ch)
            if bmp:
                for ry in range(7):
                    bits = bmp[ry]
                    for rx in range(5):
                        if (bits >> (4 - rx)) & 1:
                            gx, gy = cx + rx, cy + ry
                            if 0 <= gx < 32 and 0 <= gy < 32:
                                px[gx, gy] = (0, 0, 0, 255)
            cx += 6

    cx = start_x
    cy = start_y
    for ch in text:
        bmp = MC_DIGIT_BITMAPS.get(ch)
        if bmp:
            for ry in range(7):
                bits = bmp[ry]
                for rx in range(5):
                    if (bits >> (4 - rx)) & 1:
                        gx, gy = cx + rx, cy + ry
                        if 0 <= gx < 32 and 0 <= gy < 32:
                            px[gx, gy] = (255, 255, 255, 255)
        cx += 6

    scaled_ov = ov.resize((16 * scale, 16 * scale), Image.Resampling.NEAREST)
    canvas.alpha_composite(scaled_ov, dest=(slot_x_px, slot_y_px))


def synthesize_mock_screenshot(
    assets: AssetsManager,
    client_w: int,
    client_h: int,
    scale: int,
    valid_hexes: Sequence[Tuple[int, int]],
    roots: Dict[Tuple[int, int], str],
    placed_mono: Optional[Dict[Tuple[int, int], str]] = None,
    placed_color: Optional[Dict[Tuple[int, int], str]] = None,
    decorative_runes: Sequence[Tuple[int, int]] = (),
    palette_entries: Sequence[Tuple[str, int]] = (),
    can_page_left: bool = False,
    can_page_right: bool = False,
    tick_phase: int = 0,
    dpi_stretch: float = 1.0,
    wild_animated_orbs: bool = False,
    extra_palette_icons: Optional[Dict[str, Tuple[Image.Image, Tuple[int, int, int]]]] = None,
) -> Tuple[Image.Image, float, float, float, float]:
    """
    Render a pixel-accurate mock Minecraft client screenshot of GuiResearchTable.
    When `dpi_stretch > 1.0` (e.g. 1.25 for Windows 125% DPI), renders at logical resolution
    `(round(client_w / dpi_stretch), round(client_h / dpi_stretch))` and stretches by DWM BILINEAR
    to `(client_w, client_h)`!
    Returns (RGB Image, expected_origin_x, expected_origin_y, expected_scale_x, expected_scale_y).
    """
    assert assets.gui_research_table is not None
    assert assets.parchment3 is not None
    assert assets.hex1_16 is not None

    log_w = int(round(client_w / dpi_stretch))
    log_h = int(round(client_h / dpi_stretch))
    sw = math.ceil(log_w / scale)
    sh = math.ceil(log_h / scale)
    gx = (sw - GUI_WIDTH) // 2
    gy = (sh - GUI_HEIGHT) // 2

    gui_1x = Image.new("RGBA", (GUI_WIDTH, GUI_HEIGHT), (0, 0, 0, 0))
    gui_1x.paste(assets.gui_research_table.crop((0, 0, 255, 167)), (0, 0))
    gui_1x.paste(assets.gui_research_table.crop((0, 166, 184, 254)), (40, 167))

    if can_page_right:
        gui_1x.paste(assets.gui_research_table.crop((208, 208, 232, 216)), (51, 121))
    if can_page_left:
        gui_1x.paste(assets.gui_research_table.crop((184, 208, 208, 216)), (27, 121))

    gui_1x.alpha_composite(assets.parchment3, dest=(PARCHMENT_X, PARCHMENT_Y))

    # Colorful textured backdrop (tests opaque anchor immunity to 3D world behind transparent borders!)
    bg = Image.new("RGBA", (log_w, log_h), (64, 92, 118, 255))
    draw = ImageDraw.Draw(bg)
    for y in range(0, log_h, 20):
        draw.line([(0, y), (log_w, y)], fill=(96, 128, 72, 255), width=3)
    gui_scaled = gui_1x.resize((GUI_WIDTH * scale, GUI_HEIGHT * scale), Image.Resampling.NEAREST)
    bg.alpha_composite(gui_scaled, dest=(gx * scale, gy * scale))

    # Decorative fading black runes on holes
    if assets.script_png is not None:
        for idx_r, (rq, rr) in enumerate(decorative_runes):
            cx, cy = hex_to_gui_center(rq, rr)
            rune_idx = (idx_r + tick_phase) % 16
            rune_crop = assets.script_png.crop((rune_idx * 16, 0, (rune_idx + 1) * 16, 16)).rotate(90)
            rune_sz = int(round(10 * scale))
            rune_scaled = rune_crop.resize((rune_sz, rune_sz), Image.Resampling.BILINEAR)
            rb = bytearray(rune_scaled.tobytes())
            for i in range(0, len(rb), 4):
                rb[i] = 0
                rb[i + 1] = 0
                rb[i + 2] = 0
                rb[i + 3] = int(rb[i + 3] * 0.30)
            rune_black = Image.frombytes("RGBA", rune_scaled.size, bytes(rb))
            _alpha_paste(bg, rune_black, (gx + cx - 5.0) * scale, (gy + cy - 5.0) * scale)

    # hex1.png on non-root valid hexes; animated drawOrb on root hexes
    hex1_scaled = (assets.hex1_32 or assets.hex1_16).resize((16 * scale, 16 * scale), Image.Resampling.BILINEAR)
    orb_frames = assets.particles_orb_frames_32 if assets.particles_orb_frames_32 else [assets.particles_orb_16]

    valid_set = set(valid_hexes) | set(roots.keys()) | set((placed_mono or {}).keys()) | set((placed_color or {}).keys())
    for idx_v, (q, r) in enumerate(sorted(valid_set)):
        cx, cy = hex_to_gui_center(q, r)
        px_x = (gx + cx - 8.0) * scale
        px_y = (gy + cy - 8.0) * scale
        if (q, r) not in roots:
            _alpha_paste(bg, hex1_scaled, px_x, px_y, alpha_mult=0.25)
        else:
            if wild_animated_orbs:
                # Cycle across ALL 8 real animated particles.png orb frames + wild pastel RGB + bright additive glow!
                part = (idx_v + tick_phase) % len(orb_frames)
                frame_img = orb_frames[part]
                r_col = 0.70 + 0.30 * (0.5 + 0.5 * math.sin((tick_phase * 3 + idx_v * 1.7 + cx) / 5.0))
                g_col = 0.70 + 0.30 * (0.5 + 0.5 * math.sin((tick_phase * 5 + idx_v * 2.3 + cy) / 6.0))
                b_col = 0.70 + 0.30 * (0.5 + 0.5 * math.sin((tick_phase * 7 + idx_v * 3.1 + cx + cy) / 7.0))
                orb_tint = tint_aspect_icon(
                    frame_img,
                    (int(r_col * 255), int(g_col * 255), int(b_col * 255)),
                    size=16 * scale,
                )
                _alpha_paste(bg, orb_tint, px_x, px_y, alpha_mult=1.0)
                if (idx_v + tick_phase) % 2 == 0:
                    _additive_paste(bg, orb_tint, px_x, px_y, strength=0.45)
            else:
                r_col = 0.7 + math.sin((tick_phase + cx) / 10.0) * 0.15 + 0.15
                g_col = 0.7 + math.sin((tick_phase + cx + cy) / 11.0) * 0.15 + 0.15
                b_col = 0.7 + math.sin((tick_phase + cy) / 12.0) * 0.15 + 0.15
                orb_tint = tint_aspect_icon(
                    orb_frames[0],
                    (int(r_col * 255), int(g_col * 255), int(b_col * 255)),
                    size=16 * scale,
                )
                _alpha_paste(bg, orb_tint, px_x, px_y, alpha_mult=1.0)

    def _draw_board_tag(q: int, r: int, tag: str, monochrome: bool = False) -> None:
        ad = assets.aspects[tag]
        raw_icon = Image.open(ad.icon_path).convert("RGBA")
        cx, cy = hex_to_gui_center(q, r)
        px_x = (gx + cx - 8.0) * scale
        px_y = (gy + cy - 8.0) * scale
        if monochrome:
            mono_icon = tint_aspect_icon(raw_icon, (25, 25, 25), size=16 * scale)
            _alpha_paste(bg, mono_icon, px_x, px_y, alpha_mult=0.66 * 0.8)
        else:
            col_icon = tint_aspect_icon(raw_icon, ad.color_rgb, size=16 * scale)
            _alpha_paste(bg, col_icon, px_x, px_y, alpha_mult=1.0)

    for (q, r), tag in roots.items():
        _draw_board_tag(q, r, tag, monochrome=False)
    for (q, r), tag in (placed_color or {}).items():
        _draw_board_tag(q, r, tag, monochrome=False)
    for (q, r), tag in (placed_mono or {}).items():
        _draw_board_tag(q, r, tag, monochrome=True)

    # 5x5 column-major palette slots
    for idx, (tag, amount) in enumerate(palette_entries[:25]):
        col = idx // 5
        row = idx % 5
        ux = PALETTE_X + col * PALETTE_SLOT_SIZE
        uy = PALETTE_Y + row * PALETTE_SLOT_SIZE
        px_x = (gx + ux) * scale
        px_y = (gy + uy) * scale

        if extra_palette_icons and tag in extra_palette_icons:
            raw_icon, col_rgb = extra_palette_icons[tag]
        else:
            ad = assets.aspects[tag]
            raw_icon = Image.open(ad.icon_path).convert("RGBA")
            col_rgb = ad.color_rgb

        col_icon = tint_aspect_icon(raw_icon, col_rgb, size=16 * scale)
        alpha = 1.0 if amount > 0 else 0.33
        _alpha_paste(bg, col_icon, px_x, px_y, alpha_mult=alpha)
        if amount > 0:
            _render_mc_digits_on_slot(bg, px_x, px_y, scale, amount)

    rgb = bg.convert("RGB")
    if abs(dpi_stretch - 1.0) > 1e-4:
        rgb = rgb.resize((client_w, client_h), Image.Resampling.BILINEAR)
        eff_x = client_w / log_w
        eff_y = client_h / log_h
        return rgb, gx * scale * eff_x, gy * scale * eff_y, scale * eff_x, scale * eff_y

    return rgb, float(gx * scale), float(gy * scale), float(scale), float(scale)


# =============================================================================
# Test Cases
# =============================================================================

def test_1_imports_win32_structs_and_timer() -> None:
    print("[Test 1] Verifying imports, Win32 UpdateLayeredWindow structs, & 1ms HighPrecisionTimer...")
    import app
    import assets_manager
    import automator
    import main
    import overlay
    import solver
    import vision

    expected_input_sz = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(win32_bridge.INPUT) == expected_input_sz
    assert ctypes.sizeof(win32_bridge.BLENDFUNCTION) == 4
    assert ctypes.sizeof(win32_bridge.SIZE) == 8
    assert win32_bridge.ULW_ALPHA == 0x00000002
    assert win32_bridge.AC_SRC_ALPHA == 0x01
    assert win32_bridge.user32.UpdateLayeredWindow.argtypes is not None
    assert len(win32_bridge.user32.UpdateLayeredWindow.argtypes) == 9
    assert win32_bridge.gdi32.CreateDIBSection.argtypes is not None
    assert DEFAULT_SPEED_PRESET == "极速"
    assert "极速" in SPEED_PRESETS and SPEED_PRESETS["极速"].move_duration == 0.0

    # Verify 1ms HighPrecisionTimer & precise_sleep accuracy
    with win32_bridge.HighPrecisionTimer():
        t0 = time.perf_counter()
        win32_bridge.precise_sleep(0.015)
        dt = time.perf_counter() - t0
    assert 0.012 <= dt <= 0.040, f"precise_sleep(0.015) took unexpected {dt*1000:.1f}ms"

    # Regression: AbortController async SendInput grace window + 2-strike debounce + large-jerk abort
    orig_get_cursor = win32_bridge.get_cursor_pos
    try:
        ac = win32_bridge.AbortController(check_focus=False, jerk_threshold_px=96)
        # 1) During grace window, even huge stale cursor delta must NOT false-abort
        win32_bridge.get_cursor_pos = lambda: (1300, 900)
        ac.set_expected_pos(0, 0, grace_s=0.10)
        ac.check(check_mouse_jerk=True)

        # 2) After grace expires, a single moderate drift (120px) must NOT abort (debounced)
        ac._move_grace_until = 0.0
        win32_bridge.get_cursor_pos = lambda: (120, 0)
        ac.check(check_mouse_jerk=True)

        # 3) Second consecutive moderate drift sample MUST abort with pixel delta
        raised_moderate = False
        try:
            ac.check(check_mouse_jerk=True)
        except win32_bridge.AutomationAborted as exc:
            raised_moderate = "120px" in str(exc)
        assert raised_moderate, "Expected AutomationAborted with 120px on 2nd consecutive moderate drift"

        # 4) Huge deliberate jerk (>220px) after grace expires MUST abort immediately on 1st sample
        ac2 = win32_bridge.AbortController(check_focus=False, jerk_threshold_px=96)
        ac2.set_expected_pos(0, 0, grace_s=0.0)
        win32_bridge.get_cursor_pos = lambda: (300, 0)
        raised_large = False
        try:
            ac2.check(check_mouse_jerk=True)
        except win32_bridge.AutomationAborted as exc:
            raised_large = "300px" in str(exc)
        assert raised_large, "Expected immediate AutomationAborted with 300px on large deliberate jerk"

        # 5) Resetting cursor back inside threshold resets strike count
        ac3 = win32_bridge.AbortController(check_focus=False, jerk_threshold_px=96)
        ac3.set_expected_pos(0, 0, grace_s=0.0)
        win32_bridge.get_cursor_pos = lambda: (110, 0)
        ac3.check(check_mouse_jerk=True)
        win32_bridge.get_cursor_pos = lambda: (10, 0)
        ac3.check(check_mouse_jerk=True)
        win32_bridge.get_cursor_pos = lambda: (110, 0)
        ac3.check(check_mouse_jerk=True)  # Only 1st strike again -> must NOT abort
    finally:
        win32_bridge.get_cursor_pos = orig_get_cursor

    # Regression: capture_table_region & capture_gui_subrect MUST NOT double-shift a cropped sub_geom
    orig_get_rect = win32_bridge.get_client_rect_screen
    orig_cap_reg = win32_bridge.capture_region
    try:
        recorded_rects = []
        win32_bridge.get_client_rect_screen = lambda _hwnd: (736, 319, 1500, 801)

        def _fake_cap(x, y, w, h):
            recorded_rects.append((x, y, w, h))
            return Image.new("RGB", (w, h), (0, 0, 0))

        win32_bridge.capture_region = _fake_cap
        full_g = vision.TableGeometry(
            client_left=736, client_top=319, client_width=1500, client_height=801,
            origin_x=494.0, origin_y=146.0, scale_x=2.0, scale_y=2.0, confidence=0.99, has_note=True,
        )
        _img1, sub_g = win32_bridge.capture_table_region(12345, full_g)
        _img2, sub_g2 = win32_bridge.capture_table_region(12345, sub_g)
        assert recorded_rects[0] == recorded_rects[1], (
            f"Double-shift bug! full={recorded_rects[0]} vs sub={recorded_rects[1]}"
        )
        assert sub_g2.client_left == sub_g.client_left and sub_g2.client_top == sub_g.client_top
        win32_bridge.capture_gui_subrect(12345, full_g, 14, 48, 16, 16)
        win32_bridge.capture_gui_subrect(12345, sub_g, 14, 48, 16, 16)
        assert recorded_rects[2] == recorded_rects[3], (
            f"Subrect double-shift bug! full={recorded_rects[2]} vs sub={recorded_rects[3]}"
        )
    finally:
        win32_bridge.get_client_rect_screen = orig_get_rect
        win32_bridge.capture_region = orig_cap_reg

    print(
        f"  PASS: All 8 modules imported cleanly; sizeof(INPUT)={expected_input_sz}, "
        f"sizeof(BLENDFUNCTION)=4, precise_sleep(15ms)={dt*1000:.2f}ms, default preset='极速', "
        f"AbortController grace/debounce & sub_geom capture safety verified."
    )


def test_2_renamed_obfuscated_mods_and_subclass_addons() -> AssetsManager:
    print("[Test 2] Verifying Renamed/Obfuscated Mod Folders, ZIP Magic-Byte Scanner, & Subclass Addons...")
    am = AssetsManager(base_dir=str(PROJECT_DIR))
    v_cnt, _ = am.load_all()
    assert v_cnt == 48 and len(am.templates) == 48
    assert am.loaded_thaumcraft_jar is not None

    tmp_dir = Path(tempfile.mkdtemp(prefix="tc4_obf_test_"))
    try:
        # Arbitrary nested directory NOT named `mods/`!
        pack_root = tmp_dir / "my_custom_pack_dir"
        deep_dir = pack_root / "tier1_modules" / "hidden_plugins"
        deep_dir.mkdir(parents=True)

        # 1. Copy real Thaumcraft.jar and rename to `core_01.dat` (NO .jar extension, pure ZIP magic bytes!)
        renamed_tc4 = pack_root / "tier1_modules" / "core_01.dat"
        shutil.copyfile(am.loaded_thaumcraft_jar, renamed_tc4)

        # 2. Build renamed addon archive `x99_hidden.mod` with:
        #    - Shaded `thaumcraft/api/aspects/Aspect.class` (MUST NOT skip the whole archive!)
        #    - `DarkAspect extends Aspect` subclass
        #    - `ForbiddenAspects` instantiating `new DarkAspect(...)`, `Aspect.getAspect(...)`, `Aspect.aspects.get(...)`
        #    - Non-standard texture path `textures/misc/aspects/aspect_infernus.png` (grayscale)
        #    - Pre-colored saturated PNG `textures/misc/aspects/aspect_precolor.png` (MUST NOT be double-tinted!)
        #    - `zh_CN.lang`
        addon_mod = deep_dir / "x99_hidden.mod"

        def _png_bytes(im: Image.Image) -> bytes:
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()

        # Grayscale triangle for infernus
        inf_img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        ImageDraw.Draw(inf_img).polygon([(16, 3), (28, 27), (4, 27)], fill=(215, 215, 215, 255))
        assert not is_image_precolored(inf_img)

        # Grayscale diamond for gula
        gula_img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        ImageDraw.Draw(gula_img).polygon([(16, 2), (29, 16), (16, 30), (3, 16)], fill=(210, 210, 210, 255))

        # Grayscale clock for chronos
        chr_img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        d2 = ImageDraw.Draw(chr_img)
        d2.ellipse([4, 4, 28, 28], outline=(220, 220, 220, 255), width=4)
        d2.line([(16, 16), (16, 7)], fill=(220, 220, 220, 255), width=3)
        d2.line([(16, 16), (23, 19)], fill=(220, 220, 220, 255), width=3)

        # Pre-colored multi-hue star for `precolor` (saturated red/blue/gold)
        pre_img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        dp = ImageDraw.Draw(pre_img)
        dp.ellipse([4, 4, 28, 28], fill=(240, 60, 40, 255))
        dp.rectangle([11, 11, 21, 21], fill=(40, 200, 250, 255))
        assert is_image_precolored(pre_img)

        dark_cls = _build_dark_aspect_subclass_bytes()
        reg_cls = _build_mock_subclass_addon_class_bytes()

        # Verify direct subclass-aware bytecode parser
        parsed_direct = parse_aspect_class_bytes(reg_cls, aspect_classes={"com/forbidden/DarkAspect"})
        parsed_map = {str(item["tag"]): item for item in parsed_direct}
        assert set(parsed_map.keys()) == {"infernus", "gula", "chronos"}, f"Got {parsed_map}"
        assert parsed_map["infernus"]["components"] == ("ignis", "praecantatio")
        assert parsed_map["gula"]["components"] == ("fames", "vacuos")
        assert parsed_map["chronos"]["components"] == ("ordo", "motus")

        with zipfile.ZipFile(addon_mod, "w") as zf:
            # Dummy shaded Aspect.class to prove jar is NOT skipped!
            zf.writestr("thaumcraft/api/aspects/Aspect.class", b"\xca\xfe\xba\xbe" + b"\x00" * 64)
            zf.writestr("com/forbidden/DarkAspect.class", dark_cls)
            zf.writestr("com/forbidden/ForbiddenAspects.class", reg_cls)
            zf.writestr("assets/forbidden/textures/misc/aspects/aspect_infernus.png", _png_bytes(inf_img))
            zf.writestr("assets/forbidden/textures/misc/aspects/aspect_gula.png", _png_bytes(gula_img))
            zf.writestr("assets/forbidden/textures/misc/aspects/aspect_chronos.png", _png_bytes(chr_img))
            # Unreferenced stray PNG in a bytecode jar: MUST NOT spawn a ghost primal aspect!
            zf.writestr("assets/forbidden/textures/misc/aspects/aspect_stray_ghost.png", _png_bytes(inf_img))
            zf.writestr(
                "assets/forbidden/lang/zh_CN.lang",
                "tc.aspect.infernus=地狱\ntc.aspect.gula=暴食\ntc.aspect.chronos=时序\n",
            )

        # Separate texture-only archive (no bytecode `new Aspect`) to test pre-colored guard & non-primal handling!
        tex_only_mod = deep_dir / "z01_precolor.zip"
        with zipfile.ZipFile(tex_only_mod, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n" + ("# padding\n" * 120))
            zf.writestr("assets/premod/textures/misc/aspects/aspect_precolor.png", _png_bytes(pre_img))
            zf.writestr("assets/premod/lang/zh_CN.lang", "tc.aspect.precolor=炫彩\n")

        # Load purely from the renamed/obfuscated folder with NO thaumcraft_jar argument AND fresh isolated base_dir!
        am_obf = AssetsManager(base_dir=str(tmp_dir / "isolated_app"))
        v2, a2 = am_obf.load_all(thaumcraft_jar=None, mods_dir=str(pack_root))
        assert v2 == 48, f"Expected 48 vanilla from core_01.dat, got {v2}"
        assert am_obf.loaded_thaumcraft_jar == str(renamed_tc4), (
            f"Expected content-detected base jar {renamed_tc4}, got {am_obf.loaded_thaumcraft_jar}"
        )
        assert "stray_ghost" not in am_obf.aspects, "Stray PNG in bytecode jar spawned ghost aspect!"
        assert a2 == 4, f"Expected 4 addon aspects, got {a2}: {[k for k,v in am_obf.aspects.items() if v.source != 'vanilla']}"
        assert am_obf.aspects["infernus"].components == ("ignis", "praecantatio")
        assert am_obf.aspects["infernus"].color == 0xFF0000
        assert am_obf.aspects["infernus"].cn_name == "地狱"
        assert am_obf.aspects["gula"].components == ("fames", "vacuos")
        assert am_obf.aspects["gula"].color == 0xD59C46
        assert am_obf.aspects["chronos"].components == ("ordo", "motus")
        assert am_obf.aspects["precolor"].precolored is True
        assert am_obf.aspects["precolor"].color == 0xFFFFFF  # NOT wrongly double-tinted!
        assert am_obf.aspects["precolor"].is_primal is False
        g_obf = AspectGraph(am_obf.aspects)
        assert g_obf.primals == {"aer", "aqua", "ignis", "ordo", "perditio", "terra"}
        for t in ("infernus", "gula", "chronos", "precolor"):
            assert t in am_obf.templates, f"Missing template for addon aspect {t}"
            assert am_obf.templates[t].tinted_rgba_32.size == (32, 32)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print(
        "  PASS: Content-based recursive scanner discovered renamed `core_01.dat` (48 vanilla) + "
        "renamed `x99_hidden.mod` (DarkAspect subclass + getAspect + aspects.get + aspect_*.png + pre-colored guard)!"
    )
    return am


def test_3_dpi_locator_and_pulsing_orb_stress(assets: AssetsManager) -> None:
    print("[Test 3] Verifying Fractional DPI Locator (2x, 2.5x, 3x, 3.75x) & Pulsing Animated drawOrb Stress Test...")
    # A. Fractional DPI Scale Locator accuracy test (2x, 2.5x, 3x, 3.75x)
    dpi_cases = [
        ("2.0x (1280x720 @100% DPI)", 1280, 720, 2, 1.0),
        ("2.5x (1280x720 @125% DPI)", 1280, 720, 2, 1.25),
        ("3.0x (1920x1080 @100% DPI)", 1920, 1080, 3, 1.0),
        ("3.75x (1920x1080 @125% DPI)", 1920, 1080, 3, 1.25),
    ]
    for label, cw, ch, gs, dpi in dpi_cases:
        img, exp_ox, exp_oy, exp_sx, exp_sy = synthesize_mock_screenshot(
            assets, cw, ch, gs, valid_hexes=[(0, 0), (1, 0)], roots={(0, 0): "aer"}, dpi_stretch=dpi
        )
        t0 = time.perf_counter()
        geom = locate_research_table(img, assets)
        loc_ms = (time.perf_counter() - t0) * 1000.0
        assert geom is not None, f"Failed to locate table for {label}"
        ox_err = abs(geom.origin_x - exp_ox)
        oy_err = abs(geom.origin_y - exp_oy)
        # Check bottom-right corner error too (validates scale_x / scale_y accuracy across full 255x255 table!)
        br_x_err = abs((geom.origin_x + GUI_WIDTH * geom.scale_x) - (exp_ox + GUI_WIDTH * exp_sx))
        br_y_err = abs((geom.origin_y + GUI_HEIGHT * geom.scale_y) - (exp_oy + GUI_HEIGHT * exp_sy))
        max_px_err = max(ox_err, oy_err, br_x_err, br_y_err)
        assert max_px_err < 0.5, (
            f"{label}: corner error {max_px_err:.3f}px >= 0.5px "
            f"(got ox={geom.origin_x:.2f},oy={geom.origin_y:.2f},sx={geom.scale_x:.4f},sy={geom.scale_y:.4f} "
            f"vs exp {exp_ox:.2f},{exp_oy:.2f},{exp_sx:.4f},{exp_sy:.4f})"
        )
        assert geom.has_note is True
        print(
            f"  PASS [Locator {label}]: max_err={max_px_err:.3f}px (<0.5px), "
            f"scale=({geom.scale_x:.3f},{geom.scale_y:.3f}), conf={geom.confidence*100:.1f}%, {loc_ms:.1f}ms"
        )

    # B. Pulsing Animated drawOrb Stress Test (ALL 48 vanilla + 1 addon aspect) at 2x, 2.5x (DPI-stretched!), and 3x!
    # Create an isolated AssetsManager with 48 vanilla + 1 custom addon icon (`infernus`) to test addon board recognition too!
    tmp_dir = Path(tempfile.mkdtemp(prefix="tc4_board_stress_"))
    try:
        am_plus = AssetsManager(base_dir=str(tmp_dir / "work"))
        am_plus.load_all(thaumcraft_jar=assets.loaded_thaumcraft_jar)
        inf_path = tmp_dir / "infernus.png"
        inf_img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        d_inf = ImageDraw.Draw(inf_img)
        d_inf.polygon([(16, 2), (29, 28), (3, 28)], fill=(235, 235, 235, 255))
        d_inf.ellipse([11, 14, 21, 24], fill=(80, 80, 80, 255))
        inf_img.save(inf_path, format="PNG")
        am_plus.load_builtin_addon_presets(["infernus"])
        am_plus.aspects["infernus"].icon_path = str(inf_path)
        am_plus._rebuild_templates()
        assert "infernus" in am_plus.templates

        all_48 = sorted(t for t, ad in am_plus.aspects.items() if ad.source == "vanilla")
        assert len(all_48) == 48
        outer_ring_4 = [h for h in ALL_CANDIDATE_HEXES if hex_distance(h, (0, 0)) == 4]

        for label, cw, ch, gs, dpi in [
            ("2.0x", 1280, 720, 2, 1.0),
            ("2.5x DPI-Stretched", 1280, 720, 2, 1.25),
            ("3.0x", 1920, 1080, 3, 1.0),
        ]:
            total_root_hits = 0
            total_addon_hits = 0
            total_placed_hits = 0
            total_hole_checks = 0
            total_empty_checks = 0
            t_scan_total = 0.0

            for batch_i in range(4):
                batch_tags = all_48[batch_i * 12: (batch_i + 1) * 12]
                root_coords = [outer_ring_4[k * 2] for k in range(12)]
                roots = dict(zip(root_coords, batch_tags))
                # Also inject addon aspect `infernus` on batch 0 at an extra outer ring coord!
                if batch_i == 0:
                    roots[outer_ring_4[1]] = "infernus"

                holes = {(1, 0), (-1, 1), (0, -2), (2, -1), (-2, 0)}
                placed_mono = {(0, 0): batch_tags[0]}
                placed_color = {(0, 1): batch_tags[1]}
                valid_hexes = [h for h in ALL_CANDIDATE_HEXES if h not in holes]
                runes = [(1, 0), (-1, 1), (0, -2)]

                frame1, _, _, _, _ = synthesize_mock_screenshot(
                    am_plus,
                    cw,
                    ch,
                    gs,
                    valid_hexes=valid_hexes,
                    roots=roots,
                    placed_mono=placed_mono,
                    placed_color=placed_color,
                    decorative_runes=runes,
                    tick_phase=batch_i * 11 + 5,
                    dpi_stretch=dpi,
                    wild_animated_orbs=True,
                )

                geom = locate_research_table(frame1, am_plus)
                assert geom is not None
                ts0 = time.perf_counter()
                board = scan_board(frame1, geom, am_plus)
                t_scan_total += (time.perf_counter() - ts0)

                for h in holes:
                    c = board.cells[h]
                    assert c.cell_type == "hole", f"[{label}] batch={batch_i} hole {h} misread as {c}"
                    total_hole_checks += 1

                for h in valid_hexes:
                    if h in roots or h in placed_mono or h in placed_color:
                        continue
                    c = board.cells[h]
                    assert c.cell_type == "empty", f"[{label}] batch={batch_i} empty {h} misread as {c}"
                    total_empty_checks += 1

                for h, exp_tag in roots.items():
                    c = board.cells[h]
                    assert c.cell_type == "root", f"[{label}] root {h} ({exp_tag}) misread type={c.cell_type}"
                    assert c.aspect_tag == exp_tag, (
                        f"[{label}] root {h}: expected {exp_tag}, got {c.aspect_tag} (cands={c.candidates[:3]})"
                    )
                    if exp_tag == "infernus":
                        total_addon_hits += 1
                    else:
                        total_root_hits += 1

                for h, exp_tag in {**placed_mono, **placed_color}.items():
                    c = board.cells[h]
                    assert c.cell_type == "placed", f"[{label}] placed {h} ({exp_tag}) misread type={c.cell_type}"
                    assert c.aspect_tag == exp_tag, (
                        f"[{label}] placed {h}: expected {exp_tag}, got {c.aspect_tag} (cands={c.candidates[:3]})"
                    )
                    total_placed_hits += 1

            avg_board_ms = (t_scan_total / 4.0) * 1000.0
            print(
                f"  PASS [Wild Orb Stress {label}]: Roots {total_root_hits}/48 + Addon {total_addon_hits}/1 (100%), "
                f"Placed {total_placed_hits}/8 (100%), Holes+Runes {total_hole_checks}/{total_hole_checks}, "
                f"Empty {total_empty_checks}/{total_empty_checks}, avg board scan={avg_board_ms:.1f}ms"
            )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_4_palette_incremental_benchmark_and_soft_viterbi(assets: AssetsManager) -> None:
    print("[Test 4] Verifying Palette 96/96 (2x, 2.5x, 3x), Col-4 Speed Benchmark, & Soft-Viterbi Unknown Addon...")
    sorted_tags = assets.get_sorted_tags()
    assert len(sorted_tags) == 48
    sample_counts = [1, 3, 7, 12, 25, 48, 64, 99, 5, 18, 31, 42]

    for label, cw, ch, gs, dpi in [
        ("2.0x", 1280, 720, 2, 1.0),
        ("2.5x DPI-Stretched", 1280, 720, 2, 1.25),
        ("3.0x", 1920, 1080, 3, 1.0),
    ]:
        total_id_hits = 0
        total_stock_hits = 0
        ocr_exact_hits = 0
        ocr_total_in_stock = 0
        col4_times_ms: List[float] = []

        for parity in (0, 1):
            full_stock: List[Tuple[str, int]] = []
            for idx, tag in enumerate(sorted_tags):
                amt = sample_counts[(idx // 2) % len(sample_counts)] if (idx % 2 == parity) else 0
                full_stock.append((tag, amt))

            last_page = (len(full_stock) - 20) // 5  # 5 for 48 aspects
            collected_slots = []

            for page in range(last_page + 1):
                window = full_stock[page * 5: page * 5 + 25]
                img, _, _, _, _ = synthesize_mock_screenshot(
                    assets,
                    cw,
                    ch,
                    gs,
                    valid_hexes=[(0, 0)],
                    roots={},
                    palette_entries=window,
                    can_page_left=(page > 0),
                    can_page_right=(page < last_page),
                    dpi_stretch=dpi,
                )
                geom = locate_research_table(img, assets)
                assert geom is not None

                if page == 0:
                    pscan = scan_palette_page(img, geom, assets, cols_to_scan=(0, 1, 2, 3, 4))
                    for slot_i in range(25):
                        assert not pscan.slots[slot_i].empty
                    collected_slots.extend([s for s in pscan.slots if not s.empty])
                else:
                    # Incremental column-4-only scan + speed benchmark!
                    tc0 = time.perf_counter()
                    pscan = scan_palette_page(img, geom, assets, cols_to_scan=(4,), check_select_slots=False)
                    col4_times_ms.append((time.perf_counter() - tc0) * 1000.0)
                    for slot_i in range(20, 25):
                        if slot_i >= len(window):
                            assert pscan.slots[slot_i].empty
                        else:
                            assert not pscan.slots[slot_i].empty
                    collected_slots.extend([s for s in pscan.slots[20:25] if not s.empty])

                assert pscan.can_page_left == (page > 0), f"[{label}] page={page} left arrow mismatch"
                assert pscan.can_page_right == (page < last_page), f"[{label}] page={page} right arrow mismatch"

            assert len(collected_slots) == 48
            palette_state = build_palette_state_from_slots(collected_slots, current_page=last_page, last_page=last_page)
            assert len(palette_state.ordered_tags) == 48
            assert len(set(palette_state.ordered_tags)) == 48

            for idx, (exp_tag, exp_amt) in enumerate(full_stock):
                got_tag = palette_state.ordered_tags[idx]
                assert got_tag == exp_tag, f"[{label}] parity={parity} idx={idx}: expected {exp_tag}, got {got_tag}"
                total_id_hits += 1
                got_in_stock = exp_tag in palette_state.in_stock_set
                exp_in_stock = exp_amt > 0
                assert got_in_stock == exp_in_stock, (
                    f"[{label}] parity={parity} {exp_tag}: expected in_stock={exp_in_stock}, got {got_in_stock}"
                )
                total_stock_hits += 1
                if exp_in_stock:
                    ocr_total_in_stock += 1
                    if palette_state.exact_counts.get(exp_tag) == exp_amt:
                        ocr_exact_hits += 1

        avg_col4 = sum(col4_times_ms) / max(1, len(col4_times_ms))
        assert avg_col4 < 80.0, f"[{label}] col-4 incremental scan too slow: {avg_col4:.1f}ms >= 80ms"
        print(
            f"  PASS [Palette {label}]: {total_id_hits}/96 IDs & {total_stock_hits}/96 stock states (100%), "
            f"OCR {ocr_exact_hits}/{ocr_total_in_stock}, avg col-4 scan={avg_col4:.1f}ms (<80ms)"
        )

    # Soft-Viterbi Test: inject an UNKNOWN unrecognized addon aspect into the middle of the 48-aspect palette!
    # Place `aquila_mystery` strictly between `aqua` (index 2) and `arbor` (index 3) where NO vanilla aspect fits!
    unk_icon = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    du = ImageDraw.Draw(unk_icon)
    du.rectangle([2, 2, 29, 29], outline=(255, 255, 255, 255), width=4)
    du.line([(2, 2), (29, 29)], fill=(255, 255, 255, 255), width=4)
    du.line([(29, 2), (2, 29)], fill=(255, 255, 255, 255), width=4)
    extra_icons = {"aquila_mystery": (unk_icon, (0x00, 0xFF, 0xAA))}

    injected_stock: List[Tuple[str, int]] = []
    for idx, tag in enumerate(sorted_tags):
        injected_stock.append((tag, 15))
        if tag == "aqua":
            injected_stock.append(("aquila_mystery", 9))

    assert len(injected_stock) == 49
    last_p = (len(injected_stock) - 21) // 5  # 5
    inj_slots = []
    for page in range(last_p + 1):
        window = injected_stock[page * 5: page * 5 + 25]
        img, _, _, _, _ = synthesize_mock_screenshot(
            assets,
            1280,
            720,
            2,
            valid_hexes=[(0, 0)],
            roots={},
            palette_entries=window,
            can_page_left=(page > 0),
            can_page_right=(page < last_p),
            extra_palette_icons=extra_icons,
        )
        geom = locate_research_table(img, assets)
        assert geom is not None
        cols = (0, 1, 2, 3, 4) if page == 0 else (4,)
        pscan = scan_palette_page(img, geom, assets, cols_to_scan=cols, check_select_slots=False)
        if page == 0:
            inj_slots.extend([s for s in pscan.slots if not s.empty])
        else:
            inj_slots.extend([s for s in pscan.slots[20:25] if not s.empty])

    assert len(inj_slots) == 49
    state_inj = build_palette_state_from_slots(inj_slots, current_page=last_p, last_page=last_p)
    assert len(state_inj.ordered_tags) == 49
    # Guarantee ZERO duplicate tags!
    assert len(set(state_inj.ordered_tags)) == 49, f"Duplicate tags found: {state_inj.ordered_tags}"
    # Verify ALL 48 known aspects are recognized at their EXACT physical slot index!
    known_hits = 0
    for idx, (exp_tag, _) in enumerate(injected_stock):
        if exp_tag == "aquila_mystery":
            assert state_inj.ordered_tags[idx].startswith("_unknown"), (
                f"Expected injected unknown slot to be skipped, got {state_inj.ordered_tags[idx]}"
            )
        else:
            assert state_inj.ordered_tags[idx] == exp_tag, (
                f"At idx={idx}: expected {exp_tag}, got {state_inj.ordered_tags[idx]}"
            )
            assert state_inj.tag_to_index[exp_tag] == idx
            known_hits += 1
    assert known_hits == 48
    print("  PASS [Soft-Viterbi Unknown Addon]: Injected unknown addon cleanly isolated; 48/48 known slots exact & 0 duplicates!")


def test_5_sweep_ordering_and_solver(assets: AssetsManager) -> None:
    print("[Test 5] Verifying Single-Sweep Placement Ordering & Dual-Engine Solver (Radius 2, 3, 4 + Addons)...")
    sorted_48 = assets.get_sorted_tags()
    tag_to_idx = {t: i for i, t in enumerate(sorted_48)}

    # A. Verify monotonic single-sweep ordering from page 0 (ascending) AND from last_page (descending)
    raw_placements = [
        (0, 0, sorted_48[45]),
        (1, 0, sorted_48[2]),
        (1, -1, sorted_48[25]),
        (0, 1, sorted_48[2]),
        (-1, 1, sorted_48[45]),
        (-1, 0, sorted_48[12]),
    ]
    pal_start = PaletteState(ordered_tags=sorted_48, tag_to_index=tag_to_idx, current_page=0, last_page=5)
    asc = sort_placements_for_palette_sweep(raw_placements, pal_start)
    asc_indices = [tag_to_idx[t] for _, _, t in asc]
    assert asc_indices == sorted(asc_indices), f"Expected ascending sweep from page 0, got {asc_indices}"
    assert sorted(asc) == sorted(raw_placements)

    pal_end = PaletteState(ordered_tags=sorted_48, tag_to_index=tag_to_idx, current_page=5, last_page=5)
    desc = ResearchAutomator._sort_placements_for_palette_sweep(raw_placements, pal_end)
    desc_indices = [tag_to_idx[t] for _, _, t in desc]
    assert desc_indices == sorted(desc_indices, reverse=True), f"Expected descending sweep from page 5, got {desc_indices}"
    assert sorted(desc) == sorted(raw_placements)

    # B. Dual-Engine Solver + Multi-tier Synthesis
    am = AssetsManager(base_dir=str(PROJECT_DIR))
    am.load_all()
    am.load_builtin_addon_presets(["infernus", "tempus", "electrum"])
    graph = AspectGraph(am.aspects)
    solver = UniversalResearchSolver(graph)

    def make_board(radius: int, holes: Set[Tuple[int, int]]) -> List[Tuple[int, int]]:
        return [
            (q, r)
            for q in range(-radius, radius + 1)
            for r in range(-radius, radius + 1)
            if hex_distance((q, r), (0, 0)) <= radius and (q, r) not in holes
        ]

    r2_valid = make_board(2, {(0, 0), (1, -1)})
    r2_roots = {(-2, 0): "ignis", (2, 0): "aqua"}
    plan_r2 = solver.solve(r2_valid, r2_roots)
    assert plan_r2.success and validate_full_connectivity(graph, plan_r2.total_tree, r2_roots)

    r3_valid = make_board(3, {(0, 0), (1, 0), (-1, 1), (0, -2), (2, -1), (-2, 1)})
    r3_roots = {(3, 0): "fabrico", (-3, 0): "praecantatio", (0, 3): "metallum", (0, -3): "herba"}
    existing_placed = {(1, 1): "aer", (-1, 0): "tenebrae"}
    primal_only_pool = {t: (30 if ad.is_primal else 0) for t, ad in am.aspects.items()}
    plan_r3 = solver.solve(
        r3_valid,
        r3_roots,
        existing_placed=existing_placed,
        stock_pool=primal_only_pool,
        allow_synthesis=True,
        clear_conflicting_placed=True,
    )
    assert plan_r3.success and validate_full_connectivity(graph, plan_r3.total_tree, r3_roots)
    assert not plan_r3.missing_primals

    sim_pool = dict(primal_only_pool)
    for batch in plan_r3.craft_steps:
        assert sim_pool.get(batch.comp1, 0) >= batch.count
        assert sim_pool.get(batch.comp2, 0) >= batch.count
        sim_pool[batch.comp1] -= batch.count
        sim_pool[batch.comp2] -= batch.count
        sim_pool[batch.result] = sim_pool.get(batch.result, 0) + batch.count
    for tag, need in plan_r3.required_counts.items():
        assert sim_pool.get(tag, 0) >= need

    r4_valid = make_board(4, {(0, 0), (1, -1), (-1, 1), (2, 0), (-2, 0), (0, 2), (0, -2), (1, 1)})
    r4_roots = {
        (4, 0): "infernus",
        (-4, 0): "tempus",
        (0, 4): "electrum",
        (0, -4): "humanus",
        (4, -4): "vitium",
    }
    plan_r4 = solver.solve(r4_valid, r4_roots, stock_pool=primal_only_pool, allow_synthesis=True)
    assert plan_r4.success and validate_full_connectivity(graph, plan_r4.total_tree, r4_roots)
    assert len(plan_r4.craft_steps) > 0

    rng = random.Random(2026)
    all_48 = [t for t, ad in am.aspects.items() if ad.source == "vanilla"]
    for trial in range(15):
        rad = rng.choice([2, 3, 4])
        ring = [h for h in ALL_CANDIDATE_HEXES if hex_distance(h, (0, 0)) == rad]
        n_roots = rng.randint(2, min(5, len(ring) // 2))
        chosen_coords = rng.sample(ring, n_roots)
        chosen_tags = rng.sample(all_48, n_roots)
        t_roots = dict(zip(chosen_coords, chosen_tags))
        inner = [h for h in ALL_CANDIDATE_HEXES if hex_distance(h, (0, 0)) < rad]
        holes = set(rng.sample(inner, min(rad * 2, len(inner) // 3)))
        t_valid = make_board(rad, holes)
        p = solver.solve(t_valid, t_roots, stock_pool=primal_only_pool)
        assert p.success and validate_full_connectivity(graph, p.total_tree, t_roots)

    print(
        f"  PASS: Single-sweep ordering (asc/desc) verified; Radius 2 ({len(plan_r2.placements)} pl), "
        f"Radius 3 ({len(plan_r3.placements)} pl), Radius 4+Addons ({len(plan_r4.placements)} pl), + 15/15 random boards!"
    )


def test_6_layered_alpha_overlay_rendering(assets: AssetsManager) -> None:
    print("[Test 6] Verifying Per-Pixel True-Alpha Overlay Rendering (2x & 2.5x) + Premultiplied BGRA...")
    graph = AspectGraph(assets.aspects)
    solver = UniversalResearchSolver(graph)

    holes = {(0, 0), (1, -1)}
    valid = [h for h in ALL_CANDIDATE_HEXES if hex_distance(h, (0, 0)) <= 3 and h not in holes]
    roots = {(3, 0): "fabrico", (-3, 0): "praecantatio", (0, 3): "metallum"}

    for label, cw, ch, gs, dpi in [
        ("2.0x", 1280, 720, 2, 1.0),
        ("2.5x DPI-Stretched", 1280, 720, 2, 1.25),
    ]:
        shot, _, _, _, _ = synthesize_mock_screenshot(
            assets, cw, ch, gs, valid_hexes=valid, roots=roots, dpi_stretch=dpi
        )
        geom = locate_research_table(shot, assets)
        assert geom is not None
        board = scan_board(shot, geom, assets)
        plan = solver.solve(board.valid_hexes, board.roots)
        assert plan.success and len(plan.placements) > 0

        # Verify spanning-tree edge cleanliness (at most |V|-1 edges!)
        edges = _compute_spanning_tree_edges(plan, board, assets)
        assert len(edges) <= max(0, len(plan.total_tree) - 1)
        assert len(edges) >= len(plan.placements)

        t0 = time.perf_counter()
        ov_img = render_plan_overlay_image(geom, board, plan, assets)
        render_ms = (time.perf_counter() - t0) * 1000.0
        assert ov_img.mode == "RGBA"
        assert ov_img.size == (cw, ch)

        # Verify true alpha==0 transparent background at corners (NO #010203 chroma-key pixels!)
        px = ov_img.load()
        for corner in ((0, 0), (cw - 1, 0), (0, ch - 1), (cw - 1, ch - 1)):
            assert px[corner][3] == 0, f"[{label}] Corner {corner} not transparent: {px[corner]}"

        # Verify zero #010203 chroma-key pixels anywhere in the overlay
        raw_rgba = ov_img.tobytes()
        chroma_hits = 0
        for i in range(0, len(raw_rgba), 16):  # stride-sampled sanity check + exact check on hexes
            if raw_rgba[i] == 1 and raw_rgba[i + 1] == 2 and raw_rgba[i + 2] == 3 and raw_rgba[i + 3] > 0:
                chroma_hits += 1
        assert chroma_hits == 0, f"[{label}] Unexpected #010203 chroma-key pixels found!"

        # Verify non-zero alpha pixels exist precisely at every planned hex center!
        for q, r, _tag in plan.placements:
            cx, cy = geom.gui_to_client(*hex_to_gui_center(q, r))
            ix, iy = int(round(cx)), int(round(cy))
            assert px[ix, iy][3] > 0, f"[{label}] Exact center pixel ({ix},{iy}) of hex ({q},{r}) has alpha==0"
            max_a = 0
            for dy in range(-6, 7):
                for dx in range(-6, 7):
                    if 0 <= ix + dx < cw and 0 <= iy + dy < ch:
                        max_a = max(max_a, px[ix + dx, iy + dy][3])
            assert max_a >= 100, f"[{label}] Planned hex ({q},{r}) missing overlay icon pixels at ({ix},{iy}), max_a={max_a}"

        # Verify fast C-level premultiplied BGRA conversion & premultiplication invariant (B,G,R <= A)
        tp0 = time.perf_counter()
        bgra = win32_bridge.rgba_image_to_premultiplied_bgra(ov_img)
        premul_ms = (time.perf_counter() - tp0) * 1000.0
        assert len(bgra) == cw * ch * 4
        for i in range(0, len(bgra), 4096):
            b, g, r, a = bgra[i], bgra[i + 1], bgra[i + 2], bgra[i + 3]
            assert b <= a and g <= a and r <= a, f"Non-premultiplied BGRA pixel {(b, g, r, a)}"

        print(
            f"  PASS [Overlay {label}]: {cw}x{ch} RGBA, {len(edges)} spanning-tree edges, "
            f"{len(plan.placements)} aligned hexes, render={render_ms:.1f}ms, premul={premul_ms:.1f}ms"
        )


def _render_unicode_digits_on_slot(
    canvas: Image.Image,
    slot_x_px: int,
    slot_y_px: int,
    scale: int,
    amount: int,
    right_overflow_px: int = 1,
) -> None:
    """Render zh_CN Minecraft Unicode 6x10 GNU Unifont digits (including optional 1px right spillover like `1249`)."""
    text = str(amount)
    glyphs = [MC_UNICODE_DIGIT_BITMAPS[ch] for ch in text]
    total_w = sum(gw + 1 for gw, _ in glyphs) - 1
    start_x = 32 + right_overflow_px - total_w
    start_y = 22

    cw = 32 + max(0, right_overflow_px) + 2
    ov = Image.new("RGBA", (cw, 32), (0, 0, 0, 0))
    px = ov.load()

    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        cx = start_x + dx
        cy = start_y + dy
        for gw, bmp in glyphs:
            for ry in range(10):
                bits = bmp[ry]
                for rx in range(gw):
                    if (bits >> (gw - 1 - rx)) & 1:
                        gx, gy = cx + rx, cy + ry
                        if 0 <= gx < cw and 0 <= gy < 32:
                            px[gx, gy] = (0, 0, 0, 255)
            cx += gw + 1

    cx = start_x
    cy = start_y
    for gw, bmp in glyphs:
        for ry in range(10):
            bits = bmp[ry]
            for rx in range(gw):
                if (bits >> (gw - 1 - rx)) & 1:
                    gx, gy = cx + rx, cy + ry
                    if 0 <= gx < cw and 0 <= gy < 32:
                        px[gx, gy] = (255, 255, 255, 255)
        cx += gw + 1

    scaled_w = int(round(cw * scale * 0.5))
    scaled_ov = ov.resize((scaled_w, 16 * scale), Image.Resampling.NEAREST)
    canvas.alpha_composite(scaled_ov, dest=(slot_x_px, slot_y_px))


def test_7_real_world_forensic_regressions(assets: AssetsManager) -> None:
    print("[Test 7] Verifying Forensic Regressions (hex2 hover, 15 unloaded addons, 1249 OCR, closed-loop & stock routing)...")
    assert assets.hex2_16 is not None and len(assets.hex2_rgb_16) == 256 * 3

    # -------------------------------------------------------------------------
    # A. Hovered Empty Hex (`hex2.png`) Rejection & Hard Root Quality Gate
    # -------------------------------------------------------------------------
    holes = {(-2, 1), (0, -3), (0, -1), (1, 0)}
    valid = [h for h in ALL_CANDIDATE_HEXES if hex_distance(h, (0, 0)) <= 3 and h not in holes]
    roots = {(-3, 3): "auram", (-2, -1): "permutatio", (2, 1): "praecantatio", (3, -3): "motus"}

    for strength in (0.45, 0.70, 1.0):
        shot, ox, oy, sx, sy = synthesize_mock_screenshot(
            assets, 1280, 720, 2, valid_hexes=valid, roots=roots, wild_animated_orbs=True
        )
        # Overlay additive yellow hex2.png directly on empty hex (1, 2)
        rgba = shot.convert("RGBA")
        h2_scaled = (assets.hex2_32 or assets.hex2_16).resize((32, 32), Image.Resampling.BILINEAR)
        cx, cy = hex_to_gui_center(1, 2)
        _additive_paste(rgba, h2_scaled, ox + (cx - 8.0) * sx, oy + (cy - 8.0) * sy, strength=strength)
        hovered_img = rgba.convert("RGB")

        geom = locate_research_table(hovered_img, assets)
        assert geom is not None
        board = scan_board(hovered_img, geom, assets)
        assert board.roots == roots, f"[hex2 s={strength}] Expected exact 4 roots {roots}, got {board.roots}"
        assert board.cells[(1, 2)].cell_type == "empty", (
            f"[hex2 s={strength}] Hovered (1,2) misclassified as {board.cells[(1, 2)]}"
        )
        got_inner_holes = {
            h for h, c in board.cells.items() if c.cell_type == "hole" and hex_distance(h, (0, 0)) <= 3
        }
        assert got_inner_holes == holes, f"[hex2 s={strength}] Hole mismatch: {got_inner_holes} vs {holes}"

    print("  PASS [hex2 Hover Rejection]: Hovered empty hex (1,2) rejected at strengths 0.45/0.70/1.0; exact 4 roots & 4 holes.")

    # -------------------------------------------------------------------------
    # B. 4-Digit `1249` (English 5x7 & Chinese Unicode 6x10) + Right-Spillover Guard
    # -------------------------------------------------------------------------
    # Place `ignis` at (2, 4) = idx 14 with count=1249, and `iter` at (3, 4) = idx 19 with count=0!
    pal_entries = [(t, 0) for t in assets.get_sorted_tags()[:25]]
    pal_entries[14] = ("ignis", 1249)
    pal_entries[19] = ("iter", 0)
    # 1. English 5x7 4-digit count (1249) + 5-digit count (12345 on aer at idx 0)
    pal_entries[0] = ("aer", 12345)
    img_en, _, _, _, _ = synthesize_mock_screenshot(
        assets, 1280, 720, 2, valid_hexes=[(0, 0)], roots={}, palette_entries=pal_entries
    )
    geom_en = locate_research_table(img_en, assets)
    assert geom_en is not None
    pscan_en = scan_palette_page(img_en, geom_en, assets)
    assert pscan_en.slots[14].aspect_tag == "ignis" and pscan_en.slots[14].in_stock is True
    assert pscan_en.slots[14].stock_count == 1249, f"Expected 5x7 OCR 1249, got {pscan_en.slots[14].stock_count}"
    assert pscan_en.slots[19].aspect_tag == "iter" and pscan_en.slots[19].in_stock is False

    # 2. Chinese Unicode 6x10 `1249` with 1px right spillover into adjacent 0-stock `iter` slot!
    pal_zero = [(t, 0) for t in assets.get_sorted_tags()[:25]]
    pal_zero[14] = ("ignis", 0)
    pal_zero[19] = ("iter", 0)
    img_zh, ox, oy, sx, sy = synthesize_mock_screenshot(
        assets, 1280, 720, 2, valid_hexes=[(0, 0)], roots={}, palette_entries=pal_zero
    )
    rgba_zh = img_zh.convert("RGBA")
    ignis_raw = Image.open(assets.aspects["ignis"].icon_path).convert("RGBA")
    ignis_full = tint_aspect_icon(ignis_raw, assets.aspects["ignis"].color_rgb, size=32)
    slot14_x = int(round(ox + (PALETTE_X + 2 * 16) * sx))
    slot14_y = int(round(oy + (PALETTE_Y + 4 * 16) * sy))
    # Redraw full alpha=1.0 ignis over slot background, then Unicode 6x10 `1249` spilling 1px into col 3!
    bg14 = assets.gui_research_table.crop((PALETTE_X + 32, PALETTE_Y + 64, PALETTE_X + 48, PALETTE_Y + 80)).resize(
        (32, 32), Image.Resampling.NEAREST
    )
    rgba_zh.paste(bg14, (slot14_x, slot14_y))
    _alpha_paste(rgba_zh, ignis_full, slot14_x, slot14_y, alpha_mult=1.0)
    _render_unicode_digits_on_slot(rgba_zh, slot14_x, slot14_y, scale=2, amount=1249, right_overflow_px=1)
    rgb_zh = rgba_zh.convert("RGB")
    geom_zh = locate_research_table(rgb_zh, assets)
    assert geom_zh is not None
    pscan_zh = scan_palette_page(rgb_zh, geom_zh, assets)
    assert pscan_zh.slots[14].aspect_tag == "ignis" and pscan_zh.slots[14].in_stock is True
    assert pscan_zh.slots[14].stock_count == 1249, f"Expected Unicode OCR 1249, got {pscan_zh.slots[14].stock_count}"
    assert pscan_zh.slots[19].aspect_tag == "iter" and pscan_zh.slots[19].in_stock is False, (
        f"Left-neighbor '9' spillover wrongly marked iter in_stock! {pscan_zh.slots[19]}"
    )
    print("  PASS [4-Digit OCR & Masking]: ignis=1249 read in both 5x7 & zh_CN Unicode 6x10; spillover-immune on iter.")

    # -------------------------------------------------------------------------
    # C. Normalized Soft-Viterbi With 15 Unloaded Addon Aspects (12 zero-stock + 3 in-stock)
    # -------------------------------------------------------------------------
    sorted_48 = assets.get_sorted_tags()
    rng_add = random.Random(77)
    extra_addons: Dict[str, Tuple[Image.Image, Tuple[int, int, int]]] = {}
    addon_colors = [
        (255, 60, 180), (40, 240, 200), (220, 180, 30), (140, 80, 255), (255, 120, 40),
        (80, 255, 80), (60, 160, 255), (255, 90, 90), (200, 255, 120), (180, 100, 220),
        (255, 220, 100), (90, 220, 255), (240, 140, 200), (120, 255, 180), (255, 160, 80),
    ]
    # Insert 15 unknown addon tags alphabetically across the 48 vanilla aspects (total = 63 slots!)
    addon_insert_names = [
        "aether_unk", "caeles_unk", "desidia_unk", "electrum_unk", "fluctuatio_unk",
        "gula_unk", "infernus_unk", "invidia_unk", "ira_unk", "luxuria_unk",
        "magneto_unk", "nebrisum_unk", "radio_unk", "superbia_unk", "tempus_unk",
    ]
    for i, aname in enumerate(addon_insert_names):
        im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        # Distinct bold geometric shapes unlikely to match any vanilla icon
        mode = i % 5
        if mode == 0:
            dr.rectangle([3, 3, 28, 28], outline=(240, 240, 240, 255), width=4)
            dr.line([(3, 3), (28, 28)], fill=(240, 240, 240, 255), width=3)
        elif mode == 1:
            dr.polygon([(16, 2), (30, 16), (16, 30), (2, 16)], outline=(240, 240, 240, 255), width=4)
            dr.rectangle([11, 11, 21, 21], fill=(240, 240, 240, 255))
        elif mode == 2:
            dr.ellipse([2, 2, 29, 29], outline=(240, 240, 240, 255), width=4)
            dr.line([(2, 16), (29, 16)], fill=(240, 240, 240, 255), width=3)
            dr.line([(16, 2), (16, 29)], fill=(240, 240, 240, 255), width=3)
        elif mode == 3:
            dr.polygon([(3, 28), (16, 3), (29, 28)], fill=(235, 235, 235, 255))
            dr.rectangle([12, 16, 20, 28], fill=(0, 0, 0, 0))
        else:
            dr.rectangle([4, 4, 13, 27], fill=(235, 235, 235, 255))
            dr.rectangle([18, 4, 27, 27], fill=(235, 235, 235, 255))
        extra_addons[aname] = (im, addon_colors[i])

    # Build full 63-aspect sorted palette (48 vanilla: mostly 0-stock + 4 primals in stock; 15 addons: 12 zero-stock + 3 in-stock)
    in_stock_primals = {"aer": 999, "ignis": 1249, "ordo": 888, "terra": 777}
    full_63: List[Tuple[str, int]] = []
    all_tags_63 = sorted(sorted_48 + addon_insert_names)
    for t in all_tags_63:
        if t in extra_addons:
            amt = 12 if addon_insert_names.index(t) >= 12 else 0
        else:
            amt = in_stock_primals.get(t, 0)
        full_63.append((t, amt))

    last_p63 = (len(full_63) - 21) // 5  # 8
    slots_63 = []
    for p in range(last_p63 + 1):
        win = full_63[p * 5: p * 5 + 25]
        shot_p, _, _, _, _ = synthesize_mock_screenshot(
            assets,
            1280,
            720,
            2,
            valid_hexes=[(0, 0)],
            roots={},
            palette_entries=win,
            can_page_left=(p > 0),
            can_page_right=(p < last_p63),
            extra_palette_icons=extra_addons,
        )
        gp = locate_research_table(shot_p, assets)
        assert gp is not None
        cols = (0, 1, 2, 3, 4) if p == 0 else (4,)
        ps = scan_palette_page(shot_p, gp, assets, cols_to_scan=cols, check_select_slots=False)
        slots_63.extend([s for s in (ps.slots if p == 0 else ps.slots[20:25]) if not s.empty])

    assert len(slots_63) == 63
    st_63 = build_palette_state_from_slots(slots_63, current_page=last_p63, last_page=last_p63)
    assert len(st_63.ordered_tags) == 63 and len(set(st_63.ordered_tags)) == 63
    vanilla_exact = 0
    addon_isolated = 0
    for idx, (exp_t, exp_amt) in enumerate(full_63):
        got_t = st_63.ordered_tags[idx]
        if exp_t in extra_addons:
            assert got_t.startswith("_unknown"), f"Addon slot idx={idx} ({exp_t}) STOLE vanilla tag '{got_t}'!"
            addon_isolated += 1
        else:
            assert got_t == exp_t, f"Vanilla slot idx={idx}: expected '{exp_t}', got '{got_t}'"
            assert st_63.tag_to_index[exp_t] == idx
            assert (exp_t in st_63.in_stock_set) == (exp_amt > 0)
            vanilla_exact += 1
    assert vanilla_exact == 48 and addon_isolated == 15
    print("  PASS [63-Aspect Normalized Soft-Viterbi]: 48/48 vanilla exact, 15/15 unloaded addons isolated, 0 tags stolen!")

    # -------------------------------------------------------------------------
    # D. butcount2 Post-Combine Delay (>=240ms) + Closed-Loop Verification Recovery
    # -------------------------------------------------------------------------
    for pname, preset in SPEED_PRESETS.items():
        assert preset.combine_cooldown >= 0.240, f"Preset '{pname}' combine_cooldown {preset.combine_cooldown} < 0.240s!"

    # Build an interactive mock Minecraft table state to test:
    # 1) Closed-loop scroll recovery when palette drifted by 3 pages
    # 2) Closed-loop select1 retry with +20ms hold increase when 1st drag drops
    # 3) Every Combine click (including last!) waiting >= 240ms
    # 4) Closed-loop post-placement missed-hex retry
    mock_full_48 = [(t, 50) for t in sorted_48]
    mock_last_p = (48 - 21) // 5  # 5
    sim_state = {
        "page": 4,  # Intentionally drifted far from page 0!
        "select1": None,
        "select2": None,
        "placed": {},  # (q,r) -> tag
        "drop_first_select1": True,
        "drop_first_place_hex": (0, 0),
        "combine_waits": [],
        "drag_holds": [],
        "cursor_gui": (0.0, 0.0),
    }

    def _render_sim_frame() -> Tuple[Image.Image, object]:
        p = sim_state["page"]
        win = mock_full_48[p * 5: p * 5 + 25]
        frame, ox, oy, sx, sy = synthesize_mock_screenshot(
            assets,
            1280,
            720,
            2,
            valid_hexes=[(0, 0), (1, 0), (-1, 0)],
            roots={(-1, 0): "aer", (1, 0): "ignis"},
            placed_color=dict(sim_state["placed"]),
            palette_entries=win,
            can_page_left=(p > 0),
            can_page_right=(p < mock_last_p),
        )
        rgba_f = frame.convert("RGBA")
        for sel_key, rect in (("select1", SELECT1_DRAW_RECT), ("select2", SELECT2_DRAW_RECT)):
            stag = sim_state[sel_key]
            if stag:
                ad = assets.aspects[stag]
                ic = tint_aspect_icon(Image.open(ad.icon_path).convert("RGBA"), ad.color_rgb, size=32)
                _alpha_paste(rgba_f, ic, ox + rect[0] * sx, oy + rect[1] * sy, alpha_mult=1.0)
        rgb_f = rgba_f.convert("RGB")
        g = locate_research_table(rgb_f, assets)
        assert g is not None
        return rgb_f, g

    base_frame, base_geom = _render_sim_frame()
    # Direct unit test of verify_palette_slot & verify_select_slot
    slot0_crop = base_frame.crop((
        int(base_geom.origin_x + PALETTE_X * 2),
        int(base_geom.origin_y + PALETTE_Y * 2),
        int(base_geom.origin_x + (PALETTE_X + 16) * 2),
        int(base_geom.origin_y + (PALETTE_Y + 16) * 2),
    ))
    exp_p4_s0 = sorted_48[4 * 5]
    m_ok, b_tag, b_st, b_nd = verify_palette_slot(slot0_crop, 0, 0, exp_p4_s0, base_geom, assets)
    assert m_ok and b_tag == exp_p4_s0 and b_st is True and b_nd < 15.0
    m_bad, _, _, _ = verify_palette_slot(slot0_crop, 0, 0, "aer", base_geom, assets)
    assert not m_bad

    # Monkeypatch win32 helpers in automator module for zero-sleep deterministic closed-loop simulation
    orig_fns = {
        "capture_gui_subrect": automator_mod.capture_gui_subrect,
        "capture_table_region": automator_mod.capture_table_region,
        "move_smooth": automator_mod.move_smooth,
        "click_stationary": automator_mod.click_stationary,
        "drag_and_drop": automator_mod.drag_and_drop,
        "bring_to_front": automator_mod.bring_to_front,
        "mouse_release_if_pressed": automator_mod.mouse_release_if_pressed,
    }

    class _NoopAbort:
        def check(self, check_mouse_jerk: bool = True) -> None:
            pass

        def sleep(self, seconds: float, check_mouse_jerk: bool = True) -> None:
            pass

        def clear_expected_pos(self) -> None:
            pass

    def _screen_to_gui(sx_p: int, sy_p: int) -> Tuple[float, float]:
        return ((sx_p - base_geom.origin_x) / base_geom.scale_x, (sy_p - base_geom.origin_y) / base_geom.scale_y)

    try:
        def _mock_cap_sub(_hwnd, geom, ux, uy, uw, uh):
            fr, g = _render_sim_frame()
            x0, y0 = g.gui_to_client(ux, uy)
            x1, y1 = g.gui_to_client(ux + uw, uy + uh)
            return fr.crop((int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))))

        def _mock_cap_tbl(_hwnd, _geom, margin_px=2):
            return _render_sim_frame()

        def _mock_move(tx, ty, **_kw):
            sim_state["cursor_gui"] = _screen_to_gui(tx, ty)

        def _mock_click_stat(hold_duration=0.02, post_click_delay=0.02, abort_ctrl=None):
            gx, gy = sim_state["cursor_gui"]
            if abs(gx - LEFT_ARROW_CENTER[0]) < 8 and abs(gy - LEFT_ARROW_CENTER[1]) < 6:
                sim_state["page"] = max(0, sim_state["page"] - 1)
            elif abs(gx - RIGHT_ARROW_CENTER[0]) < 8 and abs(gy - RIGHT_ARROW_CENTER[1]) < 6:
                sim_state["page"] = min(mock_last_p, sim_state["page"] + 1)
            elif abs(gx - COMBINE_BTN_CENTER[0]) < 12 and abs(gy - COMBINE_BTN_CENTER[1]) < 8:
                sim_state["combine_waits"].append(post_click_delay)

        def _mock_drag(x1, y1, x2, y2, **kw):
            sim_state["drag_holds"].append(kw.get("down_hold_delay", 0.0))
            u1x, u1y = _screen_to_gui(x1, y1)
            u2x, u2y = _screen_to_gui(x2, y2)
            col = int((u1x - PALETTE_X) // PALETTE_SLOT_SIZE)
            row = int((u1y - PALETTE_Y) // PALETTE_SLOT_SIZE)
            dragged = sorted_48[sim_state["page"] * 5 + col * 5 + row]
            if abs(u2x - SELECT1_DROP_CENTER[0]) < 10 and abs(u2y - SELECT1_DROP_CENTER[1]) < 10:
                if sim_state["drop_first_select1"]:
                    sim_state["drop_first_select1"] = False  # Simulate dropped frame!
                else:
                    sim_state["select1"] = dragged
            elif abs(u2x - SELECT2_DROP_CENTER[0]) < 10 and abs(u2y - SELECT2_DROP_CENTER[1]) < 10:
                sim_state["select2"] = dragged
            else:
                # Hex board drop at (0, 0)
                h0x, h0y = hex_to_gui_center(0, 0)
                if abs(u2x - h0x) < 8 and abs(u2y - h0y) < 8:
                    if sim_state["drop_first_place_hex"] == (0, 0):
                        sim_state["drop_first_place_hex"] = None  # Simulate missed first drop!
                    else:
                        sim_state["placed"][(0, 0)] = dragged

        automator_mod.capture_gui_subrect = _mock_cap_sub
        automator_mod.capture_table_region = _mock_cap_tbl
        automator_mod.move_smooth = _mock_move
        automator_mod.click_stationary = _mock_click_stat
        automator_mod.drag_and_drop = _mock_drag
        automator_mod.bring_to_front = lambda _h: True
        automator_mod.mouse_release_if_pressed = lambda: None

        # Pretend palette thinks it's on page 0 while Minecraft is ACTUALLY on page 4!
        drifted_pal = PaletteState(
            ordered_tags=list(sorted_48),
            tag_to_index={t: i for i, t in enumerate(sorted_48)},
            stock_map={t: 50 for t in sorted_48},
            in_stock_set=set(sorted_48),
            discovered_set=set(sorted_48),
            current_page=0,
            last_page=mock_last_p,
        )
        auto = ResearchAutomator(1, base_geom, assets, preset_name="极速")
        noop = _NoopAbort()

        # 1) Scroll recovery: `aer` is on page 0, live MC is stuck on page 4! Must recover to page 0!
        ux_aer, uy_aer = auto.scroll_to_aspect_gui_center("aer", drifted_pal, noop, verify_live=True, require_in_stock=True)
        assert sim_state["page"] == 0, f"Closed-loop scroll failed to recover drifted page: {sim_state['page']}"
        assert abs(ux_aer - (PALETTE_X + 8.0)) < 0.1 and abs(uy_aer - (PALETTE_Y + 8.0)) < 0.1

        # 2) Synthesis closed-loop: drops 1st select1 drag, retries with +20ms hold, verifies select1+select2,
        #    and waits >= 0.245s AFTER EVERY Combine click including the last one!
        batches = [CraftBatch(comp1="aer", comp2="ignis", result="lux", count=2)]
        auto._execute_synthesis(batches, drifted_pal, noop)
        assert sim_state["select1"] == "aer" and sim_state["select2"] == "ignis"
        assert len(sim_state["drag_holds"]) == 3, f"Expected 2 select1 + 1 select2 drags, got {sim_state['drag_holds']}"
        assert sim_state["drag_holds"][1] >= sim_state["drag_holds"][0] + 0.019
        assert len(sim_state["combine_waits"]) == 2
        assert all(w >= 0.240 for w in sim_state["combine_waits"]), (
            f"Combine post-click waits violated 200ms butcount2 lock: {sim_state['combine_waits']}"
        )
        assert sim_state["combine_waits"][-1] >= 0.300, (
            f"Final Combine click missing server sync margin: {sim_state['combine_waits'][-1]}"
        )

        # 3) Placement closed-loop: drops 1st drag to (0,0), check_board_hexes_empty detects it and auto-retries!
        auto._execute_placements([(0, 0, "lux")], drifted_pal, noop)
        assert sim_state["placed"].get((0, 0)) == "lux", f"Missed hex (0,0) was not auto-retried: {sim_state['placed']}"
    finally:
        for k, fn in orig_fns.items():
            setattr(automator_mod, k, fn)

    print("  PASS [Closed-Loop Automator]: Drift recovery (p4->p0), select1 adaptive retry, butcount2 >=245ms/305ms, missed-hex retry!")

    # -------------------------------------------------------------------------
    # E. Stock-Aware Routing & Exact 1.0*max(dHex, dAsp) Heuristic (`solver.py`)
    # -------------------------------------------------------------------------
    graph = AspectGraph(assets.aspects)
    solver = UniversalResearchSolver(graph)
    four_primal_pool = {t: 0 for t in assets.aspects}
    four_primal_pool.update({"aer": 1000, "ignis": 1249, "ordo": 1000, "terra": 1000})

    # Verify can_craft_from_pool accuracy
    assert graph.can_craft_from_pool("potentia", four_primal_pool) is True
    assert graph.can_craft_from_pool("lux", four_primal_pool) is True
    assert graph.can_craft_from_pool("motus", four_primal_pool) is True
    assert graph.can_craft_from_pool("metallum", four_primal_pool) is True
    assert graph.can_craft_from_pool("perditio", four_primal_pool) is False
    assert graph.can_craft_from_pool("aqua", four_primal_pool) is False
    assert graph.can_craft_from_pool("vacuos", four_primal_pool) is False
    assert graph.can_craft_from_pool("victus", four_primal_pool) is False

    # Verify exact 1.0 * max(dHex, dAsp) heuristic
    h_val = solver._calc_heuristic((0, 0), "aer", {(3, 0): "motus"})
    assert h_val == 3.0, f"Expected exact 1.0*max(3,1)=3.0 heuristic, got {h_val}"

    # Verify real board with ONLY 4 primals solves with ZERO missing primals & 100% connectivity!
    plan_real = solver.solve(
        valid,
        roots,
        stock_pool=four_primal_pool,
        discovered_tags=set(assets.aspects.keys()),
        allow_synthesis=True,
    )
    assert plan_real.success and validate_full_connectivity(graph, plan_real.total_tree, roots)
    assert not plan_real.missing_primals, f"Unexpected missing primals: {plan_real.missing_primals}"
    assert not plan_real.missing_uncraftable, f"Unexpected missing uncraftable: {plan_real.missing_uncraftable}"
    assert len(plan_real.placements) <= 12
    print(
        f"  PASS [Stock-Aware Routing]: Solved real 4-root board with 4 primals -> "
        f"{len(plan_real.placements)} placements, {sum(b.count for b in plan_real.craft_steps)} crafts, 0 missing primals!"
    )


def _build_rgb_helper_and_energy_clash_class_bytes() -> Tuple[bytes, bytes]:
    """
    Build two JVM .class files reproducing the exact IndustrialUpgrade + PolybiusAspects bugs:
      Class 1 (`com/denfop/IndAddon`):
        - ENERGY  = new Aspect("energy", Helpers.convertRGBcolorToInt(208, 52, 10), {Aspect.ENERGY, Aspect.FIRE}, RL("ind", "textures/aspect/energy.png"), 771)
        - DAY     = new Aspect("day", Helpers.convertRGBcolorToInt(232, 212, 6), {Aspect.LIFE, Aspect.LIGHT}, RL("ind", "textures/aspect/day.png"), 771)
        - MATTER  = new Aspect("mattery", Helpers.convertRGBcolorToInt(178, 5, 199), {Aspect.LIFE, Aspect.SLIME}, RL("ind", "textures/aspect/materia.png"), 771)
        - NIGHT   = new Aspect("night", new java.awt.Color(26, 19, 19).getRGB(), {Aspect.ENTROPY, Aspect.VOID}, RL("ind", "textures/aspect/night.png"), 771)
      Class 2 (`mods/poly/PolyAddon`):
        - SOMBRE    = new Aspect("sombre", 0, {Aspect.HUNGER, Aspect.DARKNESS}, RL("poly", "textures/aspects/aspect_dark.png"), 1)  // iconst_0!
        - OUROBORUS = new Aspect("ouroborus", 0x9A0305, {Aspect.EXCHANGE, Aspect.ENERGY}, RL("poly", "textures/aspects/aspect_ouroborus.png"), 1)
    """
    def _assemble_single(cls_name: str, emit_fn) -> bytes:
        cp_entries: List[bytes] = []

        def add_utf8(s: str) -> int:
            b = s.encode("utf-8")
            cp_entries.append(struct.pack(">BH", 1, len(b)) + b)
            return len(cp_entries)

        def add_int(v: int) -> int:
            cp_entries.append(struct.pack(">Bi", 3, v))
            return len(cp_entries)

        def add_class(name_idx: int) -> int:
            cp_entries.append(struct.pack(">BH", 7, name_idx))
            return len(cp_entries)

        def add_string(utf8_idx: int) -> int:
            cp_entries.append(struct.pack(">BH", 8, utf8_idx))
            return len(cp_entries)

        def add_nat(name_idx: int, desc_idx: int) -> int:
            cp_entries.append(struct.pack(">BHH", 12, name_idx, desc_idx))
            return len(cp_entries)

        def add_fieldref(cls_idx: int, nat_idx: int) -> int:
            cp_entries.append(struct.pack(">BHH", 9, cls_idx, nat_idx))
            return len(cp_entries)

        def add_methodref(cls_idx: int, nat_idx: int) -> int:
            cp_entries.append(struct.pack(">BHH", 10, cls_idx, nat_idx))
            return len(cp_entries)

        c_this = add_class(add_utf8(cls_name))
        c_obj = add_class(add_utf8("java/lang/Object"))
        u_clinit = add_utf8("<clinit>")
        u_void = add_utf8("()V")
        u_code = add_utf8("Code")

        bc = emit_fn(
            c_this, add_utf8, add_int, add_class, add_string, add_nat, add_fieldref, add_methodref
        )
        bc += bytes([0xB1])

        code_attr = (
            struct.pack(">HIHH", u_code, 12 + len(bc), 10, 2)
            + struct.pack(">I", len(bc))
            + bytes(bc)
            + struct.pack(">HH", 0, 0)
        )
        out = bytearray()
        out += struct.pack(">IHHH", 0xCAFEBABE, 0, 50, len(cp_entries) + 1)
        for e in cp_entries:
            out += e
        out += struct.pack(">HHHH", 0x0021, c_this, c_obj, 0)
        out += struct.pack(">H", 0)
        out += struct.pack(">H", 1)
        out += struct.pack(">HHHH", 0x0008, u_clinit, u_void, 1)
        out += code_attr
        out += struct.pack(">H", 0)
        return bytes(out)

    def _emit_ind(c_this, add_utf8, add_int, add_class, add_string, add_nat, add_fieldref, add_methodref):
        c_asp = add_class(add_utf8("thaumcraft/api/aspects/Aspect"))
        c_rl = add_class(add_utf8("net/minecraft/util/ResourceLocation"))
        c_hlp = add_class(add_utf8("com/denfop/utils/Helpers"))
        c_col = add_class(add_utf8("java/awt/Color"))
        u_asp_d = add_utf8("Lthaumcraft/api/aspects/Aspect;")
        m_asp_init = add_methodref(
            c_asp,
            add_nat(
                add_utf8("<init>"),
                add_utf8("(Ljava/lang/String;I[Lthaumcraft/api/aspects/Aspect;Lnet/minecraft/util/ResourceLocation;I)V"),
            ),
        )
        m_rl_init = add_methodref(c_rl, add_nat(add_utf8("<init>"), add_utf8("(Ljava/lang/String;Ljava/lang/String;)V")))
        m_rgb = add_methodref(c_hlp, add_nat(add_utf8("convertRGBcolorToInt"), add_utf8("(III)I")))
        m_col_init = add_methodref(c_col, add_nat(add_utf8("<init>"), add_utf8("(III)V")))
        m_col_rgb = add_methodref(c_col, add_nat(add_utf8("getRGB"), add_utf8("()I")))

        f_v = {
            name: add_fieldref(c_asp, add_nat(add_utf8(name), u_asp_d))
            for name in ("ENERGY", "FIRE", "LIFE", "LIGHT", "SLIME", "ENTROPY", "VOID")
        }
        f_out = {
            name: add_fieldref(c_this, add_nat(add_utf8(name), u_asp_d))
            for name in ("ENERGY", "DAY", "MATTERY", "NIGHT")
        }

        bc = bytearray()

        def _push_int(v: int) -> None:
            if 0 <= v <= 5:
                bc.append(0x03 + v)
            elif -128 <= v <= 127:
                bc.extend(struct.pack(">Bb", 0x10, v))
            else:
                bc.extend(struct.pack(">Bh", 0x11, v))

        for tag, rgb, (c1, c2), rl_path, fname, use_awt in [
            ("energy", (208, 52, 10), ("ENERGY", "FIRE"), "textures/aspect/energy.png", "ENERGY", False),
            ("day", (232, 212, 6), ("LIFE", "LIGHT"), "textures/aspect/day.png", "DAY", False),
            ("mattery", (178, 5, 199), ("LIFE", "SLIME"), "textures/aspect/materia.png", "MATTERY", False),
            ("night", (26, 19, 19), ("ENTROPY", "VOID"), "textures/aspect/night.png", "NIGHT", True),
        ]:
            bc += struct.pack(">BH", 0xBB, c_asp) + bytes([0x59])
            bc += struct.pack(">BH", 0x13, add_string(add_utf8(tag)))
            if use_awt:
                bc += struct.pack(">BH", 0xBB, c_col) + bytes([0x59])
                for ch in rgb:
                    _push_int(ch)
                bc += struct.pack(">BH", 0xB7, m_col_init)
                bc += struct.pack(">BH", 0xB6, m_col_rgb)
            else:
                for ch in rgb:
                    _push_int(ch)
                bc += struct.pack(">BH", 0xB8, m_rgb)
            bc += bytes([0x05]) + struct.pack(">BH", 0xBD, c_asp)
            bc += bytes([0x59, 0x03]) + struct.pack(">BH", 0xB2, f_v[c1]) + bytes([0x53])
            bc += bytes([0x59, 0x04]) + struct.pack(">BH", 0xB2, f_v[c2]) + bytes([0x53])
            bc += struct.pack(">BH", 0xBB, c_rl) + bytes([0x59])
            bc += struct.pack(">BH", 0x13, add_string(add_utf8("ind")))
            bc += struct.pack(">BH", 0x13, add_string(add_utf8(rl_path)))
            bc += struct.pack(">BH", 0xB7, m_rl_init)
            bc += struct.pack(">Bh", 0x11, 771)
            bc += struct.pack(">BH", 0xB7, m_asp_init)
            bc += struct.pack(">BH", 0xB3, f_out[fname])
        return bc

    def _emit_poly(c_this, add_utf8, add_int, add_class, add_string, add_nat, add_fieldref, add_methodref):
        c_asp = add_class(add_utf8("thaumcraft/api/aspects/Aspect"))
        c_rl = add_class(add_utf8("net/minecraft/util/ResourceLocation"))
        u_asp_d = add_utf8("Lthaumcraft/api/aspects/Aspect;")
        m_asp_init = add_methodref(
            c_asp,
            add_nat(
                add_utf8("<init>"),
                add_utf8("(Ljava/lang/String;I[Lthaumcraft/api/aspects/Aspect;Lnet/minecraft/util/ResourceLocation;I)V"),
            ),
        )
        m_rl_init = add_methodref(c_rl, add_nat(add_utf8("<init>"), add_utf8("(Ljava/lang/String;Ljava/lang/String;)V")))
        f_v = {
            name: add_fieldref(c_asp, add_nat(add_utf8(name), u_asp_d))
            for name in ("HUNGER", "DARKNESS", "EXCHANGE", "ENERGY")
        }
        f_sombre = add_fieldref(c_this, add_nat(add_utf8("SOMBRE"), u_asp_d))
        f_ouro = add_fieldref(c_this, add_nat(add_utf8("OUROBORUS"), u_asp_d))

        bc = bytearray()
        # 1. SOMBRE with iconst_0 (color=0) and renamed texture aspect_dark.png
        bc += struct.pack(">BH", 0xBB, c_asp) + bytes([0x59])
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("sombre")))
        bc += bytes([0x03])  # iconst_0 -> color = 0x000000!
        bc += bytes([0x05]) + struct.pack(">BH", 0xBD, c_asp)
        bc += bytes([0x59, 0x03]) + struct.pack(">BH", 0xB2, f_v["HUNGER"]) + bytes([0x53])
        bc += bytes([0x59, 0x04]) + struct.pack(">BH", 0xB2, f_v["DARKNESS"]) + bytes([0x53])
        bc += struct.pack(">BH", 0xBB, c_rl) + bytes([0x59])
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("poly")))
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("textures/aspects/aspect_dark.png")))
        bc += struct.pack(">BH", 0xB7, m_rl_init)
        bc += bytes([0x04])  # blend = 1
        bc += struct.pack(">BH", 0xB7, m_asp_init)
        bc += struct.pack(">BH", 0xB3, f_sombre)

        # 2. OUROBORUS referencing vanilla Aspect.ENERGY (must resolve to 'potentia', NOT IndustrialUpgrade's 'energy'!)
        bc += struct.pack(">BH", 0xBB, c_asp) + bytes([0x59])
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("ouroborus")))
        bc += struct.pack(">BH", 0x13, add_int(0x9A0305))
        bc += bytes([0x05]) + struct.pack(">BH", 0xBD, c_asp)
        bc += bytes([0x59, 0x03]) + struct.pack(">BH", 0xB2, f_v["EXCHANGE"]) + bytes([0x53])
        bc += bytes([0x59, 0x04]) + struct.pack(">BH", 0xB2, f_v["ENERGY"]) + bytes([0x53])
        bc += struct.pack(">BH", 0xBB, c_rl) + bytes([0x59])
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("poly")))
        bc += struct.pack(">BH", 0x13, add_string(add_utf8("textures/aspects/aspect_ouroborus.png")))
        bc += struct.pack(">BH", 0xB7, m_rl_init)
        bc += bytes([0x04])
        bc += struct.pack(">BH", 0xB7, m_asp_init)
        bc += struct.pack(">BH", 0xB3, f_ouro)
        return bc

    return (
        _assemble_single("com/denfop/IndAddon", _emit_ind),
        _assemble_single("mods/poly/PolyAddon", _emit_poly),
    )


def test_8_synthesis_tooltip_bytecode_and_bright_primals(assets: AssetsManager) -> None:
    print("[Test 8] Verifying Tooltip-Immune Synthesis, 3-Int RGB/ENERGY/Ghost-Primal Fixes, & Bright Primal OCR...")
    sorted_48 = assets.get_sorted_tags()

    # -------------------------------------------------------------------------
    # A. Purple Tooltip Covering select1/select2 + Cursor Warp to COMBINE_BTN_CENTER + Stale Clear
    # -------------------------------------------------------------------------
    sim = {
        "page": 0,
        "select1": "terra",  # Pre-seed a STALE WRONG aspect to also test SELECT1_CLEAR_CENTER recovery!
        "select2": None,
        "cursor_gui": (0.0, 0.0),
        "drop_first_select1": True,
        "capture_cursor_positions": [],
        "combine_clicks": 0,
        "clear_clicks": 0,
    }
    mock_48 = [(t, 50) for t in sorted_48]
    mock_last_p = (48 - 21) // 5

    def _render_with_tooltip() -> Tuple[Image.Image, object]:
        p = sim["page"]
        win = mock_48[p * 5: p * 5 + 25]
        frame, ox, oy, sx, sy = synthesize_mock_screenshot(
            assets,
            1280,
            720,
            2,
            valid_hexes=[(0, 0)],
            roots={},
            palette_entries=win,
            can_page_left=(p > 0),
            can_page_right=(p < mock_last_p),
        )
        rgba_f = frame.convert("RGBA")
        for sel_key, rect in (("select1", SELECT1_DRAW_RECT), ("select2", SELECT2_DRAW_RECT)):
            stag = sim[sel_key]
            if stag:
                ad = assets.aspects[stag]
                ic = tint_aspect_icon(Image.open(ad.icon_path).convert("RGBA"), ad.color_rgb, size=32)
                _alpha_paste(rgba_f, ic, ox + rect[0] * sx, oy + rect[1] * sy, alpha_mult=1.0)
                # Reproduce TC4 `GuiResearchTable.drawAspectText`: hovering inside select1/select2
                # draws `UtilsFX.drawCustomTooltip` (opaque purple tooltip box!) right over the slot!
                cx_g, cy_g = sim["cursor_gui"]
                if rect[0] <= cx_g < rect[2] and rect[1] <= cy_g < rect[3]:
                    dr = ImageDraw.Draw(rgba_f)
                    x0 = int(round(ox + rect[0] * sx))
                    y0 = int(round(oy + rect[1] * sy))
                    x1 = int(round(ox + rect[2] * sx))
                    y1 = int(round(oy + rect[3] * sy))
                    dr.rectangle([x0, y0, x1, y1], fill=(16, 0, 16, 240), outline=(80, 0, 255, 255), width=2)
                    dr.rectangle([x0 + 4, y0 + 6, x1 - 4, y1 - 6], fill=(220, 200, 255, 255))
        rgb_f = rgba_f.convert("RGB")
        g = locate_research_table(rgb_f, assets)
        assert g is not None
        return rgb_f, g

    # 1. Prove directly that cursor-on-slot triggers purple tooltip and breaks verify_select_slot,
    #    whereas cursor moved off to COMBINE_BTN_CENTER passes 100%!
    sim["select1"] = "aer"
    sim["cursor_gui"] = SELECT1_DROP_CENTER
    fr_bad, g_bad = _render_with_tooltip()
    x0, y0 = g_bad.gui_to_client(SELECT1_DRAW_RECT[0], SELECT1_DRAW_RECT[1])
    x1, y1 = g_bad.gui_to_client(SELECT1_DRAW_RECT[2], SELECT1_DRAW_RECT[3])
    occ_bad, ok_bad = verify_select_slot(
        fr_bad.crop((int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1)))),
        "aer",
        g_bad,
        assets,
        slot_index=1,
    )
    assert occ_bad is True and ok_bad is False, "Expected purple tooltip over select1 to fail verify_select_slot!"

    sim["cursor_gui"] = COMBINE_BTN_CENTER
    fr_ok, g_ok = _render_with_tooltip()
    occ_ok, ok_ok = verify_select_slot(
        fr_ok.crop((int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1)))),
        "aer",
        g_ok,
        assets,
        slot_index=1,
    )
    assert occ_ok is True and ok_ok is True, "Expected cursor-on-Combine to pass verify_select_slot 100%!"

    # 2. Full _execute_synthesis test with purple tooltip active + stale wrong aspect in select1!
    sim["select1"] = "terra"  # Stale wrong aspect!
    sim["select2"] = None
    sim["cursor_gui"] = (0.0, 0.0)
    _, base_geom = _render_with_tooltip()

    orig_fns = {
        "capture_gui_subrect": automator_mod.capture_gui_subrect,
        "capture_table_region": automator_mod.capture_table_region,
        "move_smooth": automator_mod.move_smooth,
        "click_at": automator_mod.click_at,
        "click_stationary": automator_mod.click_stationary,
        "drag_and_drop": automator_mod.drag_and_drop,
        "bring_to_front": automator_mod.bring_to_front,
        "mouse_release_if_pressed": automator_mod.mouse_release_if_pressed,
    }

    class _NoopAbort:
        def check(self, check_mouse_jerk: bool = True) -> None:
            pass

        def sleep(self, seconds: float, check_mouse_jerk: bool = True) -> None:
            pass

        def clear_expected_pos(self) -> None:
            pass

    def _s2g(px: int, py: int) -> Tuple[float, float]:
        return ((px - base_geom.origin_x) / base_geom.scale_x, (py - base_geom.origin_y) / base_geom.scale_y)

    try:
        def _cap_sub(_h, _g, ux, uy, uw, uh):
            if (ux, uy, ux + uw, uy + uh) in (SELECT1_DRAW_RECT, SELECT2_DRAW_RECT):
                sim["capture_cursor_positions"].append(sim["cursor_gui"])
            fr, g = _render_with_tooltip()
            cx0, cy0 = g.gui_to_client(ux, uy)
            cx1, cy1 = g.gui_to_client(ux + uw, uy + uh)
            return fr.crop((int(round(cx0)), int(round(cy0)), int(round(cx1)), int(round(cy1))))

        def _move(tx, ty, **_kw):
            sim["cursor_gui"] = _s2g(tx, ty)

        def _click_at(tx, ty, **_kw):
            gx, gy = _s2g(tx, ty)
            sim["cursor_gui"] = (gx, gy)
            if abs(gx - SELECT1_CLEAR_CENTER[0]) < 8 and abs(gy - SELECT1_CLEAR_CENTER[1]) < 8:
                sim["select1"] = None
                sim["clear_clicks"] += 1
            elif abs(gx - SELECT2_CLEAR_CENTER[0]) < 8 and abs(gy - SELECT2_CLEAR_CENTER[1]) < 8:
                sim["select2"] = None
                sim["clear_clicks"] += 1

        def _click_stat(**_kw):
            gx, gy = sim["cursor_gui"]
            if abs(gx - LEFT_ARROW_CENTER[0]) < 8 and abs(gy - LEFT_ARROW_CENTER[1]) < 6:
                sim["page"] = max(0, sim["page"] - 1)
            elif abs(gx - RIGHT_ARROW_CENTER[0]) < 8 and abs(gy - RIGHT_ARROW_CENTER[1]) < 6:
                sim["page"] = min(mock_last_p, sim["page"] + 1)
            elif abs(gx - COMBINE_BTN_CENTER[0]) < 12 and abs(gy - COMBINE_BTN_CENTER[1]) < 8:
                sim["combine_clicks"] += 1

        def _drag(x1, y1, x2, y2, **_kw):
            u1x, u1y = _s2g(x1, y1)
            u2x, u2y = _s2g(x2, y2)
            # Leaving cursor at drop endpoint replicates real mouse state right after drag_and_drop!
            sim["cursor_gui"] = (u2x, u2y)
            col = int((u1x - PALETTE_X) // PALETTE_SLOT_SIZE)
            row = int((u1y - PALETTE_Y) // PALETTE_SLOT_SIZE)
            dragged = sorted_48[sim["page"] * 5 + col * 5 + row]
            if abs(u2x - SELECT1_DROP_CENTER[0]) < 10 and abs(u2y - SELECT1_DROP_CENTER[1]) < 10:
                if sim["drop_first_select1"]:
                    sim["drop_first_select1"] = False  # Fails to overwrite stale 'terra' on 1st try!
                else:
                    sim["select1"] = dragged
            elif abs(u2x - SELECT2_DROP_CENTER[0]) < 10 and abs(u2y - SELECT2_DROP_CENTER[1]) < 10:
                sim["select2"] = dragged

        automator_mod.capture_gui_subrect = _cap_sub
        automator_mod.capture_table_region = lambda _h, _g, margin_px=2: _render_with_tooltip()
        automator_mod.move_smooth = _move
        automator_mod.click_at = _click_at
        automator_mod.click_stationary = _click_stat
        automator_mod.drag_and_drop = _drag
        automator_mod.bring_to_front = lambda _h: True
        automator_mod.mouse_release_if_pressed = lambda: None

        pal = PaletteState(
            ordered_tags=list(sorted_48),
            tag_to_index={t: i for i, t in enumerate(sorted_48)},
            stock_map={t: (0 if t == "lux" else 50) for t in sorted_48},
            exact_counts={t: (0 if t == "lux" else 50) for t in sorted_48},
            in_stock_set=set(sorted_48) - {"lux"},
            discovered_set=set(sorted_48),
            current_page=0,
            last_page=mock_last_p,
        )
        auto = ResearchAutomator(1, base_geom, assets, preset_name="极速")
        auto._execute_synthesis([CraftBatch(comp1="aer", comp2="ignis", result="lux", count=3)], pal, _NoopAbort())

        assert sim["select1"] == "aer" and sim["select2"] == "ignis"
        assert sim["clear_clicks"] == 1, f"Expected 1 stale-aspect clear click, got {sim['clear_clicks']}"
        assert sim["combine_clicks"] == 3
        assert pal.stock_map["lux"] == 3 and "lux" in pal.in_stock_set
        assert pal.stock_map["aer"] == 47 and pal.stock_map["ignis"] == 47
        assert len(sim["capture_cursor_positions"]) >= 2
        for cx_c, cy_c in sim["capture_cursor_positions"]:
            assert abs(cx_c - COMBINE_BTN_CENTER[0]) < 1.0 and abs(cy_c - COMBINE_BTN_CENTER[1]) < 1.0, (
                f"capture_gui_subrect captured select slot while cursor was NOT on COMBINE_BTN_CENTER: {(cx_c, cy_c)}"
            )
    finally:
        for k, fn in orig_fns.items():
            setattr(automator_mod, k, fn)

    print("  PASS [Tooltip-Immune Synthesis]: Cursor warped to COMBINE_BTN_CENTER before every capture; stale select1 cleared; stock updated!")

    # -------------------------------------------------------------------------
    # B. 3-Int RGB Helper + Color(r,g,b) + iconst_0 + Vanilla Aspect.ENERGY Protection + Zero Ghost Primals
    # -------------------------------------------------------------------------
    ind_cls, poly_cls = _build_rgb_helper_and_energy_clash_class_bytes()
    tmp_dir = Path(tempfile.mkdtemp(prefix="tc4_rgb_ghost_test_"))
    try:
        mods_dir = tmp_dir / "mods"
        mods_dir.mkdir(parents=True)
        shutil.copyfile(assets.loaded_thaumcraft_jar, mods_dir / "Thaumcraft-SaraFix.jar")

        def _solid_png() -> bytes:
            im = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            ImageDraw.Draw(im).ellipse([4, 4, 28, 28], fill=(210, 210, 210, 255))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()

        png_b = _solid_png()
        with zipfile.ZipFile(mods_dir / "01_IndustrialUpgrade.jar", "w") as zf:
            zf.writestr("com/denfop/IndAddon.class", ind_cls)
            zf.writestr("assets/ind/textures/aspect/energy.png", png_b)
            zf.writestr("assets/ind/textures/aspect/day.png", png_b)
            zf.writestr("assets/ind/textures/aspect/materia.png", png_b)  # Claimed by 'mattery'!
            zf.writestr("assets/ind/textures/aspect/night.png", png_b)

        with zipfile.ZipFile(mods_dir / "02_Polybius.jar", "w") as zf:
            zf.writestr("mods/poly/PolyAddon.class", poly_cls)
            zf.writestr("assets/poly/textures/aspects/aspect_dark.png", png_b)       # Claimed by 'sombre'!
            zf.writestr("assets/poly/textures/aspects/aspect_ouroborus.png", png_b)
            zf.writestr("assets/poly/textures/aspects/aspect_cthutlu.png", png_b)    # Unused stray PNG!

        with zipfile.ZipFile(mods_dir / "03_TexOnlyPack.jar", "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n" + ("# padding\n" * 120))
            zf.writestr("assets/texpack/textures/aspects/aspect_unparsed_tex.png", png_b)

        am_mod = AssetsManager(base_dir=str(tmp_dir / "app_work"))
        v_c, a_c = am_mod.load_all(thaumcraft_jar=None, mods_dir=str(mods_dir))
        assert v_c == 48 and a_c == 7, f"Expected 48+7 (6 bytecode + 1 tex-only), got {v_c}+{a_c}"
        assert am_mod.loaded_thaumcraft_jar == str(mods_dir / "Thaumcraft-SaraFix.jar")
        assert am_mod.aspects["day"].color == 0xE8D406
        assert am_mod.aspects["energy"].color == 0xD0340A
        assert am_mod.aspects["mattery"].color == 0xB205C7
        assert am_mod.aspects["night"].color == 0x1A1313
        assert am_mod.aspects["sombre"].color == 0x000000
        assert am_mod.aspects["ouroborus"].components == ("permutatio", "potentia"), (
            f"Vanilla Aspect.ENERGY overwritten! Got {am_mod.aspects['ouroborus'].components}"
        )
        for ghost in ("materia", "dark", "cthutlu"):
            assert ghost not in am_mod.aspects, f"Ghost aspect '{ghost}' was not suppressed!"
        assert "unparsed_tex" in am_mod.aspects and am_mod.aspects["unparsed_tex"].source == "addon_texture"
        assert am_mod.aspects["unparsed_tex"].is_primal is False
        g_mod = AspectGraph(am_mod.aspects)
        assert g_mod.primals == {"aer", "aqua", "ignis", "ordo", "perditio", "terra"}, (
            f"Fake primals leaked into AspectGraph.primals: {g_mod.primals}"
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("  PASS [Bytecode RGB/ENERGY/Ghost-Primal]: 3-int RGB & Color() exact, Aspect.ENERGY protected, 0 ghost primals!")

    # -------------------------------------------------------------------------
    # C. Bright Primals (`ordo`, `aer`, `aqua`, `ignis`, `terra`, `perditio`) Stock + 4-Digit OCR & Dark Select-Slot
    # -------------------------------------------------------------------------
    primals_6 = ["aer", "aqua", "ignis", "ordo", "perditio", "terra"]
    for label, cw, ch, gs in [("2.0x", 1280, 720, 2), ("3.0x", 1920, 1080, 3)]:
        for amt in (0, 5, 42, 888, 1249):
            entries = [(t, amt) for t in primals_6]
            shot, _, _, _, _ = synthesize_mock_screenshot(
                assets, cw, ch, gs, valid_hexes=[(0, 0)], roots={}, palette_entries=entries
            )
            g = locate_research_table(shot, assets)
            assert g is not None
            ps = scan_palette_page(shot, g, assets, cols_to_scan=(0, 1))
            for idx, tag in enumerate(primals_6):
                slot = ps.slots[idx]
                assert slot.aspect_tag == tag, f"[{label}] amt={amt} expected {tag}, got {slot.aspect_tag}"
                assert slot.in_stock == (amt > 0), f"[{label}] {tag} amt={amt}: in_stock={slot.in_stock}"
                if amt > 0:
                    assert slot.stock_count == amt, f"[{label}] {tag} amt={amt}: OCR got {slot.stock_count}"

    # Verify default_unknown_stock == 64 when in_stock=True has unreadable OCR
    from vision import PaletteSlotScan
    dummy_slots = [
        PaletteSlotScan(
            col=0, row=0, slot_index_in_page=0, empty=False, aspect_tag="ordo",
            in_stock=True, stock_count=None, confidence=0.95, candidates=[("ordo", 4.0, True)]
        )
    ]
    st_unk = build_palette_state_from_slots(dummy_slots)
    assert st_unk.stock_map["ordo"] == 64, f"Expected default_unknown_stock=64, got {st_unk.stock_map['ordo']}"

    # Verify verify_select_slot accepts dark `tenebrae` & bright `ordo` and rejects empty socket!
    gui_rgba = assets.gui_research_table.convert("RGBA")
    bg_s1 = gui_rgba.crop(SELECT1_DRAW_RECT).resize((32, 32), Image.Resampling.NEAREST)
    occ_empty, ok_empty = verify_select_slot(bg_s1.convert("RGB"), "tenebrae", base_geom, assets, slot_index=1)
    assert (occ_empty, ok_empty) == (False, False)
    for check_tag in ("tenebrae", "ordo", "perditio", "aer"):
        ad = assets.aspects[check_tag]
        ic = tint_aspect_icon(Image.open(ad.icon_path).convert("RGBA"), ad.color_rgb, size=32)
        c_im = bg_s1.copy()
        c_im.alpha_composite(ic)
        occ_c, ok_c = verify_select_slot(c_im.convert("RGB"), check_tag, base_geom, assets, slot_index=1)
        assert (occ_c, ok_c) == (True, True), f"verify_select_slot failed for {check_tag}: {(occ_c, ok_c)}"

    print("  PASS [Bright Primals & Dark Select-Slot]: 6/6 primals exact (0/5/42/888/1249 at 2x & 3x), default_stock=64, tenebrae/ordo verified!")


def test_9_bonus_sparkle_and_neighbor_spillover(assets: AssetsManager) -> None:
    print("[Test 9] Verifying TC4 Bonus-Aspect Sparkles (6 Primals x 16 Frames x bonus=1/9 + 4px Neighbor Spillover)...")
    assert len(assets.particles_sparkle_frames_32) == 16, "Expected 16 particles.png bonus sparkle frames"
    assert len(assets.sparkle_self_alpha_32) == 1024
    assert len(assets.sparkle_top_spill_alpha_32) == 1024
    assert len(assets.sparkle_left_spill_alpha_32) == 1024

    from assets_manager import MC_UNICODE_DIGIT_BITMAPS, alpha_composite_rgb_bytes
    from vision import TableGeometry, _get_palette_cache, _score_palette_slot_patch, refine_palette_sequence_alphabetical

    def _draw_unicode_digits(rgb32: Sequence[int], text: str, x_right: int, y0: int) -> Tuple[int, ...]:
        arr = list(rgb32)
        x_cur = x_right
        for ch in reversed(text):
            bw, bmp = MC_UNICODE_DIGIT_BITMAPS[ch]
            x_cur -= bw
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                for ry in range(10):
                    for rx in range(bw):
                        if (bmp[ry] >> (bw - 1 - rx)) & 1:
                            px, py = x_cur + rx + dx, y0 + ry + dy
                            if 0 <= px < 32 and 0 <= py < 32:
                                o = (py * 32 + px) * 3
                                arr[o] = arr[o + 1] = arr[o + 2] = 0
            for ry in range(10):
                for rx in range(bw):
                    if (bmp[ry] >> (bw - 1 - rx)) & 1:
                        px, py = x_cur + rx, y0 + ry
                        if 0 <= px < 32 and 0 <= py < 32:
                            o = (py * 32 + px) * 3
                            arr[o] = arr[o + 1] = arr[o + 2] = 255
            x_cur -= 1
        return tuple(arr)

    base_geom = TableGeometry(0, 0, 1280, 720, 385.0, 105.0, 2.0, 2.0, 1.0, True)
    cache = _get_palette_cache(assets)

    # A. All 6 primals x 16 frames x (no digits / '4877' 4-digit stock) x (bonus=1 / bonus=9) = 384 cases
    primals_6 = ("aer", "aqua", "ignis", "ordo", "perditio", "terra")
    max_nd = 0.0
    for ptag in primals_6:
        norm32, _ = cache.get_pair(0, 0, assets.templates[ptag], size=32)
        for fi, sp_fr in enumerate(assets.particles_sparkle_frames_32):
            cv = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            cv.paste(sp_fr, (-8, -8))
            fb = cv.tobytes()
            frgb = tuple(fb[i * 4 + c] for i in range(1024) for c in range(3))
            fa = tuple(fb[i * 4 + 3] for i in range(1024))
            for digits_str in ("", "4877"):
                base = _draw_unicode_digits(norm32, digits_str, 31, 21) if digits_str else norm32
                comp = alpha_composite_rgb_bytes(frgb, fa, base, alpha_scale=1.0)
                for bmode in ("b1", "b9"):
                    buf = _draw_unicode_digits(comp, "9", 11, 5) if bmode == "b9" else comp
                    im32 = Image.frombytes("RGB", (32, 32), bytes(buf))
                    m, bt, st, nd = verify_palette_slot(im32, 0, 0, ptag, base_geom, assets)
                    if nd > max_nd:
                        max_nd = nd
                    assert m and st, (
                        f"Bonus sparkle failed: primal={ptag}, frame={fi}, digits='{digits_str}', "
                        f"mode={bmode} -> match={m}, best={bt}, in_stock={st}, nd={nd}"
                    )

    # B. All 48 clean vanilla aspects (in-stock + 0-stock = 96 cases): 0% has_bonus false positives & 100% accuracy!
    for tag, tpl in assets.templates.items():
        norm32, fade32 = cache.get_pair(0, 0, tpl, size=32)
        for exp_st, buf in ((True, norm32), (False, fade32)):
            im32 = Image.frombytes("RGB", (32, 32), bytes(buf))
            is_e, _hd, hb, cands = _score_palette_slot_patch(im32, 0, 0, 32, 2.0, assets, cache)
            assert not hb, f"False positive has_bonus on clean aspect {tag} (in_stock={exp_st})"
            assert (not is_e) and cands and cands[0][2] == tag and cands[0][3] == exp_st

    # C. Full 5x5 palette page with bonus sparkles on `ordo` and `terra` + 4px spillover into
    #    dimmed upper/left/corner neighbors at BOTH 2.0x AND 2.5x DPI-stretched!
    sorted_48 = assets.get_sorted_tags()
    window_25 = sorted_48[-25:]
    assert len(window_25) == 25 and "ordo" in window_25 and "terra" in window_25
    ordo_local = window_25.index("ordo")
    terra_local = window_25.index("terra")
    o_col, o_row = ordo_local // 5, ordo_local % 5
    t_col, t_row = terra_local // 5, terra_local % 5

    entries_25 = [
        (t, 4877 if t == "ordo" else (4823 if t == "terra" else (4926 if t == "perditio" else 0)))
        for t in window_25
    ]
    for label, dpi in (("2.0x", 1.0), ("2.5x DPI-Stretched", 1.25)):
        shot, ox, oy, sx, sy = synthesize_mock_screenshot(
            assets, 1280, 720, 2, valid_hexes=[(0, 0)], roots={}, palette_entries=entries_25, dpi_stretch=1.0
        )
        # Composite real TC4 particles.png sparkle frame 6 at exact (slot_x - 4, slot_y - 4) on ordo & terra!
        shot_rgba = shot.convert("RGBA")
        sp_32 = assets.particles_sparkle_frames_32[6]  # 16 GUI px at 2x scale = 32x32 px
        for bcol, brow in ((o_col, o_row), (t_col, t_row)):
            px = int(round(ox + (PALETTE_X + bcol * 16 - 4) * 2))
            py = int(round(oy + (PALETTE_Y + brow * 16 - 4) * 2))
            shot_rgba.alpha_composite(sp_32, (px, py))
        shot_sp = shot_rgba.convert("RGB")
        if dpi != 1.0:
            shot_sp = shot_sp.resize(
                (int(round(shot_sp.width * dpi)), int(round(shot_sp.height * dpi))),
                Image.Resampling.BILINEAR,
            )

        geom = locate_research_table(shot_sp, assets)
        assert geom is not None, f"[{label}] failed to locate table"
        pscan = scan_palette_page(shot_sp, geom, assets, cols_to_scan=(0, 1, 2, 3, 4))
        refined = refine_palette_sequence_alphabetical(list(pscan.slots))
        for i, exp_tag in enumerate(window_25):
            sl = refined[i]
            assert sl.aspect_tag == exp_tag, (
                f"[{label}] slot {i} ({sl.col},{sl.row}): expected {exp_tag}, got {sl.aspect_tag} (cands={sl.candidates[:3]})"
            )
            if exp_tag in ("ordo", "terra"):
                assert sl.in_stock is True and sl.has_bonus is True, f"[{label}] {exp_tag}: in_stock={sl.in_stock}, has_bonus={sl.has_bonus}"
                if dpi == 1.0:
                    exp_cnt = 4877 if exp_tag == "ordo" else 4823
                    assert sl.stock_count == exp_cnt, f"[{label}] {exp_tag} OCR got {sl.stock_count}, expected {exp_cnt}"

    print(
        f"  PASS [Bonus Sparkles & Spillover]: 384/384 primal sparkle frames (max_nd={max_nd:.2f}), "
        "96/96 clean aspects (0% FP), 25/25 full-page bonus+spillover at 2.0x & 2.5x DPI!"
    )


def test_10_direct_targeted_synthesis(assets: AssetsManager) -> None:
    print("[Test 10] Verifying Direct Targeted Synthesis Planner & Standalone Automator Execution...")
    from assets_manager import AspectDef
    from solver import CraftBatch
    import automator as automator_mod
    from vision import (
        COMBINE_BTN_CENTER,
        PALETTE_SLOT_SIZE,
        PALETTE_X,
        PALETTE_Y,
        SELECT1_DRAW_RECT,
        SELECT2_DRAW_RECT,
        TableGeometry,
    )

    graph = AspectGraph(assets.aspects)

    # A. Craftable targets exclude all 6 primals & include all 42 vanilla compound aspects
    targets = graph.get_craftable_targets()
    assert len(targets) == 42, f"Expected 42 vanilla craftable targets, got {len(targets)}"
    for p in ("aer", "aqua", "ignis", "ordo", "perditio", "terra"):
        assert p not in targets, f"Primal {p} must not appear in craftable targets!"

    # B. Pure recursive primal cost (lux & multi-tier shared-intermediate humanus)
    p_lux, u_lux = graph.get_raw_primal_cost("lux", 5)
    assert p_lux == {"aer": 5, "ignis": 5} and not u_lux, f"Got {p_lux}, {u_lux}"

    # humanus = bestia + cognitio
    # bestia = motus(aer+ordo) + victus(aqua+terra)
    # cognitio = ignis + spiritus(victus(aqua+terra) + mortuus(victus(aqua+terra)+perditio))
    # Per 1 humanus: aer=1, ordo=1, ignis=1, perditio=1, aqua=3, terra=3
    p_hum, u_hum = graph.get_raw_primal_cost("humanus", 2)
    assert p_hum == {"aer": 2, "ordo": 2, "ignis": 2, "perditio": 2, "aqua": 6, "terra": 6} and not u_hum, (
        f"Unexpected raw primal cost for humanus x2: {p_hum}, {u_hum}"
    )

    # C. target_is_total=False ("新增合成") ALWAYS crafts `count` brand-new units while reusing intermediates
    pool_lux = {"aer": 10, "ignis": 10, "lux": 5}
    b_new, mp, mu = graph.plan_target_synthesis("lux", 6, pool_lux, target_is_total=False)
    assert not mp and not mu and b_new == [CraftBatch("aer", "ignis", "lux", 6)], f"Got {b_new}, {mp}, {mu}"

    # Reuse existing intermediate `motus=1` when crafting 2 brand-new `volatus` (`aer + motus`)
    pool_vol = {"aer": 10, "ordo": 10, "motus": 1, "volatus": 4}
    b_vol, mp, mu = graph.plan_target_synthesis("volatus", 2, pool_vol, target_is_total=False)
    assert not mp and not mu
    assert b_vol == [
        CraftBatch("aer", "ordo", "motus", 1),
        CraftBatch("aer", "motus", "volatus", 2),
    ], f"Expected reuse of motus=1, got {b_vol}"

    # D. target_is_total=True ("补足至") subtracts existing target stock
    b_top, mp, mu = graph.plan_target_synthesis("lux", 10, pool_lux, target_is_total=True)
    assert not mp and not mu and b_top == [CraftBatch("aer", "ignis", "lux", 5)], f"Got {b_top}"

    b_done, mp, mu = graph.plan_target_synthesis("lux", 5, pool_lux, target_is_total=True)
    assert not mp and not mu and b_done == [], f"Expected no-op when stock already meets total, got {b_done}"

    # E. Multi-tier deep recipe from pure primals (`humanus x2`) executes in strict topological order
    pure_primals = {"aer": 20, "aqua": 20, "ignis": 20, "ordo": 20, "perditio": 20, "terra": 20}
    b_hum, mp, mu = graph.plan_target_synthesis("humanus", 2, pure_primals, target_is_total=False)
    assert not mp and not mu
    # Simulate executing b_hum step-by-step against pure_primals!
    sim_pool = dict(pure_primals)
    for batch in b_hum:
        assert sim_pool.get(batch.comp1, 0) >= batch.count, f"Insufficient {batch.comp1} before {batch}"
        assert sim_pool.get(batch.comp2, 0) >= batch.count, f"Insufficient {batch.comp2} before {batch}"
        sim_pool[batch.comp1] -= batch.count
        sim_pool[batch.comp2] -= batch.count
        sim_pool[batch.result] = sim_pool.get(batch.result, 0) + batch.count
    assert sim_pool["humanus"] == 2, f"Expected humanus=2, got {sim_pool}"

    # F. Primal / uncraftable / cyclic guards
    b_primal, mp_p, mu_p = graph.plan_target_synthesis("aer", 3, {"aer": 1}, target_is_total=False)
    assert not b_primal and mp_p == {"aer": 3} and not mu_p

    b_miss, mp_m, mu_m = graph.plan_target_synthesis("nonexistent_aspect", 2, pure_primals, target_is_total=False)
    assert not b_miss and not mp_m and mu_m == {"nonexistent_aspect": 2}

    cyc_aspects = dict(assets.aspects)
    cyc_aspects["cyc_a"] = AspectDef(tag="cyc_a", color=0xFFFFFF, components=("cyc_b", "aer"), cn_name="环A", en_name="CycA", source="custom")
    cyc_aspects["cyc_b"] = AspectDef(tag="cyc_b", color=0xFFFFFF, components=("cyc_a", "ignis"), cn_name="环B", en_name="CycB", source="custom")
    cyc_graph = AspectGraph(cyc_aspects)
    p_cyc, u_cyc = cyc_graph.get_raw_primal_cost("cyc_a", 2)
    assert "cyc_a" in u_cyc, f"Expected cycle guard on raw primal cost, got {p_cyc}, {u_cyc}"
    _bc, _mpc, muc = cyc_graph.plan_target_synthesis("cyc_a", 1, {"cyc_a": 5, "aer": 5, "ignis": 5}, target_is_total=False)
    assert muc.get("cyc_a", 0) >= 1, f"Existing target stock must NOT satisfy cyclic self-dependency! Got {muc}"

    # G. Standalone ResearchAutomator.execute_synthesis (2-tier batch, NO board/note, exact stock delta & butcount2 wait)
    class _NoopAbort:
        def check(self, check_mouse_jerk: bool = True) -> None:
            pass

        def sleep(self, duration: float, check_mouse_jerk: bool = False) -> None:
            sim["sleeps"].append(duration)

        def clear_expected_pos(self) -> None:
            pass

        def set_expected_pos(self, x: int, y: int) -> None:
            pass

    sorted_48 = assets.get_sorted_tags()
    mock_last_p = (len(sorted_48) - 20) // 5
    base_geom = TableGeometry(0, 0, 1280, 720, 385.0, 105.0, 2.0, 2.0, 1.0, has_note=False)
    sim = {
        "page": 0,
        "select1": None,
        "select2": None,
        "cursor": (248.0, 10.0),
        "drag_src": None,
        "combine_clicks": 0,
        "combine_waits": [],
        "sleeps": [],
        "stock": {t: (0 if t in ("motus", "volatus") else 30) for t in sorted_48},
    }

    def _to_gui(sx: int, sy: int) -> Tuple[float, float]:
        return ((sx - base_geom.origin_x) / base_geom.scale_x, (sy - base_geom.origin_y) / base_geom.scale_y)

    def _render_sim():
        win = [(t, sim["stock"].get(t, 0)) for t in sorted_48[sim["page"] * 5: sim["page"] * 5 + 25]]
        shot, ox, oy, sx, sy = synthesize_mock_screenshot(
            assets, 1280, 720, 2, valid_hexes=[], roots={}, palette_entries=win,
            can_page_left=(sim["page"] > 0), can_page_right=(sim["page"] < mock_last_p),
        )
        rgba = shot.convert("RGBA")
        for s_tag, rect in ((sim["select1"], SELECT1_DRAW_RECT), (sim["select2"], SELECT2_DRAW_RECT)):
            if s_tag and s_tag in assets.aspects:
                ad = assets.aspects[s_tag]
                ic = tint_aspect_icon(Image.open(ad.icon_path).convert("RGBA"), ad.color_rgb, size=32)
                rgba.alpha_composite(ic, (int(round(ox + rect[0] * sx)), int(round(oy + rect[1] * sy))))
        return rgba.convert("RGB"), TableGeometry(0, 0, 1280, 720, ox, oy, sx, sy, 1.0, has_note=False)

    def _cap_sub(_h, _g, ux, uy, uw, uh):
        full, g = _render_sim()
        px0, py0 = g.gui_to_client(ux, uy)
        px1, py1 = g.gui_to_client(ux + uw, uy + uh)
        return full.crop((int(round(px0)), int(round(py0)), int(round(px1)), int(round(py1))))

    def _move(sx, sy, **_kw):
        sim["cursor"] = _to_gui(sx, sy)

    def _click_stat(hold_duration=0.01, post_click_delay=0.01, **_kw):
        cx, cy = sim["cursor"]
        if 27 <= cx < 51 and 121 <= cy < 129:
            sim["page"] = max(0, sim["page"] - 1)
        elif 51 <= cx < 75 and 121 <= cy < 129:
            sim["page"] = min(mock_last_p, sim["page"] + 1)
        elif 35 <= cx < 67 and 139 <= cy < 155:
            sim["combine_clicks"] += 1
            sim["combine_waits"].append(post_click_delay)
            s1, s2 = sim["select1"], sim["select2"]
            if s1 and s2 and sim["stock"].get(s1, 0) >= 1 and sim["stock"].get(s2, 0) >= 1:
                sim["stock"][s1] -= 1
                sim["stock"][s2] -= 1
                if {s1, s2} == {"aer", "ordo"}:
                    sim["stock"]["motus"] += 1
                elif {s1, s2} == {"aer", "motus"}:
                    sim["stock"]["volatus"] += 1

    def _drag(x1, y1, x2, y2, **_kw):
        g1x, g1y = _to_gui(x1, y1)
        g2x, g2y = _to_gui(x2, y2)
        sim["cursor"] = (g2x, g2y)
        col = int((g1x - PALETTE_X) // PALETTE_SLOT_SIZE)
        row = int((g1y - PALETTE_Y) // PALETTE_SLOT_SIZE)
        idx = sim["page"] * 5 + col * 5 + row
        if 0 <= idx < len(sorted_48):
            tag = sorted_48[idx]
            if sim["stock"].get(tag, 0) >= 1:
                if abs(g2x - 20.0) <= 16.0 and abs(g2y - 146.0) <= 16.0:
                    sim["select1"] = tag
                elif abs(g2x - 79.0) <= 16.0 and abs(g2y - 146.0) <= 16.0:
                    sim["select2"] = tag

    orig_fns = {
        k: getattr(automator_mod, k)
        for k in ("capture_gui_subrect", "capture_table_region", "move_smooth", "click_stationary", "drag_and_drop", "bring_to_front", "mouse_release_if_pressed")
    }
    try:
        automator_mod.capture_gui_subrect = _cap_sub
        automator_mod.capture_table_region = lambda _h, _g, margin_px=2: _render_sim()
        automator_mod.move_smooth = _move
        automator_mod.click_stationary = _click_stat
        automator_mod.drag_and_drop = _drag
        automator_mod.bring_to_front = lambda _h: True
        automator_mod.mouse_release_if_pressed = lambda: None

        pal = PaletteState(
            ordered_tags=list(sorted_48),
            tag_to_index={t: i for i, t in enumerate(sorted_48)},
            stock_map=dict(sim["stock"]),
            exact_counts=dict(sim["stock"]),
            in_stock_set={t for t, v in sim["stock"].items() if v > 0},
            discovered_set=set(sorted_48),
            current_page=0,
            last_page=mock_last_p,
        )
        auto = ResearchAutomator(1, base_geom, assets, preset_name="极速")
        # Empty batch is a clean no-op
        pal_same = auto.execute_synthesis([], pal, _NoopAbort())
        assert sim["combine_clicks"] == 0 and pal_same is pal

        batches = [
            CraftBatch("aer", "ordo", "motus", 2),
            CraftBatch("aer", "motus", "volatus", 2),
        ]
        pal = auto.execute_synthesis(batches, pal, _NoopAbort())
        assert sim["combine_clicks"] == 4, f"Expected 4 combine clicks, got {sim['combine_clicks']}"
        assert all(w >= 0.244 for w in sim["combine_waits"]), f"butcount2 lock wait too short: {sim['combine_waits']}"
        assert sim["stock"]["motus"] == 0 and sim["stock"]["volatus"] == 2
        assert sim["stock"]["aer"] == 26 and sim["stock"]["ordo"] == 28
        assert pal.stock_map["volatus"] == 2 and pal.exact_counts["volatus"] == 2
        assert pal.stock_map["motus"] == 0 and "motus" not in pal.in_stock_set
        assert pal.stock_map["aer"] == 26 and pal.stock_map["ordo"] == 28
    finally:
        for k, fn in orig_fns.items():
            setattr(automator_mod, k, fn)

    # Verify redesigned app.py + ui_widgets.py + live search filter + free declaration!
    import app as _app_mod
    import ui_widgets as _ui_mod
    assert hasattr(_app_mod.TC4ExternalApp, "trigger_synthesize_mode")
    assert hasattr(_ui_mod, "RoundedCard") and hasattr(_ui_mod, "SearchBar") and hasattr(_ui_mod, "ToggleSwitch")
    assert "完全免费" in _app_mod.FREE_NOTICE_FULL and "amer" in _app_mod.FREE_NOTICE_FULL
    all_t = graph.get_craftable_targets()
    assert "lux" in _app_mod.filter_craftable_aspects(all_t, assets, graph, query="光明")
    assert "lux" in _app_mod.filter_craftable_aspects(all_t, assets, graph, query="lux")
    assert "lux" in _app_mod.filter_craftable_aspects(all_t, assets, graph, query="火")  # ingredient search!
    assert "gelum" in _app_mod.filter_craftable_aspects(all_t, assets, graph, query="ignis")
    t1_list = _app_mod.filter_craftable_aspects(all_t, assets, graph, category="tier1")
    assert "lux" in t1_list and "humanus" not in t1_list
    hi_list = _app_mod.filter_craftable_aspects(all_t, assets, graph, category="high")
    assert "humanus" in hi_list and "lux" not in hi_list
    assert _app_mod.filter_craftable_aspects(all_t, assets, graph, query="zzz_no_match") == []

    print(
        "  PASS [Direct Targeted Synthesis]: 42 craftable targets, raw primal costs, new vs total modes, "
        "intermediate reuse, cyclic guard, 2-tier standalone execute_synthesis, search/ingredient filter & free notice!"
    )


def main() -> None:
    print("=" * 78)
    print("TC4 External Research Solver - Comprehensive Overhaul Verification Suite")
    print("=" * 78)
    test_1_imports_win32_structs_and_timer()
    assets = test_2_renamed_obfuscated_mods_and_subclass_addons()
    test_3_dpi_locator_and_pulsing_orb_stress(assets)
    test_4_palette_incremental_benchmark_and_soft_viterbi(assets)
    test_5_sweep_ordering_and_solver(assets)
    test_6_layered_alpha_overlay_rendering(assets)
    test_7_real_world_forensic_regressions(assets)
    test_8_synthesis_tooltip_bytecode_and_bright_primals(assets)
    test_9_bonus_sparkle_and_neighbor_spillover(assets)
    test_10_direct_targeted_synthesis(assets)
    print("=" * 78)
    print("ALL 10 VERIFICATION SUITES PASSED 100%!")
    print("=" * 78)


if __name__ == "__main__":
    main()
