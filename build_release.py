"""
build_release.py - Reproducible PyInstaller onedir portable Windows release builder
for TC4 研究助手 (by amer).

Why `--onedir` (绿色免安装版) instead of `--onefile`:
- NEVER creates `_MEI*` temporary directories in `%TEMP%` -> 100% eliminates
  PyInstaller's "Could not create temporary directory!" error across all Windows PCs.
- Instant startup (<0.5s instead of 3-30s self-extraction & AV scan stall).
- Dramatically lower antivirus (Windows Defender / 360 / 火绒) false-positive rate.
- Clean PyInstaller 6 layout: top-level folder shows ONLY `TC4研究助手-by-amer.exe`,
  `使用说明.txt`, and `_internal/`.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "release"
BUILD_DIR = ROOT / "_build_pyi"
SPEC_DIR = BUILD_DIR

EXE_BASENAME = "TC4研究助手-by-amer"
DIST_FOLDER_NAME = "TC4研究助手-v1.2-by-amer"
ZIP_NAME = "TC4研究助手-v1.2-by-amer-绿色版.zip"

EXCLUDES = [
    "numpy",
    "scipy",
    "pandas",
    "matplotlib",
    "torch",
    "torchvision",
    "tensorflow",
    "sklearn",
    "cv2",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "wx",
    "IPython",
    "jupyter",
    "notebook",
    "pytest",
    "unittest",
    "pydoc",
    "doctest",
    "xmlrpc",
    "ftplib",
    "imaplib",
    "poplib",
    "smtplib",
    "sqlite3",
    "multiprocessing",
    "concurrent.futures",
]

README_RELEASE = """========================================
  TC4 研究助手 v1.2  ·  作者: amer
  【声明：本工具完全免费，严禁倒卖】
========================================

纯外部、绿色免安装、开箱即用的《神秘时代4 (Thaumcraft 4)》研究台自动解题与定向合成工具。
无需往客户端添加任何 Mod，不修改游戏文件，解压后直接双击 .exe 秒开使用！

【完全免费声明】
本工具由作者 amer 独立制作并完全免费发布，不包含任何收费、卡密、会员、广告或
隐藏付费功能。如你在任何渠道付费购买了本软件，说明遭遇了倒卖行为，请谨防受骗。

【快速开始】
1. 请先完整解压压缩包（请保留同级 `_internal` 文件夹，勿单独拖出 `.exe`）。
2. 双击运行「TC4研究助手-by-amer.exe」即可秒开：
   - 已内置原版 TC4 全部 48 种要素与界面贴图，原版整合包无需任何配置。
   - 若游玩包含附属要素的服务器（如禁忌魔法、更多元素、工业升级、魔法蜜蜂等），
     点击「工作台」的「扫描 Mod」或前往「设置」选择 `.minecraft/mods` 文件夹，
     即可自动解析全部附属要素（即使模组文件夹或 jar 被改名也能识别）。
3. 常用功能与全局快捷键：
   - F8 ：一键全自动扫描、合成缺失要素并完成笔记
   - F7 ：仅在游戏上显示透明路线指引浮层（不动鼠标）
   - 定向合成（左侧导航栏）：支持按中文名 / 英文名 / Tag / 合成原料搜索与分类筛选，
     选择图标、指定数量，切换「新合成 / 补足至」即可自动递归合成（无需放笔记）
   - F9 / ESC / 快速甩动鼠标 ：随时紧急停止并清除浮层

【说明】
- 本版本采用绿色目录直出模式，不向系统临时目录释放 DLL，彻底杜绝临时目录报错且启动更快。
- 配置文件（config.json）与模组缓存（cache/）会自动保存在软件同级目录。
- 如需微调某个格子的识别结果，先按 F7 再点击界面中的「核对棋盘」。

作者：amer（完全免费）
"""


def main() -> None:
    bundled = ROOT / "bundled_assets"
    icon_ico = ROOT / "assets" / "app_icon.ico"
    icon_png = ROOT / "assets" / "app_icon.png"
    ver_file = ROOT / "version_info.txt"

    assert bundled.is_dir(), f"Missing {bundled}"
    assert icon_ico.is_file(), f"Missing {icon_ico}"
    assert icon_png.is_file(), f"Missing {icon_png}"
    assert ver_file.is_file(), f"Missing {ver_file}"

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    stage_dist = BUILD_DIR / "dist"
    stage_dist.mkdir(parents=True, exist_ok=True)

    target_dir = DIST_DIR / DIST_FOLDER_NAME
    zip_path = DIST_DIR / ZIP_NAME
    if target_dir.exists():
        shutil.rmtree(target_dir)
    if zip_path.exists():
        zip_path.unlink()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        f"--name={EXE_BASENAME}",
        f"--icon={icon_ico}",
        f"--version-file={ver_file}",
        f"--distpath={stage_dist}",
        f"--workpath={BUILD_DIR / 'work'}",
        f"--specpath={SPEC_DIR}",
        f"--add-data={bundled};bundled_assets",
        f"--add-data={icon_ico};assets",
        f"--add-data={icon_png};assets",
        "--hidden-import=PIL._tkinter_finder",
    ]
    for mod in EXCLUDES:
        cmd.append(f"--exclude-module={mod}")
    cmd.append(str(ROOT / "main.py"))

    print("Running PyInstaller (--onedir portable):")
    print(" ", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(ROOT))

    built_dir = stage_dist / EXE_BASENAME
    assert (built_dir / f"{EXE_BASENAME}.exe").is_file(), f"Build did not produce {built_dir / (EXE_BASENAME + '.exe')}"
    shutil.move(str(built_dir), str(target_dir))

    app_dir = target_dir
    exe_path = app_dir / f"{EXE_BASENAME}.exe"
    (app_dir / "使用说明.txt").write_text(README_RELEASE, encoding="utf-8")

    # Package clean ready-to-share zip archive alongside the extracted portable folder
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in sorted(app_dir.rglob("*")):
            if f.is_file():
                arcname = f"{DIST_FOLDER_NAME}/{f.relative_to(app_dir).as_posix()}"
                zf.write(f, arcname=arcname)

    shutil.rmtree(BUILD_DIR, ignore_errors=True)

    dir_mb = sum(f.stat().st_size for f in app_dir.rglob("*") if f.is_file()) / (1024 * 1024)
    zip_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"\nPortable folder ready: {app_dir} ({dir_mb:.2f} MB uncompressed)")
    print(f"Release zip ready:     {zip_path} ({zip_mb:.2f} MB)")


if __name__ == "__main__":
    main()
