"""
assets_manager.py - Thaumcraft 4 & Addon Mods Asset Extractor, Bytecode Scanner, and Template Bank.

Pure Python + Pillow implementation (zero external dependencies):
- Content-based recursive ZIP magic-byte scanner (zero filename/folder assumptions, 100% relocatable).
- Identifies base Thaumcraft 4 strictly by internal archive contents (guiresearchtable2.png + Thaumcraft.class/aer.png).
- 2-pass JVM .class bytecode parser supporting Aspect and transitive subclasses (e.g. Forbidden Magic DarkAspect),
  Aspect.getAspect("tag"), Aspect.aspects.get("tag"), and cross-class static fields.
- Broad addon texture matching (assets/*/textures/**/*aspect*/*.png, stripping optional aspect_ prefix)
  with automatic pre-colored vs grayscale PNG detection to prevent wrong double-tinting.
- Pre-synthesizes 32x32, 16x16, and 8x8 coarse templates with opaque-core masks and gradient cues.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import struct
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from PIL import Image


def get_app_dir() -> Path:
    """Return directory containing the executable (when frozen) or source script."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_resource_dir() -> Path:
    """Return read-only bundled resource root (PyInstaller _MEIPASS when frozen, else source dir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def get_writable_data_dir(preferred: Optional[Path] = None) -> Path:
    """Return a writable directory for config.json & cache/, falling back to %LOCALAPPDATA% if read-only."""
    cand = preferred or get_app_dir()
    try:
        cand.mkdir(parents=True, exist_ok=True)
        probe = cand / ".tc4_write_probe"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return cand
    except OSError:
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home())
        fb = Path(local_app) / "TC4ResearchHelper"
        fb.mkdir(parents=True, exist_ok=True)
        return fb

# =============================================================================
# Verified Vanilla TC4 Aspect Field Mapping & Fallback Table (from Aspect.class)
# =============================================================================

VANILLA_FIELD_TO_TAG: Dict[str, str] = {
    "AIR": "aer",
    "EARTH": "terra",
    "FIRE": "ignis",
    "WATER": "aqua",
    "ORDER": "ordo",
    "ENTROPY": "perditio",
    "VOID": "vacuos",
    "LIGHT": "lux",
    "WEATHER": "tempestas",
    "MOTION": "motus",
    "COLD": "gelum",
    "CRYSTAL": "vitreus",
    "LIFE": "victus",
    "POISON": "venenum",
    "ENERGY": "potentia",
    "EXCHANGE": "permutatio",
    "METAL": "metallum",
    "DEATH": "mortuus",
    "FLIGHT": "volatus",
    "DARKNESS": "tenebrae",
    "SOUL": "spiritus",
    "HEAL": "sano",
    "TRAVEL": "iter",
    "ELDRITCH": "alienis",
    "MAGIC": "praecantatio",
    "AURA": "auram",
    "TAINT": "vitium",
    "SLIME": "limus",
    "PLANT": "herba",
    "TREE": "arbor",
    "BEAST": "bestia",
    "FLESH": "corpus",
    "UNDEAD": "exanimis",
    "MIND": "cognitio",
    "SENSES": "sensus",
    "MAN": "humanus",
    "CROP": "messis",
    "MINE": "perfodio",
    "TOOL": "instrumentum",
    "HARVEST": "meto",
    "WEAPON": "telum",
    "ARMOR": "tutamen",
    "HUNGER": "fames",
    "GREED": "lucrum",
    "CRAFT": "fabrico",
    "CLOTH": "pannus",
    "MECHANISM": "machina",
    "TRAP": "vinculum",
}

# (tag, color_rgb, components_or_None, zh_cn_default, en_us_default)
VANILLA_ASPECTS_FALLBACK: List[Tuple[str, int, Optional[Tuple[str, str]], str, str]] = [
    ("aer", 0xFFFF7E, None, "风", "Air"),
    ("terra", 0x56C000, None, "地", "Earth"),
    ("ignis", 0xFF5A01, None, "火", "Fire"),
    ("aqua", 0x3CD4FC, None, "水", "Water"),
    ("ordo", 0xD5D4EC, None, "秩序", "Order"),
    ("perditio", 0x404040, None, "熵增", "Entropy"),
    ("vacuos", 0x888888, ("aer", "perditio"), "虚空", "Void"),
    ("lux", 0xFFF663, ("aer", "ignis"), "光明", "Light"),
    ("tempestas", 0xFFFFFF, ("aer", "aqua"), "气候", "Weather"),
    ("motus", 0xCDCCF4, ("aer", "ordo"), "移动", "Motion"),
    ("gelum", 0xE1FFFF, ("ignis", "perditio"), "寒冰", "Cold"),
    ("vitreus", 0x80FFFF, ("terra", "ordo"), "水晶", "Crystal"),
    ("victus", 0xDE0005, ("aqua", "terra"), "生命", "Life"),
    ("venenum", 0x89F000, ("aqua", "perditio"), "毒药", "Poison"),
    ("potentia", 0xC0FFFF, ("ordo", "ignis"), "能量", "Energy"),
    ("permutatio", 0x578357, ("perditio", "ordo"), "交换", "Exchange"),
    ("metallum", 0xB5B5CD, ("terra", "vitreus"), "金属", "Metal"),
    ("mortuus", 0x887788, ("victus", "perditio"), "死亡", "Death"),
    ("volatus", 0xE7E7D7, ("aer", "motus"), "飞行", "Flight"),
    ("tenebrae", 0x222222, ("vacuos", "lux"), "黑暗", "Darkness"),
    ("spiritus", 0xEBEBFB, ("victus", "mortuus"), "灵魂", "Soul"),
    ("sano", 0xFF2F34, ("victus", "ordo"), "治疗", "Heal"),
    ("iter", 0xE0585B, ("motus", "terra"), "旅行", "Travel"),
    ("alienis", 0x805080, ("vacuos", "tenebrae"), "异域", "Eldritch"),
    ("praecantatio", 0x9700C0, ("vacuos", "potentia"), "魔力", "Magic"),
    ("auram", 0xFFC0FF, ("praecantatio", "aer"), "灵气", "Aura"),
    ("vitium", 0x800080, ("praecantatio", "perditio"), "污染", "Taint"),
    ("limus", 0x01F800, ("victus", "aqua"), "粘液", "Slime"),
    ("herba", 0x01AC00, ("victus", "terra"), "植物", "Plant"),
    ("arbor", 0x876531, ("aer", "herba"), "树木", "Tree"),
    ("bestia", 0x9F6409, ("motus", "victus"), "野兽", "Beast"),
    ("corpus", 0xEE478D, ("mortuus", "bestia"), "肉体", "Flesh"),
    ("exanimis", 0x3A4000, ("motus", "mortuus"), "不死", "Undead"),
    ("cognitio", 0xFFC2B3, ("ignis", "spiritus"), "思维", "Mind"),
    ("sensus", 0x0FD9FF, ("aer", "spiritus"), "感官", "Senses"),
    ("humanus", 0xFFD7C0, ("bestia", "cognitio"), "人类", "Man"),
    ("messis", 0xE1B371, ("herba", "humanus"), "作物", "Crop"),
    ("perfodio", 0xDCD2D8, ("humanus", "terra"), "矿藏", "Mine"),
    ("instrumentum", 0x4040EE, ("humanus", "ordo"), "工具", "Tool"),
    ("meto", 0xEEAD82, ("messis", "instrumentum"), "收获", "Harvest"),
    ("telum", 0xC05050, ("instrumentum", "ignis"), "武器", "Weapon"),
    ("tutamen", 0x00C0C0, ("instrumentum", "terra"), "装备", "Armor"),
    ("fames", 0x9A0305, ("victus", "vacuos"), "饥饿", "Hunger"),
    ("lucrum", 0xE6BE44, ("humanus", "fames"), "贪婪", "Greed"),
    ("fabrico", 0x809D80, ("humanus", "instrumentum"), "合成", "Craft"),
    ("pannus", 0xEAEAC2, ("instrumentum", "bestia"), "布匹", "Cloth"),
    ("machina", 0x8080A0, ("motus", "instrumentum"), "机械", "Mechanism"),
    ("vinculum", 0x9A8080, ("motus", "perditio"), "陷阱", "Trap"),
]

# Well-known 1.7.10 TC4 Addon Aspects (used as fallback/enrichment when addon jars are scanned)
# tag -> dict(color, components, cn_name, en_name, mod)
BUILTIN_ADDON_ASPECTS: Dict[str, Dict[str, object]] = {
    # Forbidden Magic (7 Deadly Sins)
    "infernus": {"color": 0xFF0000, "components": ("ignis", "praecantatio"), "cn_name": "地狱", "en_name": "Nether", "mod": "Forbidden Magic"},
    "superbia": {"color": 0x9639FF, "components": ("volatus", "vacuos"), "cn_name": "傲慢", "en_name": "Pride", "mod": "Forbidden Magic"},
    "gula": {"color": 0xD59C46, "components": ("fames", "vacuos"), "cn_name": "暴食", "en_name": "Gluttony", "mod": "Forbidden Magic"},
    "luxuria": {"color": 0xFFC1CE, "components": ("corpus", "fames"), "cn_name": "色欲", "en_name": "Lust", "mod": "Forbidden Magic"},
    "invidia": {"color": 0x00BA00, "components": ("sensus", "fames"), "cn_name": "嫉妒", "en_name": "Envy", "mod": "Forbidden Magic"},
    "desidia": {"color": 0x6E6E6E, "components": ("vinculum", "spiritus"), "cn_name": "怠惰", "en_name": "Sloth", "mod": "Forbidden Magic"},
    "ira": {"color": 0x870404, "components": ("telum", "ignis"), "cn_name": "暴怒", "en_name": "Wrath", "mod": "Forbidden Magic"},
    # Magic Bees
    "tempus": {"color": 0xB68CFF, "components": ("vacuos", "ordo"), "cn_name": "时间", "en_name": "Time", "mod": "Magic Bees"},
    # GregTech 5 / GTNH
    "electrum": {"color": 0xC0EEEE, "components": ("potentia", "machina"), "cn_name": "电力", "en_name": "Electricity", "mod": "GregTech"},
    "magneto": {"color": 0xC0C0C0, "components": ("metallum", "iter"), "cn_name": "磁力", "en_name": "Magnetism", "mod": "GregTech"},
    "nebrisum": {"color": 0xEEEE7E, "components": ("perfodio", "lucrum"), "cn_name": "欺诈", "en_name": "Cheating", "mod": "GregTech"},
    "radio": {"color": 0xC0FFC0, "components": ("lux", "potentia"), "cn_name": "辐射", "en_name": "Radioactivity", "mod": "GregTech"},
    "strontio": {"color": 0xEEC2B3, "components": ("cognitio", "perditio"), "cn_name": "愚蠢", "en_name": "Stupidity", "mod": "GregTech"},
    # Avaritia
    "terminus": {"color": 0xB90000, "components": ("lucrum", "alienis"), "cn_name": "终末", "en_name": "Apocalypse", "mod": "Avaritia"},
    # EssentialCraft 3
    "mru": {"color": 0xAA44FF, "components": ("praecantatio", "potentia"), "cn_name": "魔导辐射", "en_name": "MRU", "mod": "EssentialCraft"},
    "radiation": {"color": 0x44FF44, "components": ("mru", "motus"), "cn_name": "放射", "en_name": "Radiation", "mod": "EssentialCraft"},
    "matrix": {"color": 0x6644AA, "components": ("mru", "ordo"), "cn_name": "矩阵", "en_name": "Matrix", "mod": "EssentialCraft"},
    # Thaumic Bases / Tainted Magic / Automagy / Witching Gadgets / Gadomancy
    "sanctus": {"color": 0xFFFFAA, "components": ("ordo", "lux"), "cn_name": "神圣", "en_name": "Sanctity", "mod": "Thaumic Bases"},
    "caelum": {"color": 0x99CCFF, "components": ("aer", "lux"), "cn_name": "苍穹", "en_name": "Heaven", "mod": "Thaumic Bases"},
    "tabernus": {"color": 0xB89050, "components": ("vacuos", "humanus"), "cn_name": "居所", "en_name": "Shelter", "mod": "Thaumic Bases"},
    "vesania": {"color": 0xA030A0, "components": ("cognitio", "vitium"), "cn_name": "疯狂", "en_name": "Madness", "mod": "Tainted Magic"},
    "sanguis": {"color": 0x8A0707, "components": ("victus", "corpus"), "cn_name": "鲜血", "en_name": "Blood", "mod": "Tainted Magic"},
    "aequalitas": {"color": 0xD8D8F0, "components": ("ordo", "permutatio"), "cn_name": "均衡", "en_name": "Balance", "mod": "Automagy"},
    "aether": {"color": 0xB8F2FF, "components": ("aer", "auram"), "cn_name": "以太", "en_name": "Aether", "mod": "Gadomancy"},
    "fluctuatio": {"color": 0x9D5CFF, "components": ("permutatio", "auram"), "cn_name": "波动", "en_name": "Fluctuation", "mod": "Gadomancy"},
    "vis": {"color": 0xB466FF, "components": ("praecantatio", "auram"), "cn_name": "灵气源", "en_name": "Vis", "mod": "Witching Gadgets"},
    # Thaumic Horizons / Planar Artifice / Thaumic Additions / Misc TC4 Addons
    "astrum": {"color": 0xFFF2AA, "components": ("lux", "alienis"), "cn_name": "星辰", "en_name": "Star", "mod": "Thaumic Horizons"},
    "stella": {"color": 0xFFE87C, "components": ("lux", "tenebrae"), "cn_name": "恒星", "en_name": "Stella", "mod": "Planar Artifice"},
    "caeles": {"color": 0x88BBFF, "components": ("alienis", "auram"), "cn_name": "天界", "en_name": "Celestial", "mod": "Thaumic Additions"},
    "draco": {"color": 0x8C1919, "components": ("bestia", "ignis"), "cn_name": "龙族", "en_name": "Dragon", "mod": "Thaumic Additions"},
    "exitium": {"color": 0x4A0000, "components": ("perditio", "mortuus"), "cn_name": "毁灭", "en_name": "Destruction", "mod": "Thaumic Additions"},
    "imperium": {"color": 0xD4AF37, "components": ("humanus", "ordo"), "cn_name": "支配", "en_name": "Dominion", "mod": "Thaumic Additions"},
    "mythus": {"color": 0x7A49A5, "components": ("cognitio", "praecantatio"), "cn_name": "神话", "en_name": "Myth", "mod": "Thaumic Additions"},
    "praemunio": {"color": 0x00A0A0, "components": ("tutamen", "ordo"), "cn_name": "防护", "en_name": "Protection", "mod": "Thaumic Additions"},
    "ventus": {"color": 0xD8F8FF, "components": ("aer", "motus"), "cn_name": "疾风", "en_name": "Wind", "mod": "Thaumic Additions"},
    "sonus": {"color": 0xFFCC44, "components": ("aer", "sensus"), "cn_name": "声音", "en_name": "Sound", "mod": "Thaumic Additions"},
    "visum": {"color": 0x66EEFF, "components": ("lux", "sensus"), "cn_name": "视觉", "en_name": "Sight", "mod": "Thaumic Additions"},
    "tactus": {"color": 0xCC9966, "components": ("terra", "sensus"), "cn_name": "触觉", "en_name": "Touch", "mod": "Thaumic Additions"},
    "gustus": {"color": 0xFF7744, "components": ("fames", "sensus"), "cn_name": "味觉", "en_name": "Taste", "mod": "Thaumic Additions"},
    "olfactus": {"color": 0x88CC55, "components": ("herba", "sensus"), "cn_name": "嗅觉", "en_name": "Smell", "mod": "Thaumic Additions"},
    "desiderium": {"color": 0xE6BE44, "components": ("spiritus", "vacuos"), "cn_name": "渴望", "en_name": "Desire", "mod": "Planar Artifice"},
    "alkimia": {"color": 0x23AC9D, "components": ("praecantatio", "aqua"), "cn_name": "炼金", "en_name": "Alchemy", "mod": "Planar Artifice"},
    "aversio": {"color": 0xC05050, "components": ("spiritus", "perditio"), "cn_name": "憎恶", "en_name": "Aversion", "mod": "Planar Artifice"},
    "spatium": {"color": 0x4B0082, "components": ("vacuos", "iter"), "cn_name": "空间", "en_name": "Space", "mod": "Planar Artifice"},
}

# Standard Minecraft 1.7.10 default 5x7 pixel font bitmaps for digits '0'-'9'
# Each row is a 5-bit mask (MSB = leftmost pixel). Used for lightweight palette count OCR.
MC_DIGIT_BITMAPS: Dict[str, Tuple[int, ...]] = {
    "0": (0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110),
    "1": (0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "2": (0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111),
    "3": (0b01110, 0b10001, 0b00001, 0b00110, 0b00001, 0b10001, 0b01110),
    "4": (0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010),
    "5": (0b11111, 0b10000, 0b11110, 0b00001, 0b00001, 0b10001, 0b01110),
    "6": (0b00110, 0b01000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110),
    "7": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000),
    "8": (0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110),
    "9": (0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00010, 0b01100),
}

# Standard Minecraft 1.7.10 Unicode font (GNU Unifont unicode_page_00.png) 6x10 digit bitmaps.
# Minecraft 1.7.10 automatically uses Unicode font whenever the game language is Chinese (zh_CN).
# Each entry is (width, rows_tuple) where each row is a `width`-bit mask (MSB = leftmost pixel).
MC_UNICODE_DIGIT_BITMAPS: Dict[str, Tuple[int, Tuple[int, ...]]] = {
    "0": (6, (0b001100, 0b010010, 0b100001, 0b100001, 0b100001, 0b100001, 0b100001, 0b100001, 0b010010, 0b001100)),
    "1": (5, (0b00100, 0b01100, 0b10100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b11111)),
    "2": (6, (0b011110, 0b100001, 0b100001, 0b000001, 0b000110, 0b001000, 0b010000, 0b100000, 0b100000, 0b111111)),
    "3": (6, (0b011110, 0b100001, 0b000001, 0b000001, 0b001110, 0b000001, 0b000001, 0b000001, 0b100001, 0b011110)),
    "4": (6, (0b000010, 0b000110, 0b001010, 0b010010, 0b100010, 0b100010, 0b111111, 0b000010, 0b000010, 0b000010)),
    "5": (6, (0b111111, 0b100000, 0b100000, 0b100000, 0b111110, 0b000001, 0b000001, 0b000001, 0b100001, 0b011110)),
    "6": (6, (0b001110, 0b010000, 0b100000, 0b100000, 0b111110, 0b100001, 0b100001, 0b100001, 0b100001, 0b011110)),
    "7": (6, (0b111111, 0b000001, 0b000010, 0b000010, 0b000100, 0b000100, 0b001000, 0b001000, 0b001000, 0b001000)),
    "8": (6, (0b011110, 0b100001, 0b100001, 0b100001, 0b011110, 0b100001, 0b100001, 0b100001, 0b100001, 0b011110)),
    "9": (6, (0b011110, 0b100001, 0b100001, 0b100001, 0b011111, 0b000001, 0b000001, 0b000001, 0b000010, 0b011100)),
}

_ARCHIVE_EXTENSIONS = (".jar", ".zip", ".mod", ".litemod")
_ZIP_MAGIC = b"PK\x03\x04"
_BASE_ASPECT_CLASS = "thaumcraft/api/aspects/Aspect"
_CANONICAL_TC4_PRIMALS = frozenset({"aer", "terra", "ignis", "aqua", "ordo", "perditio"})


# =============================================================================
# Data Models
# =============================================================================

@dataclass
class AspectDef:
    tag: str
    color: int
    components: Optional[Tuple[str, str]] = None
    cn_name: str = ""
    en_name: str = ""
    source: str = "vanilla"
    icon_path: Optional[str] = None
    texture_rel: Optional[str] = None
    precolored: bool = False

    @property
    def is_primal(self) -> bool:
        return (not self.components or len(self.components) != 2) and self.source != "addon_texture"

    @property
    def color_rgb(self) -> Tuple[int, int, int]:
        return ((self.color >> 16) & 0xFF, (self.color >> 8) & 0xFF, self.color & 0xFF)

    @property
    def color_hex(self) -> str:
        return f"#{self.color:06X}"

    @property
    def display_name(self) -> str:
        short_cn = self.cn_name.split(",")[0].strip() if self.cn_name else ""
        if short_cn:
            return f"{short_cn} ({self.tag})"
        return self.tag

    @property
    def short_cn(self) -> str:
        if self.cn_name:
            return self.cn_name.split(",")[0].strip()
        return self.en_name or self.tag


@dataclass
class AspectTemplate:
    tag: str
    color_rgb: Tuple[int, int, int]
    tinted_rgba_16: Image.Image
    # Flat 16x16 bytes/tuples for fast pure-Python scoring
    tinted_rgb: Tuple[int, ...]        # len = 256*3
    alpha: Tuple[int, ...]             # len = 256 (0..255)
    opaque_indices: Tuple[int, ...]    # pixel indices where alpha >= 40
    # Pre-composited palette templates on avg dark slot bg (34, 26, 20)
    palette_normal_rgb: Tuple[int, ...]  # alpha=1.0
    palette_faded_rgb: Tuple[int, ...]   # alpha=0.33
    # Monochrome dark board variant (alpha=0.528, rgb=(25,25,25))
    mono_alpha: Tuple[float, ...]
    # Zero-mean unit-norm luminance vector over 256 pixels for shape NCC
    shape_norm_vec: Tuple[float, ...]
    shape_norm_valid: bool
    # High-res 32x32 templates & opaque-core indices for scale >= 1.8
    tinted_rgba_32: Image.Image = field(default_factory=lambda: Image.new("RGBA", (32, 32), (0, 0, 0, 0)))
    tinted_rgb_32: Tuple[int, ...] = ()      # len = 1024*3
    alpha_32: Tuple[int, ...] = ()           # len = 1024
    mono_alpha_32: Tuple[float, ...] = ()    # len = 1024
    opaque_indices_32: Tuple[int, ...] = ()  # alpha >= 40
    core_indices_32: Tuple[int, ...] = ()    # alpha >= 225 (or fallback high-alpha for spiritus)
    core_is_strict_32: bool = True
    core_indices_16: Tuple[int, ...] = ()    # alpha >= 225 (or fallback high-alpha)
    core_is_strict_16: bool = True
    # Compact 8x8 coarse vectors for Stage-1 pruning (~4x speedup)
    coarse_rgb_8: Tuple[int, ...] = ()       # len = 64*3
    coarse_alpha_8: Tuple[int, ...] = ()     # len = 64
    coarse_core_8: Tuple[int, ...] = ()      # high-alpha 8x8 pixel indices
    coarse_core_strict_8: bool = True
    coarse_pal_norm_8: Tuple[int, ...] = ()  # len = 64*3
    coarse_pal_fade_8: Tuple[int, ...] = ()  # len = 64*3
    coarse_grad_8: Tuple[float, ...] = ()    # unit-norm 2D gradient over 8x8 alpha silhouette


# =============================================================================
# Archive Content Detection (Zero Filename Assumptions)
# =============================================================================

def is_zip_archive_candidate(path: Path) -> bool:
    """Return True if path is a file >= 1KB with a mod/archive extension OR ZIP magic bytes PK\\x03\\x04."""
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_size < 1024:
        return False
    if path.suffix.lower() in _ARCHIVE_EXTENSIONS:
        return True
    try:
        with path.open("rb") as fh:
            return fh.read(4) == _ZIP_MAGIC
    except OSError:
        return False


def is_base_thaumcraft_archive(namelist: Iterable[str]) -> bool:
    """
    Identify base Thaumcraft 4 archive strictly by internal contents:
    guiresearchtable2.png AND (Thaumcraft.class OR aer.png).
    """
    names = namelist if isinstance(namelist, set) else set(namelist)
    if "assets/thaumcraft/textures/gui/guiresearchtable2.png" not in names:
        return False
    return (
        "thaumcraft/common/Thaumcraft.class" in names
        or "assets/thaumcraft/textures/aspects/aer.png" in names
    )


def _iter_archive_files_recursive(root_dir: Path, max_depth: int = 4) -> List[Path]:
    """Recursively walk root_dir up to depth `max_depth` and collect all ZIP-candidate files."""
    found: List[Path] = []
    if not root_dir.is_dir():
        return found
    base_parts = len(root_dir.resolve().parts)
    for cur_root, dirs, files in os.walk(root_dir, followlinks=False):
        cur_path = Path(cur_root)
        depth = len(cur_path.resolve().parts) - base_parts
        if depth >= max_depth:
            dirs[:] = []
        else:
            dirs.sort()
        for fname in sorted(files):
            fpath = cur_path / fname
            if is_zip_archive_candidate(fpath):
                found.append(fpath)
    return found


# =============================================================================
# Pure-Python JVM .class Bytecode Parser (Aspect + Subclasses)
# =============================================================================

# Fixed instruction lengths (excluding opcode itself) for standard JVM opcodes.
# Variable-length opcodes (0xAA tableswitch, 0xAB lookupswitch, 0xC4 wide) handled explicitly.
_JVM_OP_LENGTHS: Dict[int, int] = {
    0x10: 1,  # bipush
    0x11: 2,  # sipush
    0x12: 1,  # ldc
    0x13: 2,  # ldc_w
    0x14: 2,  # ldc2_w
    0x15: 1, 0x16: 1, 0x17: 1, 0x18: 1, 0x19: 1,  # iload..aload
    0x36: 1, 0x37: 1, 0x38: 1, 0x39: 1, 0x3A: 1,  # istore..astore
    0x84: 2,  # iinc
    0x99: 2, 0x9A: 2, 0x9B: 2, 0x9C: 2, 0x9D: 2, 0x9E: 2,  # if*
    0x9F: 2, 0xA0: 2, 0xA1: 2, 0xA2: 2, 0xA3: 2, 0xA4: 2, 0xA5: 2, 0xA6: 2,  # if_icmp*/acmp*
    0xA7: 2, 0xA8: 2, 0xA9: 1,  # goto, jsr, ret
    0xB2: 2, 0xB3: 2, 0xB4: 2, 0xB5: 2,  # getstatic, putstatic, getfield, putfield
    0xB6: 2, 0xB7: 2, 0xB8: 2,  # invokevirtual, invokespecial, invokestatic
    0xB9: 4,  # invokeinterface
    0xBA: 4,  # invokedynamic
    0xBB: 2,  # new
    0xBC: 1,  # newarray
    0xBD: 2,  # anewarray
    0xC0: 2, 0xC1: 2,  # checkcast, instanceof
    0xC5: 3,  # multianewarray
    0xC6: 2, 0xC7: 2,  # ifnull, ifnonnull
    0xC8: 4, 0xC9: 4,  # goto_w, jsr_w
}


def _parse_constant_pool(data: bytes) -> Tuple[List[object], int]:
    """Parse JVM class constant pool. Returns (cp_list_1_indexed, next_offset)."""
    if len(data) < 10 or struct.unpack_from(">I", data, 0)[0] != 0xCAFEBABE:
        return [], -1
    cp_count = struct.unpack_from(">H", data, 8)[0]
    cp: List[object] = [None] * cp_count
    pos = 10
    i = 1
    while i < cp_count:
        if pos >= len(data):
            return [], -1
        tag = data[pos]
        pos += 1
        if tag == 1:  # Utf8
            length = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            raw = data[pos:pos + length]
            pos += length
            cp[i] = ("utf8", raw.decode("utf-8", errors="replace"))
        elif tag == 3:  # Integer
            val = struct.unpack_from(">i", data, pos)[0]
            pos += 4
            cp[i] = ("int", val)
        elif tag == 4:  # Float
            val = struct.unpack_from(">f", data, pos)[0]
            pos += 4
            cp[i] = ("float", val)
        elif tag == 5:  # Long (takes 2 slots)
            val = struct.unpack_from(">q", data, pos)[0]
            pos += 8
            cp[i] = ("long", val)
            i += 1
        elif tag == 6:  # Double (takes 2 slots)
            val = struct.unpack_from(">d", data, pos)[0]
            pos += 8
            cp[i] = ("double", val)
            i += 1
        elif tag == 7:  # Class
            idx = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            cp[i] = ("class", idx)
        elif tag == 8:  # String
            idx = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            cp[i] = ("string", idx)
        elif tag in (9, 10, 11):  # Fieldref, Methodref, InterfaceMethodref
            c_idx, nt_idx = struct.unpack_from(">HH", data, pos)
            pos += 4
            kind = {9: "fieldref", 10: "methodref", 11: "ifacemethodref"}[tag]
            cp[i] = (kind, c_idx, nt_idx)
        elif tag == 12:  # NameAndType
            n_idx, d_idx = struct.unpack_from(">HH", data, pos)
            pos += 4
            cp[i] = ("nat", n_idx, d_idx)
        elif tag == 15:  # MethodHandle
            pos += 3
            cp[i] = ("mh",)
        elif tag == 16:  # MethodType
            pos += 2
            cp[i] = ("mt",)
        elif tag in (17, 18):  # Dynamic / InvokeDynamic
            pos += 4
            cp[i] = ("indy",)
        else:
            return [], -1
        i += 1
    return cp, pos


def _cp_utf8(cp: Sequence[object], idx: int) -> str:
    if 0 < idx < len(cp) and cp[idx] and cp[idx][0] == "utf8":
        return cp[idx][1]
    return ""


def _cp_class_name(cp: Sequence[object], idx: int) -> str:
    if 0 < idx < len(cp) and cp[idx] and cp[idx][0] == "class":
        return _cp_utf8(cp, cp[idx][1])
    return ""


def _cp_member(cp: Sequence[object], idx: int) -> Tuple[str, str, str]:
    if 0 < idx < len(cp) and cp[idx] and cp[idx][0] in ("fieldref", "methodref", "ifacemethodref"):
        _, c_idx, nt_idx = cp[idx]
        cls = _cp_class_name(cp, c_idx)
        if 0 < nt_idx < len(cp) and cp[nt_idx] and cp[nt_idx][0] == "nat":
            _, n_idx, d_idx = cp[nt_idx]
            return cls, _cp_utf8(cp, n_idx), _cp_utf8(cp, d_idx)
    return "", "", ""


def _cp_const(cp: Sequence[object], idx: int) -> Tuple[str, object]:
    if 0 < idx < len(cp) and cp[idx]:
        entry = cp[idx]
        if entry[0] == "string":
            return "str", _cp_utf8(cp, entry[1])
        if entry[0] == "int":
            return "int", entry[1]
    return "other", None


def read_class_hierarchy(data: bytes) -> Tuple[str, str]:
    """Quickly parse (this_class, super_class) from a JVM .class file header."""
    try:
        cp, pos = _parse_constant_pool(data)
        if pos < 0 or pos + 6 > len(data):
            return "", ""
        this_idx = struct.unpack_from(">H", data, pos + 2)[0]
        super_idx = struct.unpack_from(">H", data, pos + 4)[0]
        return _cp_class_name(cp, this_idx), _cp_class_name(cp, super_idx)
    except (struct.error, IndexError):
        return "", ""


def _is_aspect_descriptor(desc: str, aspect_classes: Set[str]) -> bool:
    if not (desc.startswith("L") and desc.endswith(";")):
        return False
    return desc[1:-1] in aspect_classes


def parse_aspect_class_bytes(
    data: bytes,
    known_field_to_tag: Optional[Dict[str, str]] = None,
    aspect_classes: Optional[Set[str]] = None,
) -> List[Dict[str, object]]:
    """
    Scan a JVM .class file's bytecode for `new <AspectOrSubclass>` invocations and extract
    (tag, color, has_color, components, field_name, class_name, texture_rel).
    Supports:
    - Direct `thaumcraft/api/aspects/Aspect` AND any subclass in `aspect_classes` (e.g. DarkAspect)
    - `Aspect.getAspect("tag")` and `Aspect.aspects.get("tag")`
    - Cross-class static Aspect/subclass fields via `known_field_to_tag`
    """
    target_classes: Set[str] = {_BASE_ASPECT_CLASS}
    if aspect_classes:
        target_classes.update(aspect_classes)

    if not any(cls.encode("utf-8") in data for cls in target_classes):
        return []

    try:
        cp, pos = _parse_constant_pool(data)
        if pos < 0 or pos + 6 > len(data):
            return []
        this_class_idx = struct.unpack_from(">H", data, pos + 2)[0]
        super_class_idx = struct.unpack_from(">H", data, pos + 4)[0]
        this_class = _cp_class_name(cp, this_class_idx)
        super_class = _cp_class_name(cp, super_class_idx)
        if super_class in target_classes and this_class:
            target_classes.add(this_class)
        pos += 6

        # Skip interfaces
        iface_count = struct.unpack_from(">H", data, pos)[0]
        pos += 2 + iface_count * 2

        # Skip fields
        field_count = struct.unpack_from(">H", data, pos)[0]
        pos += 2
        for _ in range(field_count):
            pos += 6
            attr_count = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            for _ in range(attr_count):
                attr_len = struct.unpack_from(">I", data, pos + 2)[0]
                pos += 6 + attr_len

        # Inspect methods
        method_count = struct.unpack_from(">H", data, pos)[0]
        pos += 2
        code_blobs: List[bytes] = []
        for _ in range(method_count):
            pos += 6
            attr_count = struct.unpack_from(">H", data, pos)[0]
            pos += 2
            for _ in range(attr_count):
                name_idx = struct.unpack_from(">H", data, pos)[0]
                attr_len = struct.unpack_from(">I", data, pos + 2)[0]
                attr_start = pos + 6
                if _cp_utf8(cp, name_idx) == "Code" and attr_len >= 12:
                    code_len = struct.unpack_from(">I", data, attr_start + 4)[0]
                    code_blobs.append(data[attr_start + 8: attr_start + 8 + code_len])
                pos = attr_start + attr_len
    except (struct.error, IndexError):
        return []

    field_map: Dict[str, str] = dict(VANILLA_FIELD_TO_TAG)
    if known_field_to_tag:
        for k, v in known_field_to_tag.items():
            # Never allow non-vanilla unqualified field names (e.g. IndustrialUpgrade.ENERGY)
            # to overwrite vanilla Aspect.* field constants in VANILLA_FIELD_TO_TAG!
            if "." in k or k not in VANILLA_FIELD_TO_TAG:
                field_map[k] = v

    results: List[Dict[str, object]] = []

    for code in code_blobs:
        tokens: List[Tuple[int, int, object]] = []  # (pc, op, arg)
        pc = 0
        n = len(code)
        while pc < n:
            op = code[pc]
            arg: object = None
            step = 1
            if op == 0xAA:  # tableswitch
                pad = (4 - ((pc + 1) % 4)) % 4
                base = pc + 1 + pad
                if base + 12 > n:
                    break
                low, high = struct.unpack_from(">ii", code, base + 4)
                step = 1 + pad + 12 + max(0, high - low + 1) * 4
            elif op == 0xAB:  # lookupswitch
                pad = (4 - ((pc + 1) % 4)) % 4
                base = pc + 1 + pad
                if base + 8 > n:
                    break
                npairs = struct.unpack_from(">i", code, base + 4)[0]
                step = 1 + pad + 8 + max(0, npairs) * 8
            elif op == 0xC4:  # wide
                if pc + 1 >= n:
                    break
                wop = code[pc + 1]
                step = 6 if wop == 0x84 else 4
            else:
                extra = _JVM_OP_LENGTHS.get(op, 0)
                if pc + 1 + extra > n:
                    break
                if extra == 1:
                    arg = struct.unpack_from(">b" if op == 0x10 else ">B", code, pc + 1)[0]
                elif extra == 2:
                    arg = struct.unpack_from(">h" if op == 0x11 else ">H", code, pc + 1)[0]
                elif extra == 4 and op in (0xB9, 0xBA):
                    arg = struct.unpack_from(">H", code, pc + 1)[0]
                step = 1 + extra
            tokens.append((pc, op, arg))
            pc += step

        i = 0
        ntok = len(tokens)
        while i < ntok:
            _, op, arg = tokens[i]
            if op == 0xBB and _cp_class_name(cp, int(arg)) in target_classes:
                new_cls = _cp_class_name(cp, int(arg))
                tag_str: Optional[str] = None
                color_val: Optional[int] = None
                pending_ints: List[int] = []
                in_color_ctor = False
                color_ctor_ints: List[int] = []
                after_color_arg = False
                comp_refs: List[str] = []
                res_strings: List[str] = []
                in_resloc = False
                in_array = False
                init_found = False

                j = i + 1
                while j < ntok and j < i + 95:
                    _, jop, jarg = tokens[j]
                    if jop == 0xBB:
                        cls = _cp_class_name(cp, int(jarg))
                        if cls == "net/minecraft/util/ResourceLocation":
                            if color_val is None and pending_ints:
                                color_val = pending_ints[0] & 0xFFFFFF
                                pending_ints.clear()
                            after_color_arg = True
                            in_resloc = True
                            in_array = False
                        elif cls == "java/awt/Color":
                            in_color_ctor = True
                            color_ctor_ints = []
                        elif cls in target_classes:
                            break  # Separate Aspect allocation without matching init
                    elif jop == 0x01:  # aconst_null (e.g. primal Aspect(tag, color, null, resloc, blend))
                        if tag_str is not None and not in_array and not in_resloc:
                            if color_val is None and pending_ints:
                                color_val = pending_ints[0] & 0xFFFFFF
                                pending_ints.clear()
                            after_color_arg = True
                    elif jop in (0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08):  # iconst_m1 .. iconst_5
                        ival = jop - 0x03
                        if in_color_ctor:
                            color_ctor_ints.append(ival)
                        elif tag_str is not None and color_val is None and not in_array and not in_resloc and not after_color_arg:
                            # Do not capture the array length pushed immediately before `anewarray Aspect`!
                            if j + 1 < ntok and tokens[j + 1][1] == 0xBD:
                                if pending_ints:
                                    color_val = pending_ints[-1] & 0xFFFFFF
                                    pending_ints.clear()
                            else:
                                pending_ints.append(ival)
                    elif jop in (0x12, 0x13):  # ldc / ldc_w
                        ckind, cval = _cp_const(cp, int(jarg))
                        if ckind == "str" and isinstance(cval, str):
                            if in_resloc:
                                res_strings.append(cval)
                            elif tag_str is None and not in_array and not in_color_ctor:
                                tag_str = cval.lower().strip()
                        elif ckind == "int" and isinstance(cval, int):
                            if in_color_ctor:
                                color_ctor_ints.append(int(cval))
                            elif tag_str is not None and color_val is None and not in_resloc and not in_array and not after_color_arg:
                                if j + 1 < ntok and tokens[j + 1][1] == 0xBD:
                                    if pending_ints:
                                        color_val = pending_ints[-1] & 0xFFFFFF
                                        pending_ints.clear()
                                else:
                                    pending_ints.append(int(cval))
                    elif jop in (0x10, 0x11):  # bipush / sipush
                        ival = int(jarg)
                        if in_color_ctor:
                            color_ctor_ints.append(ival)
                        elif tag_str is not None and color_val is None and not in_array and not in_resloc and not after_color_arg:
                            if j + 1 < ntok and tokens[j + 1][1] == 0xBD:
                                if pending_ints:
                                    color_val = pending_ints[-1] & 0xFFFFFF
                                    pending_ints.clear()
                            else:
                                pending_ints.append(ival)
                    elif jop == 0xBD:  # anewarray
                        if color_val is None and pending_ints:
                            color_val = pending_ints[-1] & 0xFFFFFF
                            pending_ints.clear()
                        after_color_arg = True
                        if _cp_class_name(cp, int(jarg)) in target_classes:
                            in_array = True
                    elif jop == 0xB2:  # getstatic
                        fcls, fname, fdesc = _cp_member(cp, int(jarg))
                        if in_array and _is_aspect_descriptor(fdesc, target_classes):
                            # Vanilla Aspect.* static fields ALWAYS resolve from VANILLA_FIELD_TO_TAG first!
                            if fcls == _BASE_ASPECT_CLASS and fname in VANILLA_FIELD_TO_TAG:
                                mapped = VANILLA_FIELD_TO_TAG[fname]
                            else:
                                mapped = (
                                    field_map.get(f"{fcls}.{fname}")
                                    or field_map.get(fname)
                                    or fname.lower()
                                )
                            comp_refs.append(mapped)
                    elif jop == 0xB8:  # invokestatic e.g. Helpers.convertRGBcolorToInt(r,g,b) or Aspect.getAspect("ignis")
                        mcls, mname, mdesc = _cp_member(cp, int(jarg))
                        if (
                            tag_str is not None
                            and color_val is None
                            and not in_array
                            and not in_resloc
                            and not after_color_arg
                            and mdesc == "(III)I"
                            and len(pending_ints) >= 3
                            and (
                                "rgb" in mname.lower()
                                or "color" in mname.lower()
                                or "color" in mcls.lower()
                                or "rgb" in mcls.lower()
                            )
                        ):
                            r_c, g_c, b_c = pending_ints[-3], pending_ints[-2], pending_ints[-1]
                            color_val = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
                            pending_ints.clear()
                            after_color_arg = True
                        elif in_array and mname == "getAspect" and (mcls in target_classes or "aspect" in mcls.lower()):
                            for back in (1, 2):
                                if j - back >= 0 and tokens[j - back][1] in (0x12, 0x13):
                                    ck, cv = _cp_const(cp, int(tokens[j - back][2]))
                                    if ck == "str" and isinstance(cv, str):
                                        comp_refs.append(cv.lower().strip())
                                        break
                    elif jop in (0xB6, 0xB9):  # invokevirtual / invokeinterface e.g. Aspect.aspects.get("ignis")
                        mcls, mname, _mdesc = _cp_member(cp, int(jarg))
                        if in_array and mname == "get" and ("Map" in mcls or "HashMap" in mcls or "aspects" in mcls.lower()):
                            for back in (1, 2):
                                if j - back >= 0 and tokens[j - back][1] in (0x12, 0x13):
                                    ck, cv = _cp_const(cp, int(tokens[j - back][2]))
                                    if ck == "str" and isinstance(cv, str):
                                        comp_refs.append(cv.lower().strip())
                                        break
                    elif jop == 0xB7:  # invokespecial
                        mcls, mname, mdesc = _cp_member(cp, int(jarg))
                        if mcls == "net/minecraft/util/ResourceLocation" and mname == "<init>":
                            in_resloc = False
                        elif mcls == "java/awt/Color" and mname == "<init>":
                            in_color_ctor = False
                            if color_val is None:
                                if mdesc in ("(III)V", "(IIII)V") and len(color_ctor_ints) >= 3:
                                    r_c, g_c, b_c = color_ctor_ints[0], color_ctor_ints[1], color_ctor_ints[2]
                                    color_val = ((r_c & 0xFF) << 16) | ((g_c & 0xFF) << 8) | (b_c & 0xFF)
                                    after_color_arg = True
                                elif mdesc in ("(I)V", "(IZ)V") and len(color_ctor_ints) >= 1:
                                    color_val = color_ctor_ints[0] & 0xFFFFFF
                                    after_color_arg = True
                            color_ctor_ints.clear()
                            pending_ints.clear()
                        elif mcls in target_classes and mname == "<init>":
                            # Only treat as outer constructor completion if matching our new_cls or base Aspect
                            if mcls == new_cls or mcls == _BASE_ASPECT_CLASS:
                                if color_val is None and pending_ints:
                                    color_val = pending_ints[0] & 0xFFFFFF
                                    pending_ints.clear()
                                init_found = True
                                field_name = None
                                if j + 1 < ntok and tokens[j + 1][1] == 0xB3:
                                    pcls, pname, pdesc = _cp_member(cp, int(tokens[j + 1][2]))
                                    if _is_aspect_descriptor(pdesc, target_classes):
                                        field_name = pname
                                        if tag_str:
                                            field_map[f"{pcls}.{pname}"] = tag_str
                                            if pcls == _BASE_ASPECT_CLASS or pname not in VANILLA_FIELD_TO_TAG:
                                                field_map[pname] = tag_str
                                if tag_str and re.fullmatch(r"[a-z][a-z0-9_]{1,28}", tag_str):
                                    comps = (comp_refs[0], comp_refs[1]) if len(comp_refs) >= 2 else None
                                    tex_rel = None
                                    if len(res_strings) == 2:
                                        tex_rel = f"assets/{res_strings[0]}/{res_strings[1]}"
                                    elif len(res_strings) == 1 and ":" in res_strings[0]:
                                        dom, pth = res_strings[0].split(":", 1)
                                        tex_rel = f"assets/{dom}/{pth}"
                                    results.append({
                                        "tag": tag_str,
                                        "color": color_val if color_val is not None else 0xFFFFFF,
                                        "has_color": color_val is not None,
                                        "components": comps,
                                        "field_name": field_name,
                                        "class_name": this_class,
                                        "aspect_class": new_cls,
                                        "texture_rel": tex_rel,
                                    })
                                i = j
                                break
                    j += 1
                if not init_found:
                    i += 1
                    continue
            i += 1

    return results


# =============================================================================
# Image & Template Helpers (Zero Deprecation Warnings, Pure Pillow)
# =============================================================================

def is_image_precolored(raw_rgba: Image.Image) -> bool:
    """
    Detect whether an aspect icon PNG is already pre-colored (saturated RGB) vs grayscale.
    Grayscale TC4 aspect icons have R==G==B across opaque pixels; pre-colored addon PNGs have
    significant channel spread and should not be double-tinted when bytecode gives no tint / 0xFFFFFF.
    """
    im = raw_rgba.convert("RGBA")
    b = im.tobytes()
    total = 0
    spread_sum = 0
    sat_cnt = 0
    for i in range(0, len(b), 4):
        if b[i + 3] < 40:
            continue
        r, g, bl = b[i], b[i + 1], b[i + 2]
        sp = max(r, g, bl) - min(r, g, bl)
        total += 1
        spread_sum += sp
        if sp >= 24:
            sat_cnt += 1
    if total == 0:
        return False
    return (spread_sum / total) >= 12.0 or (sat_cnt / total) >= 0.15


def tint_aspect_icon(raw_rgba: Image.Image, color_rgb: Tuple[int, int, int], size: int = 16) -> Image.Image:
    """
    Reproduce TC4 UtilsFX.drawTag OpenGL tinting:
    out_rgb = (tex_rgb * aspect_color_rgb) // 255, preserving alpha.
    """
    img = raw_rgba.convert("RGBA")
    if img.size != (size, size):
        resample = Image.Resampling.BOX if (img.width >= size and img.height >= size) else Image.Resampling.BILINEAR
        img = img.resize((size, size), resample)
    cr, cg, cb = color_rgb
    if cr == 255 and cg == 255 and cb == 255:
        return img
    src = img.tobytes()
    out = bytearray(len(src))
    for i in range(0, len(src), 4):
        out[i] = (src[i] * cr) // 255
        out[i + 1] = (src[i + 1] * cg) // 255
        out[i + 2] = (src[i + 2] * cb) // 255
        out[i + 3] = src[i + 3]
    return Image.frombytes("RGBA", (size, size), bytes(out))


def alpha_composite_rgb_bytes(
    fg_rgb: Sequence[int],
    fg_alpha: Sequence[int],
    bg_rgb: Sequence[int],
    alpha_scale: float = 1.0,
) -> Tuple[int, ...]:
    """Blend fg over bg using GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA with optional alpha_scale."""
    n = len(fg_alpha)
    out = [0] * (n * 3)
    inv255 = alpha_scale / 255.0
    for idx in range(n):
        a = fg_alpha[idx] * inv255
        if a > 1.0:
            a = 1.0
        ia = 1.0 - a
        b3 = idx * 3
        out[b3] = int(fg_rgb[b3] * a + bg_rgb[b3] * ia + 0.5)
        out[b3 + 1] = int(fg_rgb[b3 + 1] * a + bg_rgb[b3 + 1] * ia + 0.5)
        out[b3 + 2] = int(fg_rgb[b3 + 2] * a + bg_rgb[b3 + 2] * ia + 0.5)
    return tuple(out)


def _compute_shape_norm_vec(rgb: Sequence[int], alpha: Sequence[int]) -> Tuple[Tuple[float, ...], bool]:
    """Compute zero-mean unit-norm intensity vector of the icon silhouette."""
    vals = [
        (0.299 * rgb[i * 3] + 0.587 * rgb[i * 3 + 1] + 0.114 * rgb[i * 3 + 2]) * (alpha[i] / 255.0)
        for i in range(len(alpha))
    ]
    mean = sum(vals) / len(vals)
    centered = [v - mean for v in vals]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm < 1e-4:
        return tuple(0.0 for _ in centered), False
    inv = 1.0 / norm
    return tuple(v * inv for v in centered), True


def _select_core_indices(alpha: Sequence[int], strict_thresh: int, min_count: int) -> Tuple[Tuple[int, ...], bool]:
    """
    Pick strictly opaque core pixel indices (`alpha >= strict_thresh`), where OpenGL blending
    yields pure icon color immune to pulsing orb / parchment bleed-through.
    Gracefully falls back to top high-alpha pixels for ghostly semi-transparent icons (e.g. spiritus).
    """
    strict = [i for i, a in enumerate(alpha) if a >= strict_thresh]
    if len(strict) >= min_count:
        return tuple(strict), True
    max_a = max(alpha) if alpha else 0
    if max_a < 20:
        return (), False
    fb_thresh = max(45, int(max_a * 0.72))
    fb = [i for i, a in enumerate(alpha) if a >= fb_thresh]
    if len(fb) < min_count:
        ranked = sorted(range(len(alpha)), key=lambda idx: alpha[idx], reverse=True)
        fb = [idx for idx in ranked[:min_count] if alpha[idx] >= 25]
    return tuple(fb), False


def _compute_2d_grad_unit(vals: Sequence[float], sz: int) -> Tuple[float, ...]:
    """Compute unit-normalized 2D central-difference gradient vector [gx..., gy...] of a sz x sz grid."""
    g: List[float] = []
    sq = 0.0
    for y in range(sz):
        row = y * sz
        ym = max(0, y - 1) * sz
        yp = min(sz - 1, y + 1) * sz
        for x in range(sz):
            xm = max(0, x - 1)
            xp = min(sz - 1, x + 1)
            gx = vals[row + xp] - vals[row + xm]
            gy = vals[yp + x] - vals[ym + x]
            g.append(gx)
            g.append(gy)
            sq += gx * gx + gy * gy
    if sq < 1e-6:
        return tuple(0.0 for _ in g)
    inv = 1.0 / math.sqrt(sq)
    return tuple(v * inv for v in g)


# =============================================================================
# AssetsManager
# =============================================================================

class AssetsManager:
    """Manages TC4 vanilla + addon mod aspect definitions, GUI textures, and multi-res vision templates."""

    def __init__(self, base_dir: Optional[str] = None, resource_dir: Optional[str] = None):
        self.base_dir = Path(base_dir) if base_dir else get_writable_data_dir()
        self.resource_dir = Path(resource_dir) if resource_dir else get_resource_dir()
        self.cache_dir = self.base_dir / "cache"
        self.tex_dir = self.cache_dir / "textures"
        self.aspect_icon_dir = self.tex_dir / "aspects"
        self.addon_icon_dir = self.cache_dir / "addons" / "aspects"
        self.bundled_dir = self.resource_dir / "bundled_assets"
        self.bundled_tex_dir = self.bundled_dir / "textures"
        self.bundled_aspect_icon_dir = self.bundled_tex_dir / "aspects"
        self.custom_aspects_path = self.base_dir / "custom_aspects.json"

        self.aspects: Dict[str, AspectDef] = {}
        self.templates: Dict[str, AspectTemplate] = {}
        self.vanilla_count: int = 0
        self.addon_count: int = 0
        self.loaded_thaumcraft_jar: Optional[str] = None
        self.scanned_mods_dir: Optional[str] = None

        # Core GUI textures (PIL Images, RGBA)
        self.gui_research_table: Optional[Image.Image] = None
        self.parchment3: Optional[Image.Image] = None
        self.hex1_16: Optional[Image.Image] = None
        self.hex1_32: Optional[Image.Image] = None
        self.hex1_alpha_16: Tuple[int, ...] = ()
        self.hex1_alpha_32: Tuple[int, ...] = ()
        self.hex2_16: Optional[Image.Image] = None
        self.hex2_32: Optional[Image.Image] = None
        self.hex2_rgb_16: Tuple[int, ...] = ()
        self.hex2_alpha_16: Tuple[int, ...] = ()
        self.hex2_rgb_32: Tuple[int, ...] = ()
        self.hex2_alpha_32: Tuple[int, ...] = ()
        self.unknown_16: Optional[Image.Image] = None
        self.unknown_32: Optional[Image.Image] = None
        self.particles_orb_16: Optional[Image.Image] = None
        self.particles_orb_32: Optional[Image.Image] = None
        self.particles_orb_frames_32: List[Image.Image] = []  # 8 animated frames (row 8, cols 8..15)
        self.particles_sparkle_frames_32: List[Image.Image] = []  # 16 animated bonus sparkle frames (row 5, cols 0..15)
        # Union alpha masks of the 16-frame TC4 bonus sparkle drawn at (slot_x - 4, slot_y - 4) size 16x16:
        # self (on bonus slot), bottom spillover (into row-1), right spillover (into col-1), corner spillover (into col-1,row-1)
        self.sparkle_self_alpha_16: Tuple[int, ...] = ()
        self.sparkle_self_alpha_32: Tuple[int, ...] = ()
        self.sparkle_top_spill_alpha_16: Tuple[int, ...] = ()
        self.sparkle_top_spill_alpha_32: Tuple[int, ...] = ()
        self.sparkle_left_spill_alpha_16: Tuple[int, ...] = ()
        self.sparkle_left_spill_alpha_32: Tuple[int, ...] = ()
        self.sparkle_corner_spill_alpha_16: Tuple[int, ...] = ()
        self.sparkle_corner_spill_alpha_32: Tuple[int, ...] = ()
        self.script_png: Optional[Image.Image] = None

        # Cached arrow templates (24x8 RGB tuples) from guiresearchtable2.png
        self.left_arrow_on_rgb: Tuple[int, ...] = ()
        self.left_arrow_off_rgb: Tuple[int, ...] = ()
        self.right_arrow_on_rgb: Tuple[int, ...] = ()
        self.right_arrow_off_rgb: Tuple[int, ...] = ()
        self.palette_slot_bg_rgb: Tuple[int, ...] = ()  # 16x16 avg slot bg
        self.palette_slot_bg_8: Tuple[int, ...] = ()    # 8x8 avg slot bg

    # -------------------------------------------------------------------------
    # Content-Based Discovery & Extraction (Zero Filename Assumptions)
    # -------------------------------------------------------------------------

    def find_default_thaumcraft_jar(self) -> Optional[Path]:
        """
        Locate a base Thaumcraft 4 archive in relative local folders purely by internal ZIP content
        (zero filename or hardcoded absolute path assumptions).
        """
        search_dirs = [
            self.base_dir.parent / "libs",
            self.base_dir,
        ]
        seen: Set[Path] = set()
        for folder in search_dirs:
            if not folder.is_dir():
                continue
            for entry in sorted(folder.iterdir()):
                if not entry.is_file() or entry in seen:
                    continue
                seen.add(entry)
                if not is_zip_archive_candidate(entry):
                    continue
                try:
                    with zipfile.ZipFile(entry, "r") as zf:
                        if is_base_thaumcraft_archive(zf.namelist()):
                            return entry
                except (zipfile.BadZipFile, OSError):
                    continue
        return None

    def find_base_thaumcraft_in_dir(self, root_dir: Path, max_depth: int = 4) -> Optional[Path]:
        """Locate a base Thaumcraft 4 archive recursively inside `root_dir` by content signature."""
        for entry in _iter_archive_files_recursive(root_dir, max_depth=max_depth):
            try:
                with zipfile.ZipFile(entry, "r") as zf:
                    if is_base_thaumcraft_archive(zf.namelist()):
                        return entry
            except (zipfile.BadZipFile, OSError):
                continue
        return None

    def load_all(
        self,
        thaumcraft_jar: Optional[str] = None,
        mods_dir: Optional[str] = None,
    ) -> Tuple[int, int]:
        """
        Load vanilla TC4 assets (extracting from base TC4 archive if available),
        optionally recursively scan a mod directory (preferring base TC4 inside mods_dir when present!),
        merge custom_aspects.json, and build 32x32/16x16/8x8 templates.
        Returns (vanilla_count, addon_count).
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.aspect_icon_dir.mkdir(parents=True, exist_ok=True)
        self.addon_icon_dir.mkdir(parents=True, exist_ok=True)

        self.aspects.clear()
        self.templates.clear()
        self.loaded_thaumcraft_jar = None

        jar_path: Optional[Path] = None
        if thaumcraft_jar:
            cand = Path(thaumcraft_jar)
            if cand.is_file():
                jar_path = cand
        elif mods_dir and os.path.isdir(mods_dir):
            # Prefer server/pack-specific base Thaumcraft jar inside mods_dir first!
            jar_path = self.find_base_thaumcraft_in_dir(Path(mods_dir))
            if jar_path is None:
                jar_path = self.find_default_thaumcraft_jar()
        else:
            jar_path = self.find_default_thaumcraft_jar()

        if jar_path and jar_path.is_file():
            self._extract_thaumcraft_jar(jar_path)
            self.loaded_thaumcraft_jar = str(jar_path)
        else:
            self._load_vanilla_from_cache_or_fallback()

        # Recursively scan mod directory if specified (may also discover renamed base TC4 jar!)
        if mods_dir and os.path.isdir(mods_dir):
            self.scan_mods_directory(mods_dir, _rebuild=False)

        self.vanilla_count = sum(1 for a in self.aspects.values() if a.source == "vanilla")

        # Merge user custom_aspects.json
        self._load_custom_aspects()

        # Load core GUI textures & synthesize all multi-resolution aspect templates
        self._load_gui_textures()
        self._rebuild_templates()

        self.addon_count = sum(1 for a in self.aspects.values() if a.source != "vanilla")
        return self.vanilla_count, self.addon_count

    def _extract_thaumcraft_jar(self, jar_path: Path) -> None:
        zh_names: Dict[str, str] = {}
        en_names: Dict[str, str] = {}
        parsed_aspects: List[Dict[str, object]] = []

        with zipfile.ZipFile(jar_path, "r") as zf:
            names = set(zf.namelist())

            # 1. Parse Aspect.class bytecode directly
            if "thaumcraft/api/aspects/Aspect.class" in names:
                parsed_aspects = parse_aspect_class_bytes(
                    zf.read("thaumcraft/api/aspects/Aspect.class")
                )

            # 2. Parse language files
            if "assets/thaumcraft/lang/zh_CN.lang" in names:
                zh_names = self._parse_lang_bytes(zf.read("assets/thaumcraft/lang/zh_CN.lang"))
            if "assets/thaumcraft/lang/en_US.lang" in names:
                en_names = self._parse_lang_bytes(zf.read("assets/thaumcraft/lang/en_US.lang"))

            # 3. Extract core GUI textures
            gui_files = {
                "assets/thaumcraft/textures/gui/guiresearchtable2.png": self.tex_dir / "guiresearchtable2.png",
                "assets/thaumcraft/textures/misc/parchment3.png": self.tex_dir / "parchment3.png",
                "assets/thaumcraft/textures/gui/hex1.png": self.tex_dir / "hex1.png",
                "assets/thaumcraft/textures/gui/hex2.png": self.tex_dir / "hex2.png",
                "assets/thaumcraft/textures/aspects/_unknown.png": self.aspect_icon_dir / "_unknown.png",
                "assets/thaumcraft/textures/misc/particles.png": self.tex_dir / "particles.png",
                "assets/thaumcraft/textures/misc/script.png": self.tex_dir / "script.png",
            }
            for src_entry, dst_path in gui_files.items():
                if src_entry in names:
                    dst_path.parent.mkdir(parents=True, exist_ok=True)
                    dst_path.write_bytes(zf.read(src_entry))

            # 4. Extract all aspect icons (normalize to RGBA PNG)
            for entry in names:
                if entry.startswith("assets/thaumcraft/textures/aspects/") and entry.endswith(".png"):
                    fname = Path(entry).name
                    dst = self.aspect_icon_dir / fname
                    raw = zf.read(entry)
                    try:
                        im = Image.open(io.BytesIO(raw)).convert("RGBA")
                        im.save(dst, format="PNG")
                    except Exception:
                        dst.write_bytes(raw)

        # Build vanilla AspectDef table (preferring live bytecode parse, falling back to verified table)
        fallback_map = {t: (c, comps, cn, en) for (t, c, comps, cn, en) in VANILLA_ASPECTS_FALLBACK}
        if len(parsed_aspects) >= 48:
            for item in parsed_aspects:
                tag = str(item["tag"])
                fb = fallback_map.get(tag)
                color = int(item["color"])
                comps = item["components"]
                if comps is not None:
                    comps = (str(comps[0]), str(comps[1]))
                cn = zh_names.get(tag) or (fb[2] if fb else "")
                en = en_names.get(tag) or (fb[3] if fb else tag.capitalize())
                icon_file = self.aspect_icon_dir / f"{tag}.png"
                self.aspects[tag] = AspectDef(
                    tag=tag,
                    color=color,
                    components=comps,
                    cn_name=cn,
                    en_name=en,
                    source="vanilla",
                    icon_path=str(icon_file) if icon_file.is_file() else None,
                )
        else:
            for tag, color, comps, cn_def, en_def in VANILLA_ASPECTS_FALLBACK:
                icon_file = self.aspect_icon_dir / f"{tag}.png"
                self.aspects[tag] = AspectDef(
                    tag=tag,
                    color=color,
                    components=comps,
                    cn_name=zh_names.get(tag) or cn_def,
                    en_name=en_names.get(tag) or en_def,
                    source="vanilla",
                    icon_path=str(icon_file) if icon_file.is_file() else None,
                )

        self._save_cache_manifest()

    def _resolve_vanilla_icon(self, filename: str) -> Optional[Path]:
        cand_cache = self.aspect_icon_dir / filename
        if cand_cache.is_file():
            return cand_cache
        cand_bundled = self.bundled_aspect_icon_dir / filename
        if cand_bundled.is_file():
            return cand_bundled
        return None

    def _resolve_gui_tex(self, filename: str) -> Optional[Path]:
        cand_cache = self.tex_dir / filename
        if cand_cache.is_file():
            return cand_cache
        cand_bundled = self.bundled_tex_dir / filename
        if cand_bundled.is_file():
            return cand_bundled
        return None

    def _load_vanilla_from_cache_or_fallback(self) -> None:
        manifest_candidates = [
            (self.cache_dir / "vanilla_manifest.json", False),
            (self.bundled_dir / "vanilla_manifest.json", True),
        ]
        for manifest_path, is_bundled in manifest_candidates:
            if manifest_path.is_file():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    self.aspects.clear()
                    for tag, info in data.items():
                        icon_file = self._resolve_vanilla_icon(f"{tag}.png")
                        comps = tuple(info["components"]) if info.get("components") else None
                        self.aspects[tag] = AspectDef(
                            tag=tag,
                            color=int(info["color"]),
                            components=comps,
                            cn_name=info.get("cn_name", ""),
                            en_name=info.get("en_name", tag.capitalize()),
                            source="vanilla",
                            icon_path=str(icon_file) if icon_file else None,
                        )
                    if len(self.aspects) >= 48:
                        if is_bundled and not self.loaded_thaumcraft_jar:
                            self.loaded_thaumcraft_jar = "内置原版资源 (TC4.2.3.5)"
                        return
                except Exception:
                    pass

        for tag, color, comps, cn_def, en_def in VANILLA_ASPECTS_FALLBACK:
            icon_file = self._resolve_vanilla_icon(f"{tag}.png")
            self.aspects[tag] = AspectDef(
                tag=tag,
                color=color,
                components=comps,
                cn_name=cn_def,
                en_name=en_def,
                source="vanilla",
                icon_path=str(icon_file) if icon_file else None,
            )
        if not self.loaded_thaumcraft_jar and (self.bundled_tex_dir / "guiresearchtable2.png").is_file():
            self.loaded_thaumcraft_jar = "内置原版资源 (TC4.2.3.5)"

    def _save_cache_manifest(self) -> None:
        manifest = {}
        for tag, ad in self.aspects.items():
            if ad.source == "vanilla":
                manifest[tag] = {
                    "color": ad.color,
                    "components": list(ad.components) if ad.components else None,
                    "cn_name": ad.cn_name,
                    "en_name": ad.en_name,
                }
        (self.cache_dir / "vanilla_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _parse_lang_bytes(raw: bytes) -> Dict[str, str]:
        out: Dict[str, str] = {}
        text = raw.decode("utf-8", errors="replace")
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k.startswith("tc.aspect.") and not k.startswith("tc.aspect.help."):
                tag = k[len("tc.aspect."):].strip().lower()
                if tag and tag not in ("primal", "unknown"):
                    out[tag] = v
        return out

    # -------------------------------------------------------------------------
    # Content-Based Recursive Addon & Renamed-TC4 Scanner
    # -------------------------------------------------------------------------

    @staticmethod
    def _match_addon_texture_tag(entry_low: str) -> Optional[Tuple[str, int]]:
        """
        Check whether a ZIP entry path looks like an aspect icon PNG under assets/*/textures/.
        Returns (normalized_tag, priority) where higher priority means a canonical aspects/ folder,
        or None if not an aspect texture.
        """
        if not (entry_low.startswith("assets/") and entry_low.endswith(".png")):
            return None
        if "/textures/" not in entry_low:
            return None
        # Exclude vanilla thaumcraft textures handled separately
        if entry_low.startswith("assets/thaumcraft/textures/aspects/"):
            return None
        after_tex = entry_low.split("/textures/", 1)[1]
        parts = after_tex.split("/")
        fname = parts[-1]
        stem = fname[:-4]
        parent_dirs = parts[:-1]

        in_aspect_dir = any("aspect" in seg for seg in parent_dirs)
        has_aspect_prefix = stem.startswith("aspect_")

        if not in_aspect_dir and not has_aspect_prefix:
            return None

        # Skip GUI sheets / non-icon helpers inside aspect folders
        if stem.startswith("_") or stem in ("back", "unknown", "empty", "bg", "frame", "gui"):
            return None

        norm = stem[len("aspect_"):] if stem.startswith("aspect_") else stem
        if not norm or not re.fullmatch(r"[a-z][a-z0-9_]{1,28}", norm):
            return None

        if "/textures/aspects/" in entry_low and not has_aspect_prefix:
            prio = 3
        elif in_aspect_dir:
            prio = 2
        else:
            prio = 1
        return norm, prio

    def scan_mods_directory(self, mods_dir: str, _rebuild: bool = True) -> List[AspectDef]:
        """
        Recursively scan `mods_dir` (up to depth 4) for all ZIP-format mod archives
        (matching .jar/.zip/.mod/.litemod OR ZIP magic bytes PK\\x03\\x04, regardless of filename).
        - Automatically detects & extracts base Thaumcraft 4 strictly by internal archive contents.
        - Never skips addon archives that shade thaumcraft/api/aspects/Aspect.class.
        - Runs 2-pass transitive Aspect-subclass discovery + bytecode parsing + broad texture matching
          + pre-colored vs grayscale auto-detection.
        """
        self.scanned_mods_dir = mods_dir
        self.addon_icon_dir.mkdir(parents=True, exist_ok=True)
        discovered: List[AspectDef] = []

        mods_path = Path(mods_dir)
        if not mods_path.is_dir():
            return discovered

        archive_files = _iter_archive_files_recursive(mods_path, max_depth=4)

        all_zh: Dict[str, str] = {}
        all_en: Dict[str, str] = {}
        all_bytecode: Dict[str, Dict[str, object]] = {}
        # Separate icon pools so claimed / leftover PNGs in bytecode jars NEVER spawn ghost primals!
        bc_icon_blobs: Dict[str, Tuple[int, bytes]] = {}            # tag -> (priority, png_bytes) for bytecode-defined tags
        texture_only_blobs: Dict[str, Tuple[int, Path, str, bytes]] = {}  # tag -> (priority, jar, entry_low, png_bytes)
        explicit_tex_blobs: Dict[str, bytes] = {}
        claimed_tex_paths: Set[Tuple[Path, str]] = set()
        known_field_map: Dict[str, str] = dict(VANILLA_FIELD_TO_TAG)
        global_aspect_classes: Set[str] = {_BASE_ASPECT_CLASS}

        for jar in archive_files:
            try:
                with zipfile.ZipFile(jar, "r") as zf:
                    namelist = zf.namelist()
                    name_set = set(namelist)

                    # Detect base Thaumcraft 4 strictly by internal contents (even if renamed!)
                    if is_base_thaumcraft_archive(name_set):
                        if not self.loaded_thaumcraft_jar:
                            self._extract_thaumcraft_jar(jar)
                            self.loaded_thaumcraft_jar = str(jar)
                        continue

                    jar_tex_map: Dict[str, bytes] = {}
                    jar_icon_blobs: Dict[str, Tuple[int, str, bytes]] = {}  # norm_tag -> (prio, entry_low, blob)
                    class_entries: List[str] = []

                    # Collect lang, textures, and candidate .class entries
                    for entry in namelist:
                        low = entry.lower()
                        if low.endswith("zh_cn.lang"):
                            all_zh.update(self._parse_lang_bytes(zf.read(entry)))
                        elif low.endswith("en_us.lang"):
                            all_en.update(self._parse_lang_bytes(zf.read(entry)))
                        elif low.startswith("assets/") and low.endswith(".png"):
                            tex_match = self._match_addon_texture_tag(low)
                            if tex_match is not None:
                                norm_tag, prio = tex_match
                                blob = zf.read(entry)
                                jar_tex_map[low] = blob
                                prev = jar_icon_blobs.get(norm_tag)
                                if prev is None or prio >= prev[0]:
                                    jar_icon_blobs[norm_tag] = (prio, low, blob)
                            elif "aspect" in low:
                                jar_tex_map[low] = zf.read(entry)
                        elif low.endswith(".class"):
                            # Only skip the exact shaded vanilla API Aspect.class entry, NEVER the whole jar!
                            if low == "thaumcraft/api/aspects/aspect.class":
                                continue
                            class_entries.append(entry)

                    # Fast 2-pass .class scan inside this archive:
                    # Pass 1: discover all subclasses of Aspect (transitively)
                    jar_aspect_classes: Set[str] = set(global_aspect_classes)
                    candidate_class_bytes: Dict[str, bytes] = {}
                    raw_all_classes: List[Tuple[str, bytes]] = []

                    # First read classes referencing any known aspect class
                    needles = [c.encode("utf-8") for c in jar_aspect_classes]
                    for ce in class_entries:
                        raw_cls = zf.read(ce)
                        if any(nd in raw_cls for nd in needles):
                            candidate_class_bytes[ce] = raw_cls
                            this_c, super_c = read_class_hierarchy(raw_cls)
                            if this_c and super_c in jar_aspect_classes:
                                jar_aspect_classes.add(this_c)
                        else:
                            raw_all_classes.append((ce, raw_cls))

                    # Transitive closure if new subclasses were discovered in this jar
                    while True:
                        new_subs = jar_aspect_classes - global_aspect_classes
                        if not new_subs:
                            break
                        sub_needles = [c.encode("utf-8") for c in new_subs]
                        added_any = False
                        remaining: List[Tuple[str, bytes]] = []
                        for ce, raw_cls in raw_all_classes:
                            if any(nd in raw_cls for nd in sub_needles):
                                candidate_class_bytes[ce] = raw_cls
                                this_c, super_c = read_class_hierarchy(raw_cls)
                                if this_c and super_c in jar_aspect_classes and this_c not in jar_aspect_classes:
                                    jar_aspect_classes.add(this_c)
                                    added_any = True
                            else:
                                remaining.append((ce, raw_cls))
                        raw_all_classes = remaining
                        global_aspect_classes.update(jar_aspect_classes)
                        if not added_any:
                            break

                    # Pass 2: parse Aspect / subclass constructor calls across all candidate classes
                    jar_bytecode_items: List[Dict[str, object]] = []
                    for ce, raw_cls in candidate_class_bytes.items():
                        found = parse_aspect_class_bytes(
                            raw_cls,
                            known_field_to_tag=known_field_map,
                            aspect_classes=jar_aspect_classes,
                        )
                        for item in found:
                            tag = str(item["tag"])
                            if item.get("field_name"):
                                fname_s = str(item["field_name"])
                                cls_s = str(item["class_name"])
                                known_field_map[f"{cls_s}.{fname_s}"] = tag
                                # Never overwrite vanilla Aspect.* field constants in unqualified map!
                                if cls_s == _BASE_ASPECT_CLASS or fname_s not in VANILLA_FIELD_TO_TAG:
                                    known_field_map[fname_s] = tag
                            jar_bytecode_items.append(item)

                    jar_bc_tags: Set[str] = set()
                    for item in jar_bytecode_items:
                        tag = str(item["tag"])
                        jar_bc_tags.add(tag)
                        if tag in self.aspects and self.aspects[tag].source == "vanilla":
                            continue
                        all_bytecode[tag] = item
                        tex_rel = item.get("texture_rel")
                        if isinstance(tex_rel, str):
                            tex_low = tex_rel.lower()
                            if tex_low in jar_tex_map:
                                explicit_tex_blobs[tag] = jar_tex_map[tex_low]
                                claimed_tex_paths.add((jar, tex_low))
                            elif tex_rel in name_set:
                                explicit_tex_blobs[tag] = zf.read(tex_rel)
                                claimed_tex_paths.add((jar, tex_low))
                            else:
                                # Case-insensitive fallback inside archive
                                for nm in namelist:
                                    if nm.lower() == tex_low:
                                        explicit_tex_blobs[tag] = zf.read(nm)
                                        claimed_tex_paths.add((jar, tex_low))
                                        break

                    # If this jar yielded bytecode `new Aspect(...)` definitions:
                    # - Attach matching stem icons ONLY for bytecode-defined tags in this jar,
                    # - NEVER spawn extra `addon_texture` ghost aspects from leftover unreferenced PNGs!
                    if jar_bytecode_items:
                        for norm_tag, (prio, entry_low, blob) in jar_icon_blobs.items():
                            if norm_tag in jar_bc_tags and (jar, entry_low) not in claimed_tex_paths:
                                prev_bc = bc_icon_blobs.get(norm_tag)
                                if prev_bc is None or prio >= prev_bc[0]:
                                    bc_icon_blobs[norm_tag] = (prio, blob)
                                claimed_tex_paths.add((jar, entry_low))
                    else:
                        # Texture-only / resource-pack jar (no bytecode `new Aspect` calls)
                        for norm_tag, (prio, entry_low, blob) in jar_icon_blobs.items():
                            if (jar, entry_low) in claimed_tex_paths:
                                continue
                            prev_to = texture_only_blobs.get(norm_tag)
                            if prev_to is None or prio >= prev_to[0]:
                                texture_only_blobs[norm_tag] = (prio, jar, entry_low, blob)
            except (zipfile.BadZipFile, OSError):
                continue

        # Drop any texture-only entry whose (jar, path) was claimed by a bytecode ResourceLocation
        unclaimed_tex_blobs: Dict[str, bytes] = {
            tag: blob
            for tag, (_prio, jpath, elow, blob) in texture_only_blobs.items()
            if (jpath, elow) not in claimed_tex_paths
        }

        # Merge discovered addon tags (bytecode definitions + genuine unclaimed texture-only addons)
        candidate_tags = set(all_bytecode.keys()) | set(unclaimed_tex_blobs.keys())
        for tag in sorted(candidate_tags):
            if tag in self.aspects and self.aspects[tag].source == "vanilla":
                continue

            bc = all_bytecode.get(tag)
            builtin = BUILTIN_ADDON_ASPECTS.get(tag)

            blob = (
                explicit_tex_blobs.get(tag)
                or (bc_icon_blobs[tag][1] if tag in bc_icon_blobs else None)
                or unclaimed_tex_blobs.get(tag)
            )
            icon_path_str: Optional[str] = None
            precolored = False
            if blob:
                dst = self.addon_icon_dir / f"{tag}.png"
                try:
                    im = Image.open(io.BytesIO(blob)).convert("RGBA")
                    precolored = is_image_precolored(im)
                    im.save(dst, format="PNG")
                    icon_path_str = str(dst)
                except Exception:
                    pass

            color = 0xFFFFFF
            comps: Optional[Tuple[str, str]] = None
            source = "addon_texture"

            bc_has_tint = bool(bc and bc.get("has_color") and int(bc["color"]) != 0xFFFFFF)

            if builtin:
                comps = builtin["components"]  # type: ignore[assignment]
                source = "addon_builtin"
                # Only apply official builtin tint if icon is grayscale (NOT pre-colored)
                if not precolored:
                    color = int(builtin["color"])

            if bc:
                source = "addon_bytecode"
                if bc_has_tint:
                    color = int(bc["color"])
                elif precolored:
                    # Pre-colored PNG with no tint or 0xFFFFFF in bytecode: never double-tint!
                    color = 0xFFFFFF
                elif not builtin and bc.get("has_color"):
                    color = int(bc["color"])
                if bc.get("components"):
                    c0, c1 = bc["components"]  # type: ignore[misc]
                    comps = (str(c0), str(c1))

            cn = all_zh.get(tag) or (str(builtin["cn_name"]) if builtin else "")
            en = all_en.get(tag) or (str(builtin["en_name"]) if builtin else tag.capitalize())

            if comps is not None or icon_path_str is not None:
                ad = AspectDef(
                    tag=tag,
                    color=color,
                    components=comps,
                    cn_name=cn,
                    en_name=en,
                    source=source,
                    icon_path=icon_path_str,
                    precolored=precolored,
                )
                self.aspects[tag] = ad
                discovered.append(ad)

        if _rebuild:
            self._load_gui_textures()
            self._rebuild_templates()
        self.addon_count = sum(1 for a in self.aspects.values() if a.source != "vanilla")
        return discovered

    def load_builtin_addon_presets(self, tags: Optional[Sequence[str]] = None) -> int:
        """
        Optionally register built-in addon definitions (even without a mods jar, e.g. for solver/testing).
        """
        added = 0
        target_tags = tags if tags is not None else list(BUILTIN_ADDON_ASPECTS.keys())
        for tag in target_tags:
            if tag in self.aspects or tag not in BUILTIN_ADDON_ASPECTS:
                continue
            info = BUILTIN_ADDON_ASPECTS[tag]
            icon_file = self.addon_icon_dir / f"{tag}.png"
            self.aspects[tag] = AspectDef(
                tag=tag,
                color=int(info["color"]),
                components=info["components"],  # type: ignore[arg-type]
                cn_name=str(info["cn_name"]),
                en_name=str(info["en_name"]),
                source="addon_builtin",
                icon_path=str(icon_file) if icon_file.is_file() else None,
            )
            added += 1
        if added:
            self._rebuild_templates()
            self.addon_count = sum(1 for a in self.aspects.values() if a.source != "vanilla")
        return added

    def _load_custom_aspects(self) -> None:
        if not self.custom_aspects_path.is_file():
            return
        try:
            raw = json.loads(self.custom_aspects_path.read_text(encoding="utf-8"))
        except Exception:
            return
        entries = raw.get("aspects", []) if isinstance(raw, dict) else []
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("enabled", True):
                continue
            tag = str(entry.get("tag", "")).strip().lower()
            if not tag:
                continue
            col_raw = entry.get("color", "0xFFFFFF")
            if isinstance(col_raw, str):
                color = int(col_raw.lstrip("#"), 16)
            else:
                color = int(col_raw) & 0xFFFFFF
            comps_raw = entry.get("components")
            comps = (str(comps_raw[0]).lower(), str(comps_raw[1]).lower()) if (
                isinstance(comps_raw, list) and len(comps_raw) == 2
            ) else None
            icon_p = entry.get("icon_path")
            if icon_p and not os.path.isabs(icon_p):
                cand = self.base_dir / icon_p
                icon_p = str(cand) if cand.is_file() else None
            elif icon_p and not os.path.isfile(icon_p):
                icon_p = None
            self.aspects[tag] = AspectDef(
                tag=tag,
                color=color,
                components=comps,
                cn_name=str(entry.get("cn_name", "")),
                en_name=str(entry.get("en_name", tag.capitalize())),
                source="custom",
                icon_path=icon_p,
            )

    # -------------------------------------------------------------------------
    # GUI Textures & Multi-Resolution Template Bank Construction
    # -------------------------------------------------------------------------

    def _load_gui_textures(self) -> None:
        def _open_rgba(p: Optional[Path]) -> Optional[Image.Image]:
            if p is not None and p.is_file():
                return Image.open(p).convert("RGBA")
            return None

        self.gui_research_table = _open_rgba(self._resolve_gui_tex("guiresearchtable2.png"))
        parch = _open_rgba(self._resolve_gui_tex("parchment3.png"))
        self.parchment3 = parch.crop((0, 0, 150, 150)) if parch else None

        hx = _open_rgba(self._resolve_gui_tex("hex1.png"))
        if hx:
            self.hex1_32 = hx.resize((32, 32), Image.Resampling.BOX) if hx.size != (32, 32) else hx
            self.hex1_alpha_32 = tuple(self.hex1_32.tobytes()[3::4])
            self.hex1_16 = hx.resize((16, 16), Image.Resampling.BOX)
            self.hex1_alpha_16 = tuple(self.hex1_16.tobytes()[3::4])

        hx2 = _open_rgba(self._resolve_gui_tex("hex2.png"))
        if hx2:
            self.hex2_32 = hx2.resize((32, 32), Image.Resampling.BOX) if hx2.size != (32, 32) else hx2
            b32 = self.hex2_32.tobytes()
            self.hex2_rgb_32 = tuple(b32[i * 4 + c] for i in range(1024) for c in range(3))
            self.hex2_alpha_32 = tuple(b32[3::4])
            self.hex2_16 = hx2.resize((16, 16), Image.Resampling.BOX)
            b16 = self.hex2_16.tobytes()
            self.hex2_rgb_16 = tuple(b16[i * 4 + c] for i in range(256) for c in range(3))
            self.hex2_alpha_16 = tuple(b16[3::4])

        unk = _open_rgba(self._resolve_vanilla_icon("_unknown.png"))
        if unk:
            self.unknown_32 = unk.resize((32, 32), Image.Resampling.BOX) if unk.size != (32, 32) else unk
            self.unknown_16 = unk.resize((16, 16), Image.Resampling.BOX)

        particles = _open_rgba(self._resolve_gui_tex("particles.png"))
        self.particles_orb_frames_32 = []
        self.particles_sparkle_frames_32 = []
        if particles:
            pw, ph = particles.size
            cw = pw // 16
            ch = ph // 16
            # TC4 drawOrb uses row 8, cols 8..15 (8 animated frames cycling by count % 8)
            for part in range(8):
                col = 8 + part
                row = 8
                frame = particles.crop((col * cw, row * ch, (col + 1) * cw, (row + 1) * ch))
                self.particles_orb_frames_32.append(frame.resize((32, 32), Image.Resampling.BILINEAR))
            # Average orb frame across all 8 animation frames for unbiased root background baseline
            avg_rgba = bytearray(32 * 32 * 4)
            fbytes = [f.tobytes() for f in self.particles_orb_frames_32]
            for i in range(len(avg_rgba)):
                avg_rgba[i] = sum(fb[i] for fb in fbytes) // 8
            self.particles_orb_32 = Image.frombytes("RGBA", (32, 32), bytes(avg_rgba))
            self.particles_orb_16 = self.particles_orb_32.resize((16, 16), Image.Resampling.BOX)

            # TC4 UtilsFX.drawTag bonus sparkle: row 5 (v=80..96 on 256x256), cols 0..15 (16 frames),
            # rendered at (slot_x - 4, slot_y - 4) size 16x16 GUI units (spills 4 GUI px up & left!)
            max_sp_16 = [0] * 256
            max_sp_32 = [0] * 1024
            for fr in range(16):
                sp_raw = particles.crop((fr * cw, 5 * ch, (fr + 1) * cw, 6 * ch))
                sp16 = sp_raw.resize((16, 16), Image.Resampling.BOX) if sp_raw.size != (16, 16) else sp_raw
                sp32 = sp16.resize((32, 32), Image.Resampling.NEAREST)
                self.particles_sparkle_frames_32.append(sp32)
                b16 = sp16.tobytes()
                for i in range(256):
                    a = b16[i * 4 + 3]
                    if a > max_sp_16[i]:
                        max_sp_16[i] = a
                b32 = sp32.tobytes()
                for i in range(1024):
                    a = b32[i * 4 + 3]
                    if a > max_sp_32[i]:
                        max_sp_32[i] = a

            def _shift_union(src: List[int], sz: int, dx: int, dy: int) -> Tuple[int, ...]:
                out = [0] * (sz * sz)
                for sy in range(sz):
                    ty = sy + dy
                    if 0 <= ty < sz:
                        srow = sy * sz
                        trow = ty * sz
                        for sx in range(sz):
                            tx = sx + dx
                            if 0 <= tx < sz:
                                out[trow + tx] = src[srow + sx]
                return tuple(out)

            # On slot itself: shifted by (-4, -4) in 16x16 / (-8, -8) in 32x32
            self.sparkle_self_alpha_16 = _shift_union(max_sp_16, 16, -4, -4)
            self.sparkle_self_alpha_32 = _shift_union(max_sp_32, 32, -8, -8)
            # Spillover into upper neighbor (col, row-1): shifted by (-4, +12) / (-8, +24)
            self.sparkle_top_spill_alpha_16 = _shift_union(max_sp_16, 16, -4, 12)
            self.sparkle_top_spill_alpha_32 = _shift_union(max_sp_32, 32, -8, 24)
            # Spillover into left neighbor (col-1, row): shifted by (+12, -4) / (+24, -8)
            self.sparkle_left_spill_alpha_16 = _shift_union(max_sp_16, 16, 12, -4)
            self.sparkle_left_spill_alpha_32 = _shift_union(max_sp_32, 32, 24, -8)
            # Spillover into upper-left neighbor (col-1, row-1): shifted by (+12, +12) / (+24, +24)
            self.sparkle_corner_spill_alpha_16 = _shift_union(max_sp_16, 16, 12, 12)
            self.sparkle_corner_spill_alpha_32 = _shift_union(max_sp_32, 32, 24, 24)
        else:
            # Analytical fallback matching (-4, -4) 16x16 sparkle footprint if particles.png unavailable
            self.sparkle_self_alpha_16 = tuple(
                255 if (x <= 10 and y <= 10 and math.hypot(x - 4.0, y - 4.0) <= 7.2) else 0
                for y in range(16) for x in range(16)
            )
            self.sparkle_self_alpha_32 = tuple(
                255 if (x <= 21 and y <= 21 and math.hypot(x - 8.0, y - 8.0) <= 14.4) else 0
                for y in range(32) for x in range(32)
            )
            self.sparkle_top_spill_alpha_16 = tuple(
                128 if (y >= 13 and x <= 10) else 0 for y in range(16) for x in range(16)
            )
            self.sparkle_top_spill_alpha_32 = tuple(
                128 if (y >= 26 and x <= 21) else 0 for y in range(32) for x in range(32)
            )
            self.sparkle_left_spill_alpha_16 = tuple(
                128 if (x >= 13 and y <= 10) else 0 for y in range(16) for x in range(16)
            )
            self.sparkle_left_spill_alpha_32 = tuple(
                128 if (x >= 26 and y <= 21) else 0 for y in range(32) for x in range(32)
            )
            self.sparkle_corner_spill_alpha_16 = tuple(
                64 if (x >= 13 and y >= 13) else 0 for y in range(16) for x in range(16)
            )
            self.sparkle_corner_spill_alpha_32 = tuple(
                64 if (x >= 26 and y >= 26) else 0 for y in range(32) for x in range(32)
            )

        self.script_png = _open_rgba(self._resolve_gui_tex("script.png"))

        if self.gui_research_table:
            gui_rgb = self.gui_research_table.convert("RGB")
            # Left arrow: drawn at (27,121) size 24x8 from UV (184,208)
            self.left_arrow_off_rgb = tuple(gui_rgb.crop((27, 121, 51, 129)).tobytes())
            self.left_arrow_on_rgb = tuple(gui_rgb.crop((184, 208, 208, 216)).tobytes())
            # Right arrow: drawn at (51,121) size 24x8 from UV (208,208)
            self.right_arrow_off_rgb = tuple(gui_rgb.crop((51, 121, 75, 129)).tobytes())
            self.right_arrow_on_rgb = tuple(gui_rgb.crop((208, 208, 232, 216)).tobytes())
            # Palette slot default background (slot (0,0) at (10,40,26,56))
            slot0 = gui_rgb.crop((10, 40, 26, 56))
            self.palette_slot_bg_rgb = tuple(slot0.tobytes())
            self.palette_slot_bg_8 = tuple(slot0.resize((8, 8), Image.Resampling.BOX).tobytes())
        else:
            self.palette_slot_bg_rgb = (34, 26, 20) * 256
            self.palette_slot_bg_8 = (34, 26, 20) * 64

    def _rebuild_templates(self) -> None:
        self.templates.clear()
        bg_rgb_16 = self.palette_slot_bg_rgb if len(self.palette_slot_bg_rgb) == 256 * 3 else (34, 26, 20) * 256
        bg_rgb_8 = self.palette_slot_bg_8 if len(self.palette_slot_bg_8) == 64 * 3 else (34, 26, 20) * 64

        for tag, ad in self.aspects.items():
            if not ad.icon_path or not os.path.isfile(ad.icon_path):
                continue
            try:
                raw = Image.open(ad.icon_path).convert("RGBA")
            except Exception:
                continue

            # 32x32 high-res template
            tinted_32 = tint_aspect_icon(raw, ad.color_rgb, size=32)
            b32 = tinted_32.tobytes()
            rgb32_list: List[int] = []
            a32_list: List[int] = []
            op32_idx: List[int] = []
            for idx in range(1024):
                o = idx * 4
                rgb32_list.extend((b32[o], b32[o + 1], b32[o + 2]))
                a = b32[o + 3]
                a32_list.append(a)
                if a >= 40:
                    op32_idx.append(idx)
            tinted_rgb_32 = tuple(rgb32_list)
            alpha_32 = tuple(a32_list)
            mono_a_32 = tuple((a / 255.0) * 0.66 * 0.8 for a in alpha_32)
            core_32, strict_32 = _select_core_indices(alpha_32, strict_thresh=225, min_count=16)

            # 16x16 template
            tinted_16 = tint_aspect_icon(raw, ad.color_rgb, size=16)
            b16 = tinted_16.tobytes()
            rgb16_list: List[int] = []
            a16_list: List[int] = []
            op16_idx: List[int] = []
            for idx in range(256):
                o = idx * 4
                rgb16_list.extend((b16[o], b16[o + 1], b16[o + 2]))
                a = b16[o + 3]
                a16_list.append(a)
                if a >= 40:
                    op16_idx.append(idx)
            tinted_rgb_16 = tuple(rgb16_list)
            alpha_16 = tuple(a16_list)
            pal_norm_16 = alpha_composite_rgb_bytes(tinted_rgb_16, alpha_16, bg_rgb_16, alpha_scale=1.0)
            pal_fade_16 = alpha_composite_rgb_bytes(tinted_rgb_16, alpha_16, bg_rgb_16, alpha_scale=0.33)
            mono_a_16 = tuple((a / 255.0) * 0.66 * 0.8 for a in alpha_16)
            shape_vec, shape_ok = _compute_shape_norm_vec(tinted_rgb_16, alpha_16)
            core_16, strict_16 = _select_core_indices(alpha_16, strict_thresh=225, min_count=6)

            # 8x8 compact coarse template for fast Stage-1 pruning
            tinted_8 = tinted_32.resize((8, 8), Image.Resampling.BOX)
            b8 = tinted_8.tobytes()
            rgb8_list: List[int] = []
            a8_list: List[int] = []
            for idx in range(64):
                o = idx * 4
                rgb8_list.extend((b8[o], b8[o + 1], b8[o + 2]))
                a8_list.append(b8[o + 3])
            coarse_rgb_8 = tuple(rgb8_list)
            coarse_alpha_8 = tuple(a8_list)
            coarse_core_8, coarse_strict_8 = _select_core_indices(coarse_alpha_8, strict_thresh=175, min_count=4)
            coarse_pal_norm_8 = alpha_composite_rgb_bytes(coarse_rgb_8, coarse_alpha_8, bg_rgb_8, alpha_scale=1.0)
            coarse_pal_fade_8 = alpha_composite_rgb_bytes(coarse_rgb_8, coarse_alpha_8, bg_rgb_8, alpha_scale=0.33)
            coarse_grad_8 = _compute_2d_grad_unit([float(a) for a in coarse_alpha_8], 8)

            self.templates[tag] = AspectTemplate(
                tag=tag,
                color_rgb=ad.color_rgb,
                tinted_rgba_16=tinted_16,
                tinted_rgb=tinted_rgb_16,
                alpha=alpha_16,
                opaque_indices=tuple(op16_idx),
                palette_normal_rgb=pal_norm_16,
                palette_faded_rgb=pal_fade_16,
                mono_alpha=mono_a_16,
                shape_norm_vec=shape_vec,
                shape_norm_valid=shape_ok,
                tinted_rgba_32=tinted_32,
                tinted_rgb_32=tinted_rgb_32,
                alpha_32=alpha_32,
                mono_alpha_32=mono_a_32,
                opaque_indices_32=tuple(op32_idx),
                core_indices_32=core_32,
                core_is_strict_32=strict_32,
                core_indices_16=core_16,
                core_is_strict_16=strict_16,
                coarse_rgb_8=coarse_rgb_8,
                coarse_alpha_8=coarse_alpha_8,
                coarse_core_8=coarse_core_8,
                coarse_core_strict_8=coarse_strict_8,
                coarse_pal_norm_8=coarse_pal_norm_8,
                coarse_pal_fade_8=coarse_pal_fade_8,
                coarse_grad_8=coarse_grad_8,
            )

    def get_gui_slot_bg_rgb(self, col: int, row: int, size: int = 16) -> Tuple[int, ...]:
        """Return exact RGB bytes of guiresearchtable2.png at palette slot (col, row) at size 16 or 32."""
        if self.gui_research_table is None:
            if size == 32:
                return (34, 26, 20) * 1024
            if size == 8:
                return (34, 26, 20) * 64
            return self.palette_slot_bg_rgb
        x = 10 + col * 16
        y = 40 + row * 16
        crop = self.gui_research_table.convert("RGB").crop((x, y, x + 16, y + 16))
        if size == 16:
            return tuple(crop.tobytes())
        if size == 32:
            return tuple(crop.resize((32, 32), Image.Resampling.NEAREST).tobytes())
        return tuple(crop.resize((size, size), Image.Resampling.BOX).tobytes())

    def get_sorted_tags(self) -> List[str]:
        """Return all registered aspect tags sorted alphabetically (matching TC4 AspectList.getAspectsSorted)."""
        return sorted(self.aspects.keys())
