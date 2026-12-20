"""
solver.py - Universal Dual-Engine Thaumcraft 4 Research Solver & Topological Synthesis Planner.

Clean Python port and enhancement of AspectGraph + UniversalResearchSolver:
- Dynamic AspectGraph supporting all 48 vanilla aspects plus arbitrary addon mod aspects.
- O(1) all-pairs BFS aspect distance matrix, strict topological tiers, cycle-safe atomic synthesis planner.
- Dual-engine solver:
  1. Adaptive A* Steiner Tree Solver (preferring owned=0.8, craftable=1.0, unowned=1.4, reuse-placed=0.2).
  2. Bidirectional Hex-Aspect Co-Search fallback (depth up to 6, resolving parity/detour puzzles).
- Uses collision-free tuple state keys `(q, r, tag)`.
- Handles pre-existing player-placed (type=2) hexes cleanly (preserving matching ones, scheduling erasures).
- Strictly validates every solution via `validate_full_connectivity`.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import heapq
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from assets_manager import AspectDef

HexCoord = Tuple[int, int]

CANONICAL_TC4_PRIMALS = frozenset({"aer", "terra", "ignis", "aqua", "ordo", "perditio"})

HEX_DIRECTIONS: Tuple[HexCoord, ...] = (
    (1, 0),
    (-1, 0),
    (0, 1),
    (0, -1),
    (1, -1),
    (-1, 1),
)


def hex_distance(a: HexCoord, b: HexCoord) -> int:
    dq = a[0] - b[0]
    dr = a[1] - b[1]
    return (abs(dq) + abs(dr) + abs(dq + dr)) // 2


def hex_neighbors(h: HexCoord) -> List[HexCoord]:
    q, r = h
    return [(q + dq, r + dr) for dq, dr in HEX_DIRECTIONS]


# =============================================================================
# Data Models
# =============================================================================

@dataclass(frozen=True)
class CraftBatch:
    comp1: str
    comp2: str
    result: str
    count: int


@dataclass
class SolvePlan:
    success: bool
    message: str
    algorithm: str = ""
    erasures: List[HexCoord] = field(default_factory=list)
    craft_steps: List[CraftBatch] = field(default_factory=list)
    placements: List[Tuple[int, int, str]] = field(default_factory=list)  # ordered (q, r, tag)
    required_counts: Dict[str, int] = field(default_factory=dict)
    missing_primals: Dict[str, int] = field(default_factory=dict)
    missing_uncraftable: Dict[str, int] = field(default_factory=dict)
    total_tree: Dict[HexCoord, str] = field(default_factory=dict)


# =============================================================================
# Dynamic AspectGraph & Synthesis Planner
# =============================================================================

class AspectGraph:
    """Undirected TC4 aspect connection graph, distance matrix, and synthesis planner."""

    def __init__(self, aspects: Dict[str, AspectDef]):
        self.aspects: Dict[str, AspectDef] = dict(aspects)
        self.adjacency: Dict[str, List[str]] = {t: [] for t in self.aspects}
        self.components: Dict[str, Optional[Tuple[str, str]]] = {}
        self.primals: Set[str] = set()
        self.tiers: Dict[str, int] = {}
        self.craftable: Set[str] = set()
        self.dist: Dict[str, Dict[str, int]] = {}
        self._build()

    def _build(self) -> None:
        for tag, ad in self.aspects.items():
            self.adjacency.setdefault(tag, [])
            # Only the 6 canonical TC4 primals (or addons explicitly declared as primal in bytecode/custom
            # with components == None) count as true primals; NEVER treat texture-only fallbacks as primals!
            has_two_comps = bool(ad.components and len(ad.components) == 2)
            is_true_primal = (not has_two_comps) and (
                tag in CANONICAL_TC4_PRIMALS or ad.source in ("addon_bytecode", "custom")
            )
            if is_true_primal:
                self.primals.add(tag)
                self.components[tag] = None
                self.tiers[tag] = 0
                self.craftable.add(tag)
            elif has_two_comps:
                c0, c1 = ad.components  # type: ignore[misc]
                if c0 in self.aspects and c1 in self.aspects:
                    self.components[tag] = (c0, c1)
                    self.adjacency.setdefault(c0, [])
                    self.adjacency.setdefault(c1, [])
                    if c0 not in self.adjacency[tag]:
                        self.adjacency[tag].append(c0)
                    if c1 not in self.adjacency[tag]:
                        self.adjacency[tag].append(c1)
                    if tag not in self.adjacency[c0]:
                        self.adjacency[c0].append(tag)
                    if tag not in self.adjacency[c1]:
                        self.adjacency[c1].append(tag)
                else:
                    self.components[tag] = None
            else:
                # Un-parsed texture-only fallback without components: keep registered for vision, not primal
                self.components[tag] = None

        # Strict topological tier assignment
        changed = True
        while changed:
            changed = False
            for tag, comps in self.components.items():
                if tag in self.tiers or not comps:
                    continue
                c0, c1 = comps
                if c0 in self.tiers and c1 in self.tiers:
                    self.tiers[tag] = max(self.tiers[c0], self.tiers[c1]) + 1
                    self.craftable.add(tag)
                    changed = True

        # Add any remaining 2-component non-primal addon aspects (tier 99 fallback)
        for tag, comps in self.components.items():
            if tag not in self.tiers and comps:
                self.tiers[tag] = 99
                self.craftable.add(tag)

        # Deterministic neighbor ordering (primals & lower tiers first)
        for tag, nbrs in self.adjacency.items():
            nbrs.sort(key=lambda t: (self.tiers.get(t, 99), t))

        # Precompute all-pairs shortest path distance matrix via BFS
        INF = 9999
        for start in self.aspects:
            dmap = {t: INF for t in self.aspects}
            dmap[start] = 0
            q = deque([start])
            while q:
                curr = q.popleft()
                d = dmap[curr]
                for nxt in self.adjacency.get(curr, ()):
                    if dmap[nxt] > d + 1:
                        dmap[nxt] = d + 1
                        q.append(nxt)
            self.dist[start] = dmap

    def are_connected(self, a: Optional[str], b: Optional[str]) -> bool:
        if not a or not b or a == b:
            return False
        ca = self.components.get(a)
        if ca and (b == ca[0] or b == ca[1]):
            return True
        cb = self.components.get(b)
        if cb and (a == cb[0] or a == cb[1]):
            return True
        return False

    def is_primal(self, tag: str) -> bool:
        return tag in self.primals

    def is_craftable(self, tag: str) -> bool:
        return tag in self.craftable

    def can_craft_from_pool(
        self,
        tag: str,
        stock_pool: Optional[Dict[str, int]],
        _visiting: Optional[Set[str]] = None,
    ) -> bool:
        """
        Return True if `tag` is directly in stock (`stock_pool[tag] > 0`) OR can be synthesized
        recursively solely from aspects with positive stock in `stock_pool` (cycle-safe).
        When `stock_pool` is None, falls back to `is_craftable(tag)`.
        """
        if tag not in self.aspects:
            return False
        if stock_pool is None:
            return self.is_craftable(tag)
        if stock_pool.get(tag, 0) > 0:
            return True
        if tag in self.primals or not self.is_craftable(tag):
            return False
        comps = self.components.get(tag)
        if not comps:
            return False
        vis = _visiting if _visiting is not None else set()
        if tag in vis:
            return False
        vis.add(tag)
        ok = (
            self.can_craft_from_pool(comps[0], stock_pool, vis)
            and self.can_craft_from_pool(comps[1], stock_pool, vis)
        )
        vis.remove(tag)
        return ok

    def get_craftable_from_pool_set(self, stock_pool: Optional[Dict[str, int]]) -> Set[str]:
        """Precompute the set of all aspect tags owned or recursively craftable from `stock_pool`."""
        if stock_pool is None:
            return set(self.craftable)
        return {t for t in self.aspects if self.can_craft_from_pool(t, stock_pool)}

    def get_neighbors(self, tag: str) -> List[str]:
        return self.adjacency.get(tag, [])

    def get_distance(self, a: str, b: str) -> int:
        if a == b:
            return 0
        row = self.dist.get(a)
        if row is None:
            return 9999
        return row.get(b, 9999)

    def plan_synthesis_if_possible(
        self,
        target: str,
        count: int,
        pool: Dict[str, int],
    ) -> Optional[List[Tuple[str, str, str]]]:
        """
        Attempt to synthesize `count` units of `target` strictly using stock in `pool`.
        Atomic: modifies `pool` ONLY on complete success; otherwise leaves `pool` untouched and returns None.
        """
        if count <= 0 or target in self.primals or not self.is_craftable(target):
            return None
        trial = dict(pool)
        steps: List[Tuple[str, str, str]] = []
        for _ in range(count):
            if not self._plan_single_strict(target, trial, steps, set()):
                return None
        trial[target] = trial.get(target, 0) + count
        pool.clear()
        pool.update(trial)
        return steps

    def _plan_single_strict(
        self,
        tag: str,
        trial: Dict[str, int],
        steps: List[Tuple[str, str, str]],
        visiting: Set[str],
    ) -> bool:
        if tag in self.primals:
            have = trial.get(tag, 0)
            if have >= 1:
                trial[tag] = have - 1
                return True
            return False

        have = trial.get(tag, 0)
        if have >= 1:
            trial[tag] = have - 1
            return True

        if not self.is_craftable(tag) or tag in visiting:
            return False
        comps = self.components.get(tag)
        if not comps:
            return False

        visiting.add(tag)
        snap_pool = dict(trial)
        snap_steps_len = len(steps)

        ok1 = self._plan_single_strict(comps[0], trial, steps, visiting)
        ok2 = ok1 and self._plan_single_strict(comps[1], trial, steps, visiting)
        visiting.remove(tag)

        if ok1 and ok2:
            steps.append((comps[0], comps[1], tag))
            return True

        trial.clear()
        trial.update(snap_pool)
        del steps[snap_steps_len:]
        return False

    def _plan_single_best_effort(
        self,
        tag: str,
        trial: Dict[str, int],
        steps: List[Tuple[str, str, str]],
        missing_primals: Dict[str, int],
        missing_uncraftable: Dict[str, int],
        visiting: Set[str],
    ) -> None:
        """
        Best-effort recursive synthesis planner: consumes available stock first,
        synthesizes missing compounds, and records exact primal/uncraftable deficits
        so both overlay and user logs show the complete crafting plan.
        """
        have = trial.get(tag, 0)
        if have >= 1:
            trial[tag] = have - 1
            return

        if tag in self.primals:
            missing_primals[tag] = missing_primals.get(tag, 0) + 1
            return

        comps = self.components.get(tag)
        if not comps or tag in visiting:
            missing_uncraftable[tag] = missing_uncraftable.get(tag, 0) + 1
            return

        visiting.add(tag)
        self._plan_single_best_effort(comps[0], trial, steps, missing_primals, missing_uncraftable, visiting)
        self._plan_single_best_effort(comps[1], trial, steps, missing_primals, missing_uncraftable, visiting)
        visiting.remove(tag)
        steps.append((comps[0], comps[1], tag))

    def plan_requirements_synthesis(
        self,
        required_counts: Dict[str, int],
        stock_pool: Optional[Dict[str, int]],
    ) -> Tuple[List[CraftBatch], Dict[str, int], Dict[str, int]]:
        """
        Given `required_counts` (board placements needed) and player `stock_pool`,
        reserve direct board stock first, then plan topological synthesis batches for deficits.
        Returns (craft_batches, missing_primals, missing_uncraftable).
        """
        if not required_counts:
            return [], {}, {}

        trial = dict(stock_pool) if stock_pool is not None else {}
        deficits: Dict[str, int] = {}

        # Step 1: Reserve owned stock directly for board placements
        for tag, need in required_counts.items():
            if need <= 0:
                continue
            have = max(0, trial.get(tag, 0))
            use_direct = min(need, have)
            trial[tag] = have - use_direct
            rem = need - use_direct
            if rem > 0:
                deficits[tag] = rem

        if not deficits:
            return [], {}, {}

        # Step 2: Plan synthesis for every deficit (highest-tier first so lower intermediates share cleanly)
        raw_steps: List[Tuple[str, str, str]] = []
        missing_primals: Dict[str, int] = {}
        missing_uncraftable: Dict[str, int] = {}

        ordered_deficits = sorted(
            deficits.items(),
            key=lambda kv: (-self.tiers.get(kv[0], 0), kv[0]),
        )
        for tag, rem in ordered_deficits:
            for _ in range(rem):
                if tag in self.primals:
                    missing_primals[tag] = missing_primals.get(tag, 0) + 1
                else:
                    # Need 1 new unit of compound `tag` (direct stock was already exhausted)
                    comps = self.components.get(tag)
                    if not comps:
                        missing_uncraftable[tag] = missing_uncraftable.get(tag, 0) + 1
                        continue
                    self._plan_single_best_effort(
                        comps[0], trial, raw_steps, missing_primals, missing_uncraftable, {tag}
                    )
                    self._plan_single_best_effort(
                        comps[1], trial, raw_steps, missing_primals, missing_uncraftable, {tag}
                    )
                    raw_steps.append((comps[0], comps[1], tag))

        if not raw_steps:
            return [], missing_primals, missing_uncraftable

        # Step 3: Coalesce identical crafts in strict topological tier order (minimizes slot swaps!)
        return self._coalesce_craft_steps(raw_steps), missing_primals, missing_uncraftable

    def _coalesce_craft_steps(self, raw_steps: Sequence[Tuple[str, str, str]]) -> List[CraftBatch]:
        """Coalesce raw (comp1, comp2, result) steps into minimal topological CraftBatch units."""
        if not raw_steps:
            return []
        all_dag = all(self.tiers.get(r, 99) < 99 for (_, _, r) in raw_steps)
        batches: List[CraftBatch] = []
        if all_dag:
            counts_by_recipe: Dict[Tuple[str, str, str], int] = {}
            for step in raw_steps:
                counts_by_recipe[step] = counts_by_recipe.get(step, 0) + 1
            sorted_recipes = sorted(
                counts_by_recipe.items(),
                key=lambda kv: (self.tiers.get(kv[0][2], 99), kv[0][2]),
            )
            for (c1, c2, res), cnt in sorted_recipes:
                batches.append(CraftBatch(comp1=c1, comp2=c2, result=res, count=cnt))
        else:
            for c1, c2, res in raw_steps:
                if batches and batches[-1].comp1 == c1 and batches[-1].comp2 == c2 and batches[-1].result == res:
                    last = batches[-1]
                    batches[-1] = CraftBatch(last.comp1, last.comp2, last.result, last.count + 1)
                else:
                    batches.append(CraftBatch(c1, c2, res, 1))
        return batches

    def get_craftable_targets(self) -> List[str]:
        """Return sorted list of all non-primal aspects with valid 2-component synthesis recipes."""
        return sorted(
            t
            for t in self.aspects
            if (t not in self.primals) and bool(self.components.get(t))
        )

    def get_raw_primal_cost(
        self,
        target: str,
        count: int = 1,
        _visiting: Optional[Set[str]] = None,
    ) -> Tuple[Dict[str, int], Dict[str, int]]:
        """
        Compute the pure recursive primal aspect cost for crafting `count` new units of `target`
        (ignoring existing inventory; cycle-safe). Returns (primal_costs, uncraftable_costs).
        """
        primals: Dict[str, int] = {}
        uncraftable: Dict[str, int] = {}
        if count <= 0 or target not in self.aspects:
            return primals, uncraftable

        def _accum(tag: str, qty: int, vis: Set[str]) -> None:
            if qty <= 0:
                return
            if tag in self.primals:
                primals[tag] = primals.get(tag, 0) + qty
                return
            comps = self.components.get(tag)
            if not comps or tag in vis:
                uncraftable[tag] = uncraftable.get(tag, 0) + qty
                return
            vis.add(tag)
            _accum(comps[0], qty, vis)
            _accum(comps[1], qty, vis)
            vis.remove(tag)

        comps_top = self.components.get(target)
        if target in self.primals:
            primals[target] = count
        elif not comps_top:
            uncraftable[target] = count
        else:
            start_vis = set(_visiting) if _visiting else set()
            start_vis.add(target)
            _accum(comps_top[0], count, start_vis)
            _accum(comps_top[1], count, start_vis)
        return primals, uncraftable

    def plan_target_synthesis(
        self,
        target: str,
        count: int,
        stock_pool: Optional[Dict[str, int]],
        target_is_total: bool = False,
    ) -> Tuple[List[CraftBatch], Dict[str, int], Dict[str, int]]:
        """
        Plan synthesis for a specific user-requested `target` aspect and quantity `count`.
        - `target_is_total=False` (default): craft `count` BRAND-NEW units of `target`
          (existing intermediate ingredients are reused first; existing `target` stock is NOT
          counted toward `count` and NOT consumed to synthesize itself).
        - `target_is_total=True`: top up existing stock of `target` until total >= `count`.
        Returns (craft_batches, missing_primals, missing_uncraftable).
        """
        if count <= 0:
            return [], {}, {}

        if target_is_total:
            return self.plan_requirements_synthesis({target: count}, stock_pool)

        if target in self.primals:
            return [], {target: count}, {}

        comps = self.components.get(target)
        if not comps:
            return [], {}, {target: count}

        trial = dict(stock_pool) if stock_pool is not None else {}
        # Never consume existing units of `target` when synthesizing brand-new units of `target`
        trial[target] = 0

        raw_steps: List[Tuple[str, str, str]] = []
        missing_primals: Dict[str, int] = {}
        missing_uncraftable: Dict[str, int] = {}

        for _ in range(count):
            self._plan_single_best_effort(
                comps[0], trial, raw_steps, missing_primals, missing_uncraftable, {target}
            )
            self._plan_single_best_effort(
                comps[1], trial, raw_steps, missing_primals, missing_uncraftable, {target}
            )
            raw_steps.append((comps[0], comps[1], target))

        return self._coalesce_craft_steps(raw_steps), missing_primals, missing_uncraftable


# =============================================================================
# Dual-Engine Universal Research Solver
# =============================================================================

class _SearchNode:
    __slots__ = ("hex", "tag", "g", "h", "parent")

    def __init__(
        self,
        hex_coord: HexCoord,
        tag: str,
        g: float,
        h: float,
        parent: Optional["_SearchNode"],
    ):
        self.hex = hex_coord
        self.tag = tag
        self.g = g
        self.h = h
        self.parent = parent

    def contains_hex(self, target: HexCoord) -> bool:
        curr: Optional[_SearchNode] = self
        while curr is not None:
            if curr.hex == target:
                return True
            curr = curr.parent
        return False


def validate_full_connectivity(
    graph: AspectGraph,
    tree_placed: Dict[HexCoord, str],
    roots: Dict[HexCoord, str],
) -> bool:
    """
    Strictly verify according to TC4 server rules that ALL root terminals
    belong to a single connected component via valid aspect-linked adjacent hexes.
    """
    if len(roots) < 2:
        return True
    for rhex, rtag in roots.items():
        if tree_placed.get(rhex) != rtag:
            return False

    root_list = list(roots.keys())
    start = root_list[0]
    visited: Set[HexCoord] = {start}
    q = deque([start])

    while q:
        curr = q.popleft()
        curr_tag = tree_placed.get(curr)
        if not curr_tag:
            continue
        for nbr in hex_neighbors(curr):
            if nbr in visited or nbr not in tree_placed:
                continue
            if graph.are_connected(curr_tag, tree_placed[nbr]):
                visited.add(nbr)
                q.append(nbr)

    return all(rhex in visited for rhex in root_list)


class UniversalResearchSolver:
    """Dual-engine TC4 Research Note Solver (Adaptive A* Steiner Tree + Bidirectional Co-Search)."""

    def __init__(self, graph: AspectGraph):
        self.graph = graph

    def solve(
        self,
        valid_hexes: Iterable[HexCoord],
        roots: Dict[HexCoord, str],
        existing_placed: Optional[Dict[HexCoord, str]] = None,
        stock_pool: Optional[Dict[str, int]] = None,
        discovered_tags: Optional[Set[str]] = None,
        prefer_owned: bool = True,
        clear_conflicting_placed: bool = True,
        allow_synthesis: bool = True,
    ) -> SolvePlan:
        valid_set: Set[HexCoord] = set(valid_hexes)
        valid_set.update(roots.keys())
        placed_map: Dict[HexCoord, str] = dict(existing_placed or {})

        if not roots:
            return SolvePlan(False, "未检测到任何有效研究根节点")
        if len(roots) < 2:
            return SolvePlan(True, "笔记中目标根节点少于2个，无需连线", algorithm="trivial")

        # Validate all root aspects exist in graph
        for rhex, rtag in roots.items():
            if rtag == "_unknown":
                return SolvePlan(False, f"格子 {rhex} 为未探索要素 (_unknown)，请先解锁该要素后再求解")
            if rtag not in self.graph.aspects:
                return SolvePlan(False, f"未知要素 '{rtag}' 不在当前要素库中，请加载对应附属模组 mods 目录")

        # Check if already completely solved on the board!
        current_board = dict(placed_map)
        current_board.update(roots)
        if validate_full_connectivity(self.graph, current_board, roots):
            return SolvePlan(
                success=True,
                message="当前棋盘已完全连通！",
                algorithm="already_complete",
                total_tree=current_board,
            )

        # If user disabled clearing conflicting placements, block occupied placed hexes from changing
        effective_valid = set(valid_set)
        if not clear_conflicting_placed and placed_map:
            effective_valid -= set(placed_map.keys())
            effective_valid.update(roots.keys())

        effective_pool = stock_pool if prefer_owned else None
        cand_set = set(discovered_tags) if discovered_tags else None
        if cand_set is not None:
            cand_set.update(roots.values())

        reusable = placed_map if clear_conflicting_placed else {}

        # Stage 1: A* Steiner Tree within discovered aspects
        tree, algo = self._try_solve_astar(
            roots, effective_valid, reusable, cand_set, effective_pool, eval_pool=stock_pool
        )

        # Stage 2: Bidirectional Hex-Aspect Co-Search within discovered aspects
        if tree is None:
            tree, algo = self._try_solve_bidirectional(
                roots, effective_valid, cand_set
            )

        # Stage 3: Relax discovered filter to full aspect graph if constrained pool had no path
        # (or had missing primals that full-graph synthesis can eliminate).
        if cand_set is not None and len(cand_set) < len(self.graph.aspects):
            need_relax = tree is None
            if not need_relax and tree is not None and allow_synthesis and stock_pool is not None:
                cur_rank = self._score_tree_plan(tree, roots, reusable, stock_pool)
                need_relax = cur_rank[0] > 0
            if need_relax:
                r_tree, r_algo = self._try_solve_astar(
                    roots, effective_valid, reusable, None, effective_pool, eval_pool=stock_pool
                )
                if r_tree is None:
                    r_tree, r_algo = self._try_solve_bidirectional(roots, effective_valid, None)
                if r_tree is not None and (
                    tree is None
                    or self._score_tree_plan(r_tree, roots, reusable, stock_pool)
                    < self._score_tree_plan(tree, roots, reusable, stock_pool)
                ):
                    tree, algo = r_tree, r_algo

        if tree is None or not validate_full_connectivity(self.graph, tree, roots):
            return SolvePlan(
                False,
                "无法在当前网格中找到连通所有根节点的有效路径（双算法已穷尽走线与要素组合）",
            )

        return self._finalize_plan(
            tree=tree,
            algo=algo,
            roots=roots,
            existing_placed=placed_map,
            stock_pool=stock_pool,
            clear_conflicting_placed=clear_conflicting_placed,
            allow_synthesis=allow_synthesis,
        )

    # -------------------------------------------------------------------------
    # Engine 1: Adaptive A* Steiner Tree
    # -------------------------------------------------------------------------

    def _score_tree_plan(
        self,
        tree: Dict[HexCoord, str],
        roots: Dict[HexCoord, str],
        reusable_placed: Dict[HexCoord, str],
        stock_pool: Optional[Dict[str, int]],
    ) -> Tuple[int, int, int]:
        """
        Rank a valid connected Steiner tree by:
          (missing_primal_and_uncraftable_units, total_craft_units, total_placements)
        so we always choose the globally best feasible, minimal-craft, minimal-placement tree.
        """
        root_set = set(roots.keys())
        req_counts: Dict[str, int] = {}
        total_placements = 0
        for h, tag in tree.items():
            if h in root_set:
                continue
            if reusable_placed.get(h) == tag:
                continue
            total_placements += 1
            req_counts[tag] = req_counts.get(tag, 0) + 1

        if stock_pool is None:
            return (0, 0, total_placements)

        batches, miss_p, miss_u = self.graph.plan_requirements_synthesis(req_counts, stock_pool)
        missing_total = sum(miss_p.values()) + sum(miss_u.values())
        craft_total = sum(b.count for b in batches)
        return (missing_total, craft_total, total_placements)

    def _try_solve_astar(
        self,
        roots: Dict[HexCoord, str],
        valid_hexes: Set[HexCoord],
        reusable_placed: Dict[HexCoord, str],
        allowed_tags: Optional[Set[str]],
        stock_pool: Optional[Dict[str, int]],
        eval_pool: Optional[Dict[str, int]] = None,
    ) -> Tuple[Optional[Dict[HexCoord, str]], str]:
        terminals = list(roots.items())
        craftable_pool_set = self.graph.get_craftable_from_pool_set(stock_pool)
        rank_pool = eval_pool if eval_pool is not None else stock_pool

        best_tree: Optional[Dict[HexCoord, str]] = None
        best_rank: Optional[Tuple[int, int, int]] = None

        for start_idx in range(len(terminals)):
            tree: Dict[HexCoord, str] = {}
            connected: Set[HexCoord] = set()

            first_hex, first_tag = terminals[start_idx]
            tree[first_hex] = first_tag
            connected.add(first_hex)

            failed = False
            while len(connected) < len(terminals):
                best_nodes: Optional[Dict[HexCoord, str]] = None
                best_cost = float("inf")
                best_term: Optional[HexCoord] = None

                for t_hex, t_tag in terminals:
                    if t_hex in connected:
                        continue
                    res = self._find_path_astar(
                        t_hex,
                        t_tag,
                        tree,
                        valid_hexes,
                        terminals,
                        reusable_placed,
                        allowed_tags,
                        stock_pool,
                        craftable_pool_set,
                    )
                    if res is not None:
                        nodes, cost = res
                        if cost < best_cost:
                            best_cost = cost
                            best_nodes = nodes
                            best_term = t_hex

                if best_nodes is None or best_term is None:
                    failed = True
                    break

                tree.update(best_nodes)
                connected.add(best_term)

            if not failed and validate_full_connectivity(self.graph, tree, roots):
                rank = self._score_tree_plan(tree, roots, reusable_placed, rank_pool)
                if best_rank is None or rank < best_rank:
                    best_rank = rank
                    best_tree = tree

        if best_tree is not None:
            return best_tree, "A* 启发式斯坦纳树"
        return None, ""

    def _calc_heuristic(self, h: HexCoord, tag: str, tree: Dict[HexCoord, str]) -> float:
        """Exact `1.0 * max(dHex, dAsp)` heuristic matching tc-auto普通版 UniversalResearchSolver.java."""
        min_h = 9999
        get_dist = self.graph.get_distance
        for th, ttag in tree.items():
            dh = hex_distance(h, th)
            da = get_dist(tag, ttag)
            c = dh if dh >= da else da
            if c < min_h:
                min_h = c
        return float(min_h)

    def _find_path_astar(
        self,
        start_hex: HexCoord,
        start_tag: str,
        tree: Dict[HexCoord, str],
        valid_hexes: Set[HexCoord],
        all_terminals: Sequence[Tuple[HexCoord, str]],
        reusable_placed: Dict[HexCoord, str],
        allowed_tags: Optional[Set[str]],
        stock_pool: Optional[Dict[str, int]],
        craftable_pool_set: Optional[Set[str]] = None,
    ) -> Optional[Tuple[Dict[HexCoord, str], float]]:
        other_unconnected = {
            th for th, _ in all_terminals if th != start_hex and th not in tree
        }
        if craftable_pool_set is None:
            craftable_pool_set = self.graph.get_craftable_from_pool_set(stock_pool)

        # Direct neighbor check
        for nbr in hex_neighbors(start_hex):
            if nbr in tree and self.graph.are_connected(start_tag, tree[nbr]):
                return ({start_hex: start_tag}, 1.0)

        start_h = self._calc_heuristic(start_hex, start_tag, tree)
        start_node = _SearchNode(start_hex, start_tag, 0.0, start_h, None)

        counter = 0
        open_heap: List[Tuple[float, int, _SearchNode]] = [(start_h, counter, start_node)]
        best_g: Dict[Tuple[int, int, str], float] = {(start_hex[0], start_hex[1], start_tag): 0.0}

        expansions = 0
        max_expansions = 4500

        while open_heap and expansions < max_expansions:
            expansions += 1
            _f, _cid, curr = heapq.heappop(open_heap)
            ckey = (curr.hex[0], curr.hex[1], curr.tag)
            if curr.g > best_g.get(ckey, float("inf")) + 1e-9:
                continue

            if curr.parent is not None:
                for nbr in hex_neighbors(curr.hex):
                    if nbr in tree and self.graph.are_connected(curr.tag, tree[nbr]):
                        path_nodes: Dict[HexCoord, str] = {}
                        trace: Optional[_SearchNode] = curr
                        while trace is not None:
                            path_nodes[trace.hex] = trace.tag
                            trace = trace.parent
                        return (path_nodes, curr.g + 1.0)

            for next_hex in hex_neighbors(curr.hex):
                if next_hex not in valid_hexes:
                    continue
                if next_hex in other_unconnected or next_hex in tree:
                    continue
                if curr.contains_hex(next_hex):
                    continue

                for next_tag in self.graph.get_neighbors(curr.tag):
                    if allowed_tags is not None and next_tag not in allowed_tags:
                        continue

                    if reusable_placed.get(next_hex) == next_tag:
                        edge_cost = 0.25
                    elif stock_pool is not None:
                        if stock_pool.get(next_tag, 0) > 0:
                            edge_cost = 0.8
                        elif next_tag in craftable_pool_set:
                            edge_cost = 1.0
                        else:
                            # Heavily penalize 0-stock primals / compounds requiring missing primals
                            edge_cost = 4.8
                    elif self.graph.is_craftable(next_tag):
                        edge_cost = 1.0
                    else:
                        edge_cost = 1.4

                    new_g = curr.g + edge_cost
                    nkey = (next_hex[0], next_hex[1], next_tag)
                    if new_g + 1e-9 < best_g.get(nkey, float("inf")):
                        best_g[nkey] = new_g
                        new_h = self._calc_heuristic(next_hex, next_tag, tree)
                        counter += 1
                        heapq.heappush(
                            open_heap,
                            (new_g + new_h, counter, _SearchNode(next_hex, next_tag, new_g, new_h, curr)),
                        )
        return None

    # -------------------------------------------------------------------------
    # Engine 2: Bidirectional Hex-Aspect Co-Search
    # -------------------------------------------------------------------------

    def _try_solve_bidirectional(
        self,
        roots: Dict[HexCoord, str],
        valid_hexes: Set[HexCoord],
        allowed_tags: Optional[Set[str]],
    ) -> Tuple[Optional[Dict[HexCoord, str]], str]:
        terminals = list(roots.items())
        for root_idx in range(len(terminals)):
            tree: Dict[HexCoord, str] = {}
            connected: Set[HexCoord] = set()

            first_hex, first_tag = terminals[root_idx]
            tree[first_hex] = first_tag
            connected.add(first_hex)

            failed = False
            while len(connected) < len(terminals):
                best_nodes: Optional[Dict[HexCoord, str]] = None
                best_cost = float("inf")
                best_term: Optional[HexCoord] = None

                for t_hex, t_tag in terminals:
                    if t_hex in connected:
                        continue
                    res = self._find_path_bidirectional(
                        t_hex, t_tag, tree, valid_hexes, terminals, allowed_tags
                    )
                    if res is not None:
                        nodes, cost = res
                        if cost < best_cost:
                            best_cost = cost
                            best_nodes = nodes
                            best_term = t_hex

                if best_nodes is None or best_term is None:
                    failed = True
                    break

                tree.update(best_nodes)
                connected.add(best_term)

            if not failed and validate_full_connectivity(self.graph, tree, roots):
                return tree, "双向波前网格-要素协同广搜"
        return None, ""

    def _find_path_bidirectional(
        self,
        start_hex: HexCoord,
        start_tag: str,
        tree: Dict[HexCoord, str],
        valid_hexes: Set[HexCoord],
        all_terminals: Sequence[Tuple[HexCoord, str]],
        allowed_tags: Optional[Set[str]],
    ) -> Optional[Tuple[Dict[HexCoord, str], float]]:
        other_unconnected = {
            th for th, _ in all_terminals if th != start_hex and th not in tree
        }

        for nbr in hex_neighbors(start_hex):
            if nbr in tree and self.graph.are_connected(start_tag, tree[nbr]):
                return ({start_hex: start_tag}, 1.0)

        q_fwd: deque[_SearchNode] = deque()
        vis_fwd: Dict[Tuple[int, int, str], _SearchNode] = {}
        q_bwd: deque[_SearchNode] = deque()
        vis_bwd: Dict[Tuple[int, int, str], _SearchNode] = {}

        s_node = _SearchNode(start_hex, start_tag, 0.0, 0.0, None)
        q_fwd.append(s_node)
        vis_fwd[(start_hex[0], start_hex[1], start_tag)] = s_node

        for th, ttag in tree.items():
            tn = _SearchNode(th, ttag, 0.0, 0.0, None)
            q_bwd.append(tn)
            vis_bwd[(th[0], th[1], ttag)] = tn

        max_depth = 6
        for _depth in range(max_depth):
            # Forward expansion
            for _ in range(len(q_fwd)):
                curr = q_fwd.popleft()
                for nh in hex_neighbors(curr.hex):
                    if nh not in valid_hexes or nh in tree or nh in other_unconnected:
                        continue
                    if curr.contains_hex(nh):
                        continue
                    for nt in self.graph.get_neighbors(curr.tag):
                        if allowed_tags is not None and nt not in allowed_tags:
                            continue
                        nkey = (nh[0], nh[1], nt)
                        if nkey in vis_fwd:
                            continue
                        nnode = _SearchNode(nh, nt, curr.g + 1.0, 0.0, curr)
                        vis_fwd[nkey] = nnode
                        q_fwd.append(nnode)

                        # Meet A: same hex, same aspect
                        if nkey in vis_bwd:
                            stitched = self._stitch_path(nnode, vis_bwd[nkey], False)
                            if stitched is not None:
                                return stitched

                        # Meet B: adjacent hex, connected aspect
                        for bh in hex_neighbors(nh):
                            for bt in self.graph.get_neighbors(nt):
                                bkey = (bh[0], bh[1], bt)
                                if bkey in vis_bwd:
                                    stitched = self._stitch_path(nnode, vis_bwd[bkey], True)
                                    if stitched is not None:
                                        return stitched

            # Backward expansion
            for _ in range(len(q_bwd)):
                curr = q_bwd.popleft()
                for nh in hex_neighbors(curr.hex):
                    if nh not in valid_hexes or nh == start_hex or nh in other_unconnected or nh in tree:
                        continue
                    if curr.contains_hex(nh):
                        continue
                    for nt in self.graph.get_neighbors(curr.tag):
                        if allowed_tags is not None and nt not in allowed_tags:
                            continue
                        nkey = (nh[0], nh[1], nt)
                        if nkey in vis_bwd:
                            continue
                        nnode = _SearchNode(nh, nt, curr.g + 1.0, 0.0, curr)
                        vis_bwd[nkey] = nnode
                        q_bwd.append(nnode)

                        if nkey in vis_fwd:
                            stitched = self._stitch_path(vis_fwd[nkey], nnode, False)
                            if stitched is not None:
                                return stitched

                        for fh in hex_neighbors(nh):
                            for ft in self.graph.get_neighbors(nt):
                                fkey = (fh[0], fh[1], ft)
                                if fkey in vis_fwd:
                                    stitched = self._stitch_path(vis_fwd[fkey], nnode, True)
                                    if stitched is not None:
                                        return stitched
        return None

    @staticmethod
    def _stitch_path(
        fwd_node: _SearchNode,
        bwd_node: _SearchNode,
        is_adjacent: bool,
    ) -> Optional[Tuple[Dict[HexCoord, str], float]]:
        fwd_list: List[_SearchNode] = []
        c: Optional[_SearchNode] = fwd_node
        while c is not None:
            fwd_list.append(c)
            c = c.parent

        bwd_list: List[_SearchNode] = []
        c = bwd_node
        while c is not None:
            bwd_list.append(c)
            c = c.parent

        fwd_hexes = {n.hex for n in fwd_list}
        if is_adjacent:
            for n in bwd_list:
                if n.hex in fwd_hexes:
                    return None
        else:
            common = 0
            for n in bwd_list:
                if n.hex in fwd_hexes:
                    common += 1
                    if n.hex != fwd_node.hex:
                        return None
            if common != 1:
                return None

        combined: Dict[HexCoord, str] = {}
        for n in fwd_list:
            combined[n.hex] = n.tag
        for n in bwd_list:
            combined[n.hex] = n.tag
        return (combined, float(len(fwd_list) + len(bwd_list)))

    # -------------------------------------------------------------------------
    # Plan Finalization (Erasures, BFS Placement Order, Synthesis Batches)
    # -------------------------------------------------------------------------

    def _finalize_plan(
        self,
        tree: Dict[HexCoord, str],
        algo: str,
        roots: Dict[HexCoord, str],
        existing_placed: Dict[HexCoord, str],
        stock_pool: Optional[Dict[str, int]],
        clear_conflicting_placed: bool,
        allow_synthesis: bool,
    ) -> SolvePlan:
        root_set = set(roots.keys())

        # Determine erasures (conflicting existing type=2 cells)
        erasures: List[HexCoord] = []
        if clear_conflicting_placed:
            for phex, ptag in existing_placed.items():
                if phex in root_set:
                    continue
                if tree.get(phex) != ptag:
                    erasures.append(phex)

        # Order placements via BFS radiating out from roots for clean visual progression
        ordered_hexes: List[HexCoord] = []
        visited: Set[HexCoord] = set(root_set)
        q = deque(sorted(root_set))
        while q:
            curr = q.popleft()
            curr_tag = tree[curr]
            for nbr in hex_neighbors(curr):
                if nbr in visited or nbr not in tree:
                    continue
                if self.graph.are_connected(curr_tag, tree[nbr]):
                    visited.add(nbr)
                    ordered_hexes.append(nbr)
                    q.append(nbr)

        # Include any non-root nodes just in case (guaranteed empty since connected)
        for h in tree:
            if h not in visited:
                ordered_hexes.append(h)

        placements: List[Tuple[int, int, str]] = []
        required_counts: Dict[str, int] = {}
        for h in ordered_hexes:
            tag = tree[h]
            # Skip if already placed with the exact matching aspect
            if existing_placed.get(h) == tag:
                continue
            placements.append((h[0], h[1], tag))
            required_counts[tag] = required_counts.get(tag, 0) + 1

        craft_steps: List[CraftBatch] = []
        missing_primals: Dict[str, int] = {}
        missing_uncraftable: Dict[str, int] = {}
        if allow_synthesis and stock_pool is not None:
            craft_steps, missing_primals, missing_uncraftable = self.graph.plan_requirements_synthesis(
                required_counts, stock_pool
            )
        elif stock_pool is not None:
            for tag, need in required_counts.items():
                have = stock_pool.get(tag, 0)
                if have < need:
                    if self.graph.is_primal(tag):
                        missing_primals[tag] = need - have
                    else:
                        missing_uncraftable[tag] = need - have

        msg_parts = [f"求解成功（{algo}）：需放置 {len(placements)} 格"]
        if erasures:
            msg_parts.append(f"需先清除 {len(erasures)} 个冲突格")
        if craft_steps:
            total_crafts = sum(b.count for b in craft_steps)
            msg_parts.append(f"需自动合成 {total_crafts} 次")
        if missing_primals:
            msg_parts.append(f"缺少原初要素: {missing_primals}")

        return SolvePlan(
            success=True,
            message="，".join(msg_parts),
            algorithm=algo,
            erasures=erasures,
            craft_steps=craft_steps,
            placements=placements,
            required_counts=required_counts,
            missing_primals=missing_primals,
            missing_uncraftable=missing_uncraftable,
            total_tree=tree,
        )
