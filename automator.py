"""
automator.py - High-Speed Automated Pagination Scanner, Synthesizer, and Hex Drag-and-Drop Executor.

Features:
- Windows 1ms HighPrecisionTimer eliminates 15.6ms sleep quantization.
- "极速" (Turbo, default) preset: instant cursor warp, stationary arrow/combine clicking,
  ~105ms/hex LWJGL2-safe drag (~9-10 hexes/sec), and 218ms combine cooldown.
- Fast rewind (only captures 24x8 left-arrow subrect <1ms) + incremental column-4-only scan (5x faster).
- Monotonic single-sweep placement ordering eliminates back-and-forth palette scrolling.
- Session palette cache verification (<25ms) + local stock tracking for instant consecutive notes.
- Continuous ESC / F9 / mouse-jerk / focus-loss abort safety with guaranteed mouse button release.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from PIL import Image

from assets_manager import AssetsManager
from solver import CraftBatch, HexCoord, SolvePlan
from vision import (
    COMBINE_BTN_CENTER,
    LEFT_ARROW_CENTER,
    LEFT_ARROW_RECT,
    PALETTE_SLOT_SIZE,
    PALETTE_X,
    PALETTE_Y,
    RIGHT_ARROW_CENTER,
    RIGHT_ARROW_RECT,
    SAFE_IDLE_GUI_POS,
    SELECT1_CLEAR_CENTER,
    SELECT1_DRAW_RECT,
    SELECT1_DROP_CENTER,
    SELECT2_CLEAR_CENTER,
    SELECT2_DRAW_RECT,
    SELECT2_DROP_CENTER,
    PaletteSlotScan,
    TableGeometry,
    check_board_hexes_empty,
    detect_arrow_from_patch,
    hex_to_gui_center,
    refine_palette_sequence_alphabetical,
    scan_palette_page,
    verify_palette_slot,
    verify_select_slot,
)
from win32_bridge import (
    AbortController,
    AutomationAborted,
    HighPrecisionTimer,
    bring_to_front,
    capture_gui_subrect,
    capture_table_region,
    click_at,
    click_stationary,
    drag_and_drop,
    mouse_release_if_pressed,
    move_smooth,
)

LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class SpeedPreset:
    name: str
    move_duration: float
    drag_duration: float
    pre_down_delay: float
    down_hold_delay: float
    pre_up_delay: float
    post_up_delay: float
    click_hold: float
    page_wait: float
    combine_cooldown: float
    humanize: bool


SPEED_PRESETS: Dict[str, SpeedPreset] = {
    "极速": SpeedPreset(
        name="极速",
        move_duration=0.0,
        drag_duration=0.020,
        pre_down_delay=0.012,
        down_hold_delay=0.052,
        pre_up_delay=0.028,
        post_up_delay=0.018,
        click_hold=0.024,
        page_wait=0.045,
        combine_cooldown=0.245,
        humanize=False,
    ),
    "快速": SpeedPreset(
        name="快速",
        move_duration=0.028,
        drag_duration=0.050,
        pre_down_delay=0.018,
        down_hold_delay=0.058,
        pre_up_delay=0.032,
        post_up_delay=0.028,
        click_hold=0.026,
        page_wait=0.060,
        combine_cooldown=0.258,
        humanize=False,
    ),
    "标准": SpeedPreset(
        name="标准",
        move_duration=0.062,
        drag_duration=0.095,
        pre_down_delay=0.028,
        down_hold_delay=0.072,
        pre_up_delay=0.040,
        post_up_delay=0.048,
        click_hold=0.032,
        page_wait=0.085,
        combine_cooldown=0.280,
        humanize=False,
    ),
    "拟人": SpeedPreset(
        name="拟人",
        move_duration=0.125,
        drag_duration=0.180,
        pre_down_delay=0.045,
        down_hold_delay=0.088,
        pre_up_delay=0.055,
        post_up_delay=0.075,
        click_hold=0.042,
        page_wait=0.115,
        combine_cooldown=0.320,
        humanize=True,
    ),
}

DEFAULT_SPEED_PRESET = "极速"


@dataclass
class PaletteState:
    ordered_tags: List[str] = field(default_factory=list)
    tag_to_index: Dict[str, int] = field(default_factory=dict)
    stock_map: Dict[str, int] = field(default_factory=dict)
    exact_counts: Dict[str, Optional[int]] = field(default_factory=dict)
    in_stock_set: Set[str] = field(default_factory=set)
    discovered_set: Set[str] = field(default_factory=set)
    current_page: int = 0
    last_page: int = 0


def build_palette_state_from_slots(
    slots: List[PaletteSlotScan],
    current_page: int = 0,
    last_page: int = 0,
    default_unknown_stock: int = 64,
) -> PaletteState:
    """Convert refined ordered PaletteSlotScan list into a PaletteState lookup object."""
    refined = refine_palette_sequence_alphabetical(list(slots))
    ordered_tags: List[str] = []
    tag_to_index: Dict[str, int] = {}
    stock_map: Dict[str, int] = {}
    exact_counts: Dict[str, Optional[int]] = {}
    in_stock_set: Set[str] = set()
    discovered_set: Set[str] = set()

    for slot in refined:
        if slot.empty:
            continue
        idx = len(ordered_tags)
        tag = slot.aspect_tag or f"_unknown_slot_{idx}"
        ordered_tags.append(tag)
        if tag.startswith("_unknown"):
            continue
        if tag not in tag_to_index:
            tag_to_index[tag] = idx
        discovered_set.add(tag)
        exact_counts[tag] = slot.stock_count
        if slot.in_stock:
            in_stock_set.add(tag)
            stock_map[tag] = (
                slot.stock_count
                if (slot.stock_count is not None and slot.stock_count > 0)
                else default_unknown_stock
            )
        else:
            stock_map[tag] = 0

    # Exact TC4 lastPage formula: max(0, ceil((count - 25) / 5)) == max(0, (count - 21) // 5)
    exact_last = max(0, (len(ordered_tags) - 21) // 5) if len(ordered_tags) > 25 else 0
    calc_last = max(last_page, exact_last)
    return PaletteState(
        ordered_tags=ordered_tags,
        tag_to_index=tag_to_index,
        stock_map=stock_map,
        exact_counts=exact_counts,
        in_stock_set=in_stock_set,
        discovered_set=discovered_set,
        current_page=current_page,
        last_page=calc_last,
    )


def sort_placements_for_palette_sweep(
    placements: Sequence[Tuple[int, int, str]],
    palette: PaletteState,
) -> List[Tuple[int, int, str]]:
    """
    TC4 hex placements are order-independent! Sort placements monotonically by
    `palette.tag_to_index[tag]` (ascending or descending depending on which endpoint is closer
    to `palette.current_page`) to group duplicate aspects and reduce scrolling to at most 1 sweep.
    """
    items = list(placements)
    if len(items) <= 1:
        return items

    def _idx(item: Tuple[int, int, str]) -> int:
        return palette.tag_to_index.get(item[2], 0)

    indices = [_idx(it) for it in items]
    min_idx = min(indices)
    max_idx = max(indices)

    def _page_dist(idx: int) -> int:
        lo_p = max(0, (idx - 20) // 5)
        hi_p = min(palette.last_page, idx // 5)
        if lo_p <= palette.current_page <= hi_p:
            return 0
        return min(abs(palette.current_page - lo_p), abs(palette.current_page - hi_p))

    d_min = _page_dist(min_idx)
    d_max = _page_dist(max_idx)
    if d_max < d_min:
        descending = True
    elif d_min < d_max:
        descending = False
    else:
        # Tie-breaker: compare distance from current visible window center
        cur_center = palette.current_page * 5 + 12
        descending = abs(cur_center - max_idx) < abs(cur_center - min_idx)

    return sorted(items, key=_idx, reverse=descending)


def apply_plan_stock_delta(
    palette: PaletteState,
    plan: SolvePlan,
    auto_synthesize: bool = True,
) -> None:
    """Update cached PaletteState stock counts locally after executing a plan."""
    if auto_synthesize:
        for batch in plan.craft_steps:
            for comp in (batch.comp1, batch.comp2):
                if comp in palette.stock_map:
                    palette.stock_map[comp] = max(0, palette.stock_map[comp] - batch.count)
                if palette.exact_counts.get(comp) is not None:
                    palette.exact_counts[comp] = max(0, int(palette.exact_counts[comp]) - batch.count)  # type: ignore[arg-type]
                if palette.stock_map.get(comp, 0) <= 0:
                    palette.in_stock_set.discard(comp)
            palette.stock_map[batch.result] = palette.stock_map.get(batch.result, 0) + batch.count
            if palette.exact_counts.get(batch.result) is not None:
                palette.exact_counts[batch.result] = int(palette.exact_counts[batch.result]) + batch.count  # type: ignore[arg-type]
            palette.in_stock_set.add(batch.result)
            palette.discovered_set.add(batch.result)

    for _q, _r, tag in plan.placements:
        if tag in palette.stock_map:
            palette.stock_map[tag] = max(0, palette.stock_map[tag] - 1)
        if palette.exact_counts.get(tag) is not None:
            palette.exact_counts[tag] = max(0, int(palette.exact_counts[tag]) - 1)  # type: ignore[arg-type]
        if palette.stock_map.get(tag, 0) <= 0:
            palette.in_stock_set.discard(tag)


def _bytes_mae(a: bytes, b: bytes) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    total = 0
    for i in range(n):
        d = a[i] - b[i]
        total += d if d >= 0 else -d
    return total / n


def _extract_col4_rgb_bytes(img: Image.Image, geom: TableGeometry) -> bytes:
    """Extract raw 16x80 RGB bytes of palette column 4 for pixel-verified shift detection."""
    ux = PALETTE_X + 4 * PALETTE_SLOT_SIZE
    uy = PALETTE_Y
    px0, py0 = geom.gui_to_client(ux, uy)
    px1, py1 = geom.gui_to_client(ux + PALETTE_SLOT_SIZE, uy + 5 * PALETTE_SLOT_SIZE)
    if px0 < 0.0 or py0 < 0.0 or px1 > img.width or py1 > img.height:
        patch = img.transform(
            (16, 80),
            Image.Transform.EXTENT,
            (px0, py0, px1, py1),
            resample=Image.Resampling.BILINEAR,
        ).convert("RGB")
    else:
        resample = Image.Resampling.BOX if ((px1 - px0) >= 16 and (py1 - py0) >= 80) else Image.Resampling.BILINEAR
        patch = img.resize((16, 80), resample=resample, box=(px0, py0, px1, py1)).convert("RGB")
    return patch.tobytes()


class ResearchAutomator:
    """Drives high-speed pagination scanning, synthesis, erasure, and hex placement on Minecraft's Research Table."""

    def __init__(
        self,
        hwnd: int,
        geom: TableGeometry,
        assets: AssetsManager,
        preset_name: str = DEFAULT_SPEED_PRESET,
        log_cb: Optional[LogCallback] = None,
    ):
        self.hwnd = hwnd
        self.geom = geom
        self.assets = assets
        self.preset = SPEED_PRESETS.get(preset_name, SPEED_PRESETS[DEFAULT_SPEED_PRESET])
        self.log = log_cb or (lambda _msg: None)

    def _gui_click(self, ux: float, uy: float, abort_ctrl: AbortController) -> None:
        sx, sy = self.geom.gui_to_screen(ux, uy)
        click_at(
            sx,
            sy,
            move_duration=self.preset.move_duration,
            pre_click_delay=self.preset.pre_down_delay,
            hold_duration=self.preset.click_hold,
            post_click_delay=self.preset.post_up_delay * 0.75,
            abort_ctrl=abort_ctrl,
            humanize=self.preset.humanize,
        )

    def _gui_move_to(self, ux: float, uy: float, abort_ctrl: AbortController) -> None:
        sx, sy = self.geom.gui_to_screen(ux, uy)
        move_smooth(
            sx,
            sy,
            duration=self.preset.move_duration,
            abort_ctrl=abort_ctrl,
            humanize=self.preset.humanize,
        )
        abort_ctrl.sleep(self.preset.pre_down_delay)

    def _gui_click_stationary(
        self,
        abort_ctrl: AbortController,
        post_delay: Optional[float] = None,
    ) -> None:
        click_stationary(
            hold_duration=self.preset.click_hold,
            post_click_delay=self.preset.post_up_delay * 0.75 if post_delay is None else post_delay,
            abort_ctrl=abort_ctrl,
        )

    def _gui_drag(
        self,
        u1x: float,
        u1y: float,
        u2x: float,
        u2y: float,
        abort_ctrl: AbortController,
        down_hold_delay: Optional[float] = None,
        pre_up_delay: Optional[float] = None,
    ) -> None:
        x1, y1 = self.geom.gui_to_screen(u1x, u1y)
        x2, y2 = self.geom.gui_to_screen(u2x, u2y)
        drag_and_drop(
            x1,
            y1,
            x2,
            y2,
            move_duration=self.preset.move_duration,
            drag_duration=self.preset.drag_duration,
            pre_down_delay=self.preset.pre_down_delay,
            down_hold_delay=self.preset.down_hold_delay if down_hold_delay is None else down_hold_delay,
            pre_up_delay=self.preset.pre_up_delay if pre_up_delay is None else pre_up_delay,
            post_up_delay=self.preset.post_up_delay,
            abort_ctrl=abort_ctrl,
            humanize=self.preset.humanize,
        )

    def move_to_safe_idle(self, abort_ctrl: AbortController) -> None:
        sx, sy = self.geom.gui_to_screen(*SAFE_IDLE_GUI_POS)
        move_smooth(
            sx,
            sy,
            duration=self.preset.move_duration,
            abort_ctrl=abort_ctrl,
            humanize=self.preset.humanize,
        )
        abort_ctrl.sleep(0.015 if self.preset.move_duration == 0.0 else 0.03, check_mouse_jerk=False)

    _move_to_safe_idle = move_to_safe_idle

    @staticmethod
    def _sort_placements_for_palette_sweep(
        placements: Sequence[Tuple[int, int, str]],
        palette: PaletteState,
    ) -> List[Tuple[int, int, str]]:
        return sort_placements_for_palette_sweep(placements, palette)

    # -------------------------------------------------------------------------
    # Instant Session Palette Cache Verification (<25ms)
    # -------------------------------------------------------------------------

    def verify_cached_palette(
        self,
        cached: PaletteState,
        abort_ctrl: AbortController,
    ) -> Optional[PaletteState]:
        """
        Verify whether a cached session PaletteState still matches the live Minecraft palette
        with a single cropped capture and 5-slot column-0 check (<25ms).
        Updates `cached.current_page` if the player scrolled manually.
        Returns `cached` if verified consistent, else None (triggering fresh fast full scan).
        """
        if not cached or not cached.ordered_tags:
            return None

        with HighPrecisionTimer():
            abort_ctrl.check(check_mouse_jerk=False)
            crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
            col0_scan = scan_palette_page(
                crop_img,
                sub_geom,
                self.assets,
                cols_to_scan=(0,),
                check_select_slots=False,
            )

        obs_col0 = [s for s in col0_scan.slots[:5] if not s.empty]
        if not obs_col0:
            return None

        # Check cached.current_page first, then all possible pages 0..last_page
        pages_to_try = [cached.current_page] + [
            p for p in range(cached.last_page + 1) if p != cached.current_page
        ]

        matched_page: Optional[int] = None
        for p in pages_to_try:
            exp_left = p > 0
            exp_right = p < cached.last_page
            if col0_scan.can_page_left != exp_left or col0_scan.can_page_right != exp_right:
                continue
            exp_tags = cached.ordered_tags[p * 5: p * 5 + 5]
            if len(exp_tags) != len(obs_col0):
                continue
            ok = True
            for slot, exp_tag in zip(obs_col0, exp_tags):
                if exp_tag.startswith("_unknown"):
                    continue
                cand_top3 = [c[0] for c in slot.candidates[:3]]
                if slot.aspect_tag != exp_tag and exp_tag not in cand_top3:
                    ok = False
                    break
                # Check stock presence mismatch on visible slots
                exp_in_stock = exp_tag in cached.in_stock_set
                if slot.in_stock != exp_in_stock:
                    ok = False
                    break
            if ok:
                matched_page = p
                break

        if matched_page is None:
            return None

        cached.current_page = matched_page
        # Refresh exact OCR stock counts for verified column-0 slots
        for slot, exp_tag in zip(obs_col0, cached.ordered_tags[matched_page * 5: matched_page * 5 + 5]):
            if exp_tag.startswith("_unknown"):
                continue
            if slot.stock_count is not None:
                cached.exact_counts[exp_tag] = slot.stock_count
                cached.stock_map[exp_tag] = slot.stock_count
                if slot.stock_count > 0:
                    cached.in_stock_set.add(exp_tag)
                else:
                    cached.in_stock_set.discard(exp_tag)
        return cached

    # -------------------------------------------------------------------------
    # Pixel-Verified Live Palette Pagination Scan (Fast Rewind + Column-4 MAE)
    # -------------------------------------------------------------------------

    def _is_arrow_visible_fast(self, side: str) -> bool:
        """Capture ONLY the tiny 24x8 arrow subrect (<1ms) instead of full screen."""
        ux, uy, ux1, uy1 = LEFT_ARROW_RECT if side == "left" else RIGHT_ARROW_RECT
        patch = capture_gui_subrect(self.hwnd, self.geom, ux, uy, ux1 - ux, uy1 - uy)
        return detect_arrow_from_patch(patch, self.assets, side)

    def _is_left_arrow_visible_fast(self) -> bool:
        return self._is_arrow_visible_fast("left")

    def _capture_col4_bytes_fast(self) -> bytes:
        """Capture ONLY palette column 4 (16x80 GUI subrect, <1ms) as raw 16x80 RGB bytes."""
        patch = capture_gui_subrect(
            self.hwnd,
            self.geom,
            PALETTE_X + 4 * PALETTE_SLOT_SIZE,
            PALETTE_Y,
            PALETTE_SLOT_SIZE,
            5 * PALETTE_SLOT_SIZE,
        )
        return patch.resize((16, 80), Image.Resampling.BILINEAR).convert("RGB").tobytes()

    def _step_page_verified(
        self,
        direction: int,
        abort_ctrl: AbortController,
        already_on_arrow: bool = False,
        max_retries: int = 3,
    ) -> bool:
        """
        Click left (-1) or right (+1) pagination arrow and verify via raw column-4 pixel MAE (>3.5)
        that Minecraft actually shifted the palette. Retries up to `max_retries` times on dropped clicks,
        and waits 25ms before re-clicking to avoid double-stepping on 1-frame render lag!
        """
        side = "right" if direction > 0 else "left"
        arrow_center = RIGHT_ARROW_CENTER if direction > 0 else LEFT_ARROW_CENTER
        if not self._is_arrow_visible_fast(side):
            return False

        before_bytes = self._capture_col4_bytes_fast()
        if not already_on_arrow:
            self._gui_move_to(*arrow_center, abort_ctrl=abort_ctrl)

        for attempt in range(max_retries):
            wait_s = self.preset.page_wait * (1.0 + 0.35 * attempt)
            self._gui_click_stationary(abort_ctrl, post_delay=wait_s)
            after_bytes = self._capture_col4_bytes_fast()
            if _bytes_mae(before_bytes, after_bytes) > 3.5:
                return True
            # Brief frame-lag settle check BEFORE re-clicking (prevents double-step overshoot at 30 FPS)
            abort_ctrl.sleep(0.025)
            after_bytes = self._capture_col4_bytes_fast()
            if _bytes_mae(before_bytes, after_bytes) > 3.5:
                return True
            if not self._is_arrow_visible_fast(side):
                # Arrow vanished -> check one last time if pixels shifted on boundary click
                after_bytes = self._capture_col4_bytes_fast()
                return _bytes_mae(before_bytes, after_bytes) > 3.5

        return False

    def scan_full_palette(self, abort_ctrl: AbortController) -> PaletteState:
        """
        Reset palette to page 0 (verified arrow-disappearance rewind) and step column-by-column
        to lastPage using cropped BitBlt + raw column-4 pixel MAE shift verification (>3.5).
        NEVER increments `current_page` unless column-4 pixels actually shifted!
        """
        if not bring_to_front(self.hwnd):
            raise AutomationAborted("无法将 Minecraft 窗口置顶，已中止翻页扫描")

        with HighPrecisionTimer():
            abort_ctrl.check(check_mouse_jerk=False)
            self.move_to_safe_idle(abort_ctrl)

            # 1. Verified Fast Rewind to page 0 (until left arrow disappears)
            if self._is_left_arrow_visible_fast():
                self._gui_move_to(*LEFT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                rewind_steps = 0
                stalled_streak = 0
                while rewind_steps < 60 and self._is_left_arrow_visible_fast():
                    before_b = self._capture_col4_bytes_fast()
                    self._gui_click_stationary(abort_ctrl, post_delay=self.preset.page_wait)
                    rewind_steps += 1
                    if not self._is_left_arrow_visible_fast():
                        break
                    after_b = self._capture_col4_bytes_fast()
                    if _bytes_mae(before_b, after_b) <= 3.5:
                        abort_ctrl.sleep(0.025)
                        if not self._is_left_arrow_visible_fast():
                            break
                        after_b = self._capture_col4_bytes_fast()
                        if _bytes_mae(before_b, after_b) <= 3.5:
                            stalled_streak += 1
                            if stalled_streak >= 3:
                                break
                        else:
                            stalled_streak = 0
                    else:
                        stalled_streak = 0
                self.move_to_safe_idle(abort_ctrl)

            # 2. Page 0: cropped table capture, scan all 5 columns (25 slots)
            crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
            page_scan = scan_palette_page(
                crop_img,
                sub_geom,
                self.assets,
                cols_to_scan=(0, 1, 2, 3, 4),
                check_select_slots=False,
            )

            collected: List[PaletteSlotScan] = [s for s in page_scan.slots if not s.empty]
            current_page = 0
            prev_col4_bytes = _extract_col4_rgb_bytes(crop_img, sub_geom)

            # 3. Pixel-Verified Incremental Step-Right: ONLY scan column 4 after raw pixel MAE > 3.5!
            if page_scan.can_page_right:
                self._gui_move_to(*RIGHT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                while page_scan.can_page_right and current_page < 60:
                    shifted = False
                    new_col4_bytes = prev_col4_bytes
                    for attempt in range(3):
                        wait_s = self.preset.page_wait * (1.0 + 0.35 * attempt)
                        self._gui_click_stationary(abort_ctrl, post_delay=wait_s)
                        crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
                        new_col4_bytes = _extract_col4_rgb_bytes(crop_img, sub_geom)
                        if _bytes_mae(prev_col4_bytes, new_col4_bytes) > 3.5:
                            shifted = True
                            break
                        # Brief settle before re-clicking to handle 1-frame render lag cleanly
                        abort_ctrl.sleep(0.025)
                        crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
                        new_col4_bytes = _extract_col4_rgb_bytes(crop_img, sub_geom)
                        if _bytes_mae(prev_col4_bytes, new_col4_bytes) > 3.5:
                            shifted = True
                            break
                        if not self._is_arrow_visible_fast("right"):
                            break

                    if not shifted:
                        break

                    next_scan = scan_palette_page(
                        crop_img,
                        sub_geom,
                        self.assets,
                        cols_to_scan=(4,),
                        check_select_slots=False,
                    )
                    current_page += 1
                    for s in next_scan.slots[20:25]:
                        if not s.empty:
                            collected.append(s)
                    prev_col4_bytes = new_col4_bytes
                    page_scan = next_scan

        state = build_palette_state_from_slots(
            collected,
            current_page=current_page,
            last_page=current_page,
        )
        unk_cnt = sum(1 for t in state.ordered_tags if t.startswith("_unknown"))
        self.log(
            f"要素盘扫描完成：共 {len(state.discovered_set)} 种已发现要素"
            f"（有库存 {len(state.in_stock_set)} 种，共 {state.last_page + 1} 页位）"
        )
        if unk_cnt >= 3:
            if len(self.assets.templates) <= 48:
                self.log(
                    f"提示：检测到 {unk_cnt} 个未知要素槽位（很可能是附属模组要素）！请在「工作台」点击「扫描 Mod」选择 .minecraft/mods 目录"
                )
            else:
                self.log(
                    f"提示：检测到 {unk_cnt} 个未知要素槽位，请确认研究台界面未被遮挡或鼠标悬浮提示框覆盖；如有新增 Mod 可重新点击「扫描 Mod」"
                )
        return state

    # -------------------------------------------------------------------------
    # Closed-Loop Self-Correcting Pagination Navigation
    # -------------------------------------------------------------------------

    def _scan_visible_page_for_tag(
        self,
        target_tag: str,
        palette: PaletteState,
    ) -> Tuple[Optional[PaletteSlotScan], List[str], bool, bool]:
        """
        Scan the live visible 5x5 palette page (~15ms), run Soft-Viterbi to isolate unknown addon slots,
        sync `palette.current_page` / `palette.tag_to_index` when anchors match, and return:
          (matching_slot_or_None, confirmed_sorted_tags, can_page_left, can_page_right).
        """
        crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
        pscan = scan_palette_page(
            crop_img,
            sub_geom,
            self.assets,
            cols_to_scan=(0, 1, 2, 3, 4),
            check_select_slots=False,
        )
        refined = refine_palette_sequence_alphabetical(list(pscan.slots))

        confirmed_slots: List[PaletteSlotScan] = [
            s
            for s in refined
            if not s.empty and s.aspect_tag and not s.aspect_tag.startswith("_unknown")
        ]
        confirmed_tags = [str(s.aspect_tag) for s in confirmed_slots]

        # Re-synchronize palette.current_page via majority vote of known anchor indices
        page_votes: Dict[int, int] = {}
        for s in confirmed_slots:
            t = str(s.aspect_tag)
            if t in palette.tag_to_index:
                diff = palette.tag_to_index[t] - s.slot_index_in_page
                if diff >= 0 and diff % 5 == 0:
                    inferred_p = diff // 5
                    page_votes[inferred_p] = page_votes.get(inferred_p, 0) + 1
        if page_votes:
            best_p = max(page_votes.items(), key=lambda kv: kv[1])[0]
            palette.current_page = max(0, best_p)
            if best_p > palette.last_page:
                palette.last_page = best_p

        matched_slot: Optional[PaletteSlotScan] = None
        for s in confirmed_slots:
            if s.aspect_tag == target_tag:
                matched_slot = s
                palette.tag_to_index[target_tag] = palette.current_page * 5 + s.slot_index_in_page
                palette.discovered_set.add(target_tag)
                if s.in_stock:
                    palette.in_stock_set.add(target_tag)
                break

        return matched_slot, confirmed_tags, pscan.can_page_left, pscan.can_page_right

    def scroll_to_aspect_gui_center(
        self,
        tag: str,
        palette: PaletteState,
        abort_ctrl: AbortController,
        verify_live: bool = True,
        require_in_stock: bool = False,
    ) -> Tuple[float, float]:
        """
        Navigate palette to display `tag` and return its EXACT live `(ux, uy)` GUI center.
        When `verify_live=True` (default):
        1. Fast path (~1-2ms): captures ONLY the predicted 16x16 target slot and verifies `tag`
           via `verify_palette_slot`.
        2. Closed-loop recovery: if the target slot does NOT match (dropped click / page drift),
           scans the visible 5x5 page and steps left/right 1 pixel-verified column at a time
           using alphabetical order until `tag` is visually confirmed in its exact `(col, row)` slot!
        3. NEVER silently returns coordinates for a wrong aspect or 0-stock slot when `require_in_stock=True`.
        """
        if not verify_live:
            if tag not in palette.tag_to_index:
                raise RuntimeError(f"要素盘中未找到要素 '{tag}'（可能尚未解锁或未识别）")
            idx = palette.tag_to_index[tag]
            min_page = max(0, (idx - 20) // 5)
            max_page = min(palette.last_page, idx // 5)
            if palette.current_page < min_page:
                steps = min_page - palette.current_page
                self._gui_move_to(*RIGHT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                for _ in range(steps):
                    self._gui_click_stationary(abort_ctrl, post_delay=self.preset.page_wait)
                palette.current_page = min_page
            elif palette.current_page > max_page:
                steps = palette.current_page - max_page
                self._gui_move_to(*LEFT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                for _ in range(steps):
                    self._gui_click_stationary(abort_ctrl, post_delay=self.preset.page_wait)
                palette.current_page = max_page
            local_idx = idx - palette.current_page * 5
            if local_idx < 0 or local_idx >= 25:
                raise RuntimeError(f"分页计算越界: tag={tag}, idx={idx}, page={palette.current_page}")
            col, row = local_idx // 5, local_idx % 5
            return (PALETTE_X + col * PALETTE_SLOT_SIZE + 8.0, PALETTE_Y + row * PALETTE_SLOT_SIZE + 8.0)

        # ---- Fast predicted navigation + 16x16 single-slot live verification (~1-2ms) ----
        scrolled = False
        best_seen: Optional[str] = None
        if tag in palette.tag_to_index:
            idx = palette.tag_to_index[tag]
            min_page = max(0, (idx - 20) // 5)
            max_page = min(palette.last_page, idx // 5)

            if palette.current_page < min_page:
                steps = min_page - palette.current_page
                self._gui_move_to(*RIGHT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                for _ in range(steps):
                    self._gui_click_stationary(abort_ctrl, post_delay=self.preset.page_wait)
                palette.current_page = min_page
                scrolled = True
            elif palette.current_page > max_page:
                steps = palette.current_page - max_page
                self._gui_move_to(*LEFT_ARROW_CENTER, abort_ctrl=abort_ctrl)
                for _ in range(steps):
                    self._gui_click_stationary(abort_ctrl, post_delay=self.preset.page_wait)
                palette.current_page = max_page
                scrolled = True

            local_idx = idx - palette.current_page * 5
            if 0 <= local_idx < 25:
                col, row = local_idx // 5, local_idx % 5
                slot_ux = PALETTE_X + col * PALETTE_SLOT_SIZE
                slot_uy = PALETTE_Y + row * PALETTE_SLOT_SIZE
                slot_img = capture_gui_subrect(
                    self.hwnd, self.geom, slot_ux, slot_uy, PALETTE_SLOT_SIZE, PALETTE_SLOT_SIZE
                )
                matches, best_seen, in_stock, _nd = verify_palette_slot(
                    slot_img, col, row, tag, self.geom, self.assets
                )
                if not matches and scrolled:
                    # Wait 1 frame for render settle before declaring drift
                    abort_ctrl.sleep(0.030)
                    slot_img = capture_gui_subrect(
                        self.hwnd, self.geom, slot_ux, slot_uy, PALETTE_SLOT_SIZE, PALETTE_SLOT_SIZE
                    )
                    matches, best_seen, in_stock, _nd = verify_palette_slot(
                        slot_img, col, row, tag, self.geom, self.assets
                    )

                if matches:
                    if require_in_stock and not in_stock:
                        # Poll briefly for multiplayer server PacketAspectPool sync after Combine (0ms if already synced)
                        synced_in_stock = False
                        for _poll in range(4):
                            abort_ctrl.sleep(0.065)
                            slot_img = capture_gui_subrect(
                                self.hwnd, self.geom, slot_ux, slot_uy, PALETTE_SLOT_SIZE, PALETTE_SLOT_SIZE
                            )
                            matches2, _b2, in_stock2, _nd2 = verify_palette_slot(
                                slot_img, col, row, tag, self.geom, self.assets
                            )
                            if matches2 and in_stock2:
                                synced_in_stock = True
                                break
                        if synced_in_stock:
                            return (slot_ux + 8.0, slot_uy + 8.0)
                        raise RuntimeError(f"要素 '{tag}' 当前库存为 0，无法拖拽（实时校验已阻止误操作）")
                    return (slot_ux + 8.0, slot_uy + 8.0)

        # ---- Closed-loop live page scan & alphabetical step-by-step recovery ----
        self.log(
            f"要素盘实时校正：目标 '{tag}' 未在预期槽位（当前见 '{best_seen or '空/未知'}'），正在实时定位..."
        )
        max_steps = max(palette.last_page + 4, 20)
        last_dir = 0
        for step in range(max_steps + 1):
            abort_ctrl.check(check_mouse_jerk=False)
            matched_slot, vis_tags, can_left, can_right = self._scan_visible_page_for_tag(tag, palette)
            if matched_slot is not None:
                ux = PALETTE_X + matched_slot.col * PALETTE_SLOT_SIZE + 8.0
                uy = PALETTE_Y + matched_slot.row * PALETTE_SLOT_SIZE + 8.0
                if require_in_stock and not matched_slot.in_stock:
                    synced_in_stock = False
                    for _poll in range(4):
                        abort_ctrl.sleep(0.065)
                        slot_img = capture_gui_subrect(
                            self.hwnd,
                            self.geom,
                            PALETTE_X + matched_slot.col * PALETTE_SLOT_SIZE,
                            PALETTE_Y + matched_slot.row * PALETTE_SLOT_SIZE,
                            PALETTE_SLOT_SIZE,
                            PALETTE_SLOT_SIZE,
                        )
                        m2, _b2, st2, _nd2 = verify_palette_slot(
                            slot_img, matched_slot.col, matched_slot.row, tag, self.geom, self.assets
                        )
                        if m2 and st2:
                            synced_in_stock = True
                            break
                    if not synced_in_stock:
                        raise RuntimeError(f"要素 '{tag}' 当前库存为 0，无法拖拽（实时校验已阻止误操作）")
                return (ux, uy)

            # Decide search direction strictly by alphabetical ordering of confirmed visible tags
            want_dir = 0
            if vis_tags:
                if tag < vis_tags[0]:
                    want_dir = -1
                elif tag > vis_tags[-1]:
                    want_dir = 1
                else:
                    raise RuntimeError(
                        f"实时校验失败：要素 '{tag}' 应位于当前页 '{vis_tags[0]}..{vis_tags[-1]}' 之间但不存在"
                        "（可能尚未解锁）"
                    )
            else:
                # Rare: entire visible 5x5 page consists of unloaded addon slots -> keep sweeping
                if last_dir != 0 and ((last_dir > 0 and can_right) or (last_dir < 0 and can_left)):
                    want_dir = last_dir
                elif can_left:
                    want_dir = -1
                elif can_right:
                    want_dir = 1

            if want_dir == -1 and not can_left:
                break
            if want_dir == 1 and not can_right:
                break
            if want_dir == 0:
                break

            shifted = self._step_page_verified(
                want_dir,
                abort_ctrl=abort_ctrl,
                already_on_arrow=(step > 0 and want_dir == last_dir),
            )
            last_dir = want_dir
            if not shifted:
                break
            palette.current_page = max(0, palette.current_page + want_dir)
            if palette.current_page > palette.last_page:
                palette.last_page = palette.current_page

        raise RuntimeError(f"实时校验未能在要素盘中找到要素 '{tag}'（可能尚未解锁或要素库未加载），已安全中止")

    # -------------------------------------------------------------------------
    # Execution Phases: Closed-Loop Synthesis -> Erasure -> Verified Placement
    # -------------------------------------------------------------------------

    def execute_synthesis(
        self,
        craft_steps: List[CraftBatch],
        palette: PaletteState,
        abort_ctrl: AbortController,
    ) -> PaletteState:
        """
        Execute a standalone list of CraftBatch synthesis steps (works with or without a research note).
        Updates and returns `palette` with exact stock deltas / live rescans for newly unlocked aspects.
        """
        if not craft_steps:
            return palette

        if not bring_to_front(self.hwnd):
            raise AutomationAborted("无法聚焦 Minecraft 窗口，已中止自动合成")

        with HighPrecisionTimer():
            abort_ctrl.check(check_mouse_jerk=False)
            try:
                palette = self._execute_synthesis(craft_steps, palette, abort_ctrl)
                self.move_to_safe_idle(abort_ctrl)
                self.log("定向合成执行完毕！")
                return palette
            finally:
                mouse_release_if_pressed()
                abort_ctrl.clear_expected_pos()

    def execute_plan(
        self,
        plan: SolvePlan,
        palette: PaletteState,
        abort_ctrl: AbortController,
        auto_synthesize: bool = True,
    ) -> PaletteState:
        """Execute complete SolvePlan with closed-loop slot/hex verification & full abort protection."""
        if not plan.success:
            raise RuntimeError(plan.message)

        if not bring_to_front(self.hwnd):
            raise AutomationAborted("无法聚焦 Minecraft 窗口，已中止自动执行")

        with HighPrecisionTimer():
            abort_ctrl.check(check_mouse_jerk=False)
            try:
                # Phase 1: Closed-loop compound aspect synthesis
                if auto_synthesize and plan.craft_steps:
                    palette = self._execute_synthesis(plan.craft_steps, palette, abort_ctrl)

                # Phase 2: Erase conflicting type=2 hexes
                if plan.erasures:
                    self._execute_erasures(plan.erasures, abort_ctrl)

                # Phase 3: Verified single-sweep monotonic drag-and-drop placement
                if plan.placements:
                    self._execute_placements(plan.placements, palette, abort_ctrl)

                # Phase 1 already applied synthesis deltas (or live-rescanned newly discovered aspects);
                # apply only placement stock deltas here to avoid double-counting crafts.
                apply_plan_stock_delta(palette, plan, auto_synthesize=False)
                self.move_to_safe_idle(abort_ctrl)
                self.log("自动解题执行完毕！")
                return palette
            finally:
                mouse_release_if_pressed()
                abort_ctrl.clear_expected_pos()

    def _park_cursor_on_combine(self, abort_ctrl: AbortController, settle_s: float = 0.032) -> None:
        """
        Warp/move cursor off `select1`/`select2` onto `COMBINE_BTN_CENTER = (51, 147)`.
        CRITICAL: `GuiResearchTable.drawAspectText` renders a purple custom tooltip directly over
        `select1`/`select2` whenever the cursor hovers inside them; parking on the Combine button
        clears the tooltip (zero hover text there) AND pre-positions the cursor for Combine clicks!
        """
        sx_btn, sy_btn = self.geom.gui_to_screen(*COMBINE_BTN_CENTER)
        move_smooth(
            sx_btn,
            sy_btn,
            duration=0.0 if self.preset.move_duration == 0.0 else min(0.025, self.preset.move_duration),
            abort_ctrl=abort_ctrl,
            humanize=False,
        )
        if settle_s > 0.0:
            abort_ctrl.sleep(settle_s)

    def _check_select_slot(self, tag: str, select_idx: int) -> Tuple[bool, bool]:
        """Capture `SELECT1_DRAW_RECT` or `SELECT2_DRAW_RECT` and return `(is_occupied, matches_tag)`."""
        ux_r, uy_r, ux1_r, uy1_r = SELECT1_DRAW_RECT if select_idx == 1 else SELECT2_DRAW_RECT
        slot_img = capture_gui_subrect(self.hwnd, self.geom, ux_r, uy_r, ux1_r - ux_r, uy1_r - uy_r)
        return verify_select_slot(slot_img, tag, self.geom, self.assets, slot_index=select_idx)

    def _drag_and_verify_select_slot(
        self,
        tag: str,
        select_idx: int,
        palette: PaletteState,
        abort_ctrl: AbortController,
        max_attempts: int = 3,
    ) -> None:
        """
        Visually locate `tag` (verifying in_stock=True), drag it into synthesis slot 1 or 2,
        immediately move cursor OFF the slot to `COMBINE_BTN_CENTER` (clearing the purple hover tooltip!),
        wait 32ms, and visually confirm the select socket actually received `tag` before proceeding.
        Clears stale mismatched aspects via `SELECT1_CLEAR_CENTER`/`SELECT2_CLEAR_CENTER` on retry and
        adaptively increases `down_hold_delay` by +20ms!
        """
        drop_center = SELECT1_DROP_CENTER if select_idx == 1 else SELECT2_DROP_CENTER
        clear_center = SELECT1_CLEAR_CENTER if select_idx == 1 else SELECT2_CLEAR_CENTER

        for attempt in range(max_attempts):
            u_src_x, u_src_y = self.scroll_to_aspect_gui_center(
                tag,
                palette,
                abort_ctrl,
                verify_live=True,
                require_in_stock=True,
            )
            hold = self.preset.down_hold_delay + attempt * 0.020
            pre_up = self.preset.pre_up_delay + attempt * 0.010
            self._gui_drag(
                u_src_x,
                u_src_y,
                *drop_center,
                abort_ctrl=abort_ctrl,
                down_hold_delay=hold,
                pre_up_delay=pre_up,
            )
            # CRITICAL: Move cursor off select1/select2 BEFORE BitBlt capture so purple tooltip clears!
            self._park_cursor_on_combine(abort_ctrl, settle_s=0.032)
            is_occ, matches = self._check_select_slot(tag, select_idx)
            if is_occ and matches:
                return
            # Allow 1 extra frame settle before retrying drag
            abort_ctrl.sleep(0.030)
            is_occ, matches = self._check_select_slot(tag, select_idx)
            if is_occ and matches:
                return
            if attempt + 1 < max_attempts:
                if is_occ and not matches:
                    self.log(
                        f"合成槽位 {select_idx} 存在残留不同要素，点击清空槽位后重试 ({attempt + 2}/{max_attempts})..."
                    )
                    self._gui_click(*clear_center, abort_ctrl=abort_ctrl)
                    self._park_cursor_on_combine(abort_ctrl, settle_s=0.032)
                else:
                    self.log(
                        f"合成槽位 {select_idx} 未确认放入 '{tag}'（占用={is_occ}），加重按住时间重试 ({attempt + 2}/{max_attempts})..."
                    )

        raise RuntimeError(f"合成槽位 {select_idx} 连续 {max_attempts} 次未能确认放入要素 '{tag}'，已中止合成以防误操作")

    def _execute_synthesis(
        self,
        craft_steps: List[CraftBatch],
        palette: PaletteState,
        abort_ctrl: AbortController,
    ) -> PaletteState:
        # Guarantee post-Combine delay strictly clears TC4's 200ms `butcount2` global click lock!
        combine_wait = max(0.245, self.preset.combine_cooldown)
        for i, batch in enumerate(craft_steps, 1):
            if batch.comp1 not in palette.tag_to_index or batch.comp2 not in palette.tag_to_index:
                self.log("检测到新解锁中间要素，刷新要素盘索引...")
                palette = self.scan_full_palette(abort_ctrl)

            cn1 = self.assets.aspects[batch.comp1].short_cn if batch.comp1 in self.assets.aspects else batch.comp1
            cn2 = self.assets.aspects[batch.comp2].short_cn if batch.comp2 in self.assets.aspects else batch.comp2
            cnr = self.assets.aspects[batch.result].short_cn if batch.result in self.assets.aspects else batch.result
            self.log(f"[合成 {i}/{len(craft_steps)}] {cn1} + {cn2} → {cnr} ×{batch.count}")

            self._drag_and_verify_select_slot(batch.comp1, 1, palette, abort_ctrl)
            self._drag_and_verify_select_slot(batch.comp2, 2, palette, abort_ctrl)

            # Verify BOTH select1 and select2 are ready right before clicking Combine
            # (cursor is already parked on COMBINE_BTN_CENTER with zero tooltip!).
            s1_occ, s1_ok = self._check_select_slot(batch.comp1, 1)
            if not (s1_occ and s1_ok):
                self._drag_and_verify_select_slot(batch.comp1, 1, palette, abort_ctrl)
            s2_occ, s2_ok = self._check_select_slot(batch.comp2, 2)
            if not (s2_occ and s2_ok):
                self._drag_and_verify_select_slot(batch.comp2, 2, palette, abort_ctrl)

            # Move to Combine button ONCE and click stationary.
            # CRITICAL: Wait >= combine_cooldown (>=245ms) AFTER EVERY SINGLE CLICK INCLUDING THE LAST ONE
            # so TC4's 200ms global `butcount2` lock NEVER swallows the following pagination clicks,
            # plus +60ms on the final click for server PacketAspectPool sync!
            self._gui_move_to(*COMBINE_BTN_CENTER, abort_ctrl=abort_ctrl)
            for c_idx in range(batch.count):
                wait_after = combine_wait if (c_idx + 1 < batch.count) else (combine_wait + 0.060)
                self._gui_click_stationary(abort_ctrl, post_delay=wait_after)
                if batch.count >= 12 and (c_idx + 1) % 10 == 0 and (c_idx + 1) < batch.count:
                    self.log(f"  合成进度: {cnr} {c_idx + 1}/{batch.count}")
                # For multi-craft batches, quickly verify (<2ms, cursor stays stationary on Combine!)
                # that select1/select2 did not clear prematurely before the next click.
                if c_idx + 1 < batch.count:
                    k1_occ, k1_ok = self._check_select_slot(batch.comp1, 1)
                    k2_occ, k2_ok = self._check_select_slot(batch.comp2, 2)
                    refilled = False
                    if not (k1_occ and k1_ok):
                        self._drag_and_verify_select_slot(batch.comp1, 1, palette, abort_ctrl)
                        refilled = True
                    if not (k2_occ and k2_ok):
                        self._drag_and_verify_select_slot(batch.comp2, 2, palette, abort_ctrl)
                        refilled = True
                    if refilled:
                        self._gui_move_to(*COMBINE_BTN_CENTER, abort_ctrl=abort_ctrl)

            # Update local palette stock for consumed ingredients & synthesized result
            for comp in (batch.comp1, batch.comp2):
                if comp in palette.stock_map:
                    palette.stock_map[comp] = max(0, palette.stock_map[comp] - batch.count)
                if palette.exact_counts.get(comp) is not None:
                    palette.exact_counts[comp] = max(0, int(palette.exact_counts[comp]) - batch.count)  # type: ignore[arg-type]
                if palette.stock_map.get(comp, 0) <= 0:
                    palette.in_stock_set.discard(comp)

            palette.in_stock_set.add(batch.result)
            palette.discovered_set.add(batch.result)
            if batch.result in palette.tag_to_index:
                palette.stock_map[batch.result] = palette.stock_map.get(batch.result, 0) + batch.count
                if palette.exact_counts.get(batch.result) is not None:
                    palette.exact_counts[batch.result] = int(palette.exact_counts[batch.result]) + batch.count  # type: ignore[arg-type]
            else:
                # Newly discovered aspect inserted into sorted palette shifts indices;
                # rescan immediately before any subsequent batch or placement needing it!
                self.log(f"新复合要素 '{cnr}' ({batch.result}) 首次解锁，立即重新同步要素盘索引...")
                palette = self.scan_full_palette(abort_ctrl)

        return palette

    def _execute_erasures(self, erasures: List[HexCoord], abort_ctrl: AbortController) -> None:
        self.log(f"正在清除 {len(erasures)} 个冲突的已放置要素格...")
        erase_wait = 0.030 if self.preset.move_duration == 0.0 else 0.050
        for q, r in erasures:
            hx, hy = hex_to_gui_center(q, r)
            self._gui_click(hx, hy, abort_ctrl=abort_ctrl)
            abort_ctrl.sleep(erase_wait)

    def _execute_placements(
        self,
        placements: List[Tuple[int, int, str]],
        palette: PaletteState,
        abort_ctrl: AbortController,
    ) -> None:
        # Sort monotonically by palette index so scrolling is at most 1 single sweep!
        ordered = self._sort_placements_for_palette_sweep(placements, palette)
        target_map: Dict[HexCoord, str] = {(q, r): tag for (q, r, tag) in ordered}
        total = len(ordered)

        for i, (q, r, tag) in enumerate(ordered, 1):
            cn = self.assets.aspects[tag].short_cn if tag in self.assets.aspects else tag
            self.log(f"[放置 {i}/{total}] {cn} ({tag}) → ({q}, {r})")
            sx, sy = self.scroll_to_aspect_gui_center(
                tag, palette, abort_ctrl, verify_live=True, require_in_stock=True
            )
            hx, hy = hex_to_gui_center(q, r)
            self._gui_drag(sx, sy, hx, hy, abort_ctrl=abort_ctrl)

        # Closed-loop post-placement verification: 1 fast cropped table capture (~10ms)
        # checks if any target hex is still empty (dropped frame) and re-drags ONLY missed hexes (up to 2 rounds).
        for retry_round in range(1, 3):
            self.move_to_safe_idle(abort_ctrl)
            abort_ctrl.sleep(0.045)
            crop_img, sub_geom = capture_table_region(self.hwnd, self.geom)
            missed = check_board_hexes_empty(crop_img, sub_geom, list(target_map.keys()), self.assets)
            if not missed:
                break
            self.log(f"检测到 {len(missed)} 个格子未成功放置，自动补放（第 {retry_round}/2 轮）...")
            retry_items = self._sort_placements_for_palette_sweep(
                [(q, r, target_map[(q, r)]) for (q, r) in missed],
                palette,
            )
            hold = self.preset.down_hold_delay + retry_round * 0.020
            pre_up = self.preset.pre_up_delay + retry_round * 0.012
            for q, r, tag in retry_items:
                cn = self.assets.aspects[tag].short_cn if tag in self.assets.aspects else tag
                self.log(f"[补放] {cn} ({tag}) → ({q}, {r})")
                sx, sy = self.scroll_to_aspect_gui_center(
                    tag, palette, abort_ctrl, verify_live=True, require_in_stock=True
                )
                hx, hy = hex_to_gui_center(q, r)
                self._gui_drag(
                    sx,
                    sy,
                    hx,
                    hy,
                    abort_ctrl=abort_ctrl,
                    down_hold_delay=hold,
                    pre_up_delay=pre_up,
                )
