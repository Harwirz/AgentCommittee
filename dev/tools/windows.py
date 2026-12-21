"""Compile the Unicode entry point and version resources for the Windows distribution."""

import os
import shutil
import struct
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

from committee import __version__
from dev.tools.paths import ROOT


def icon(path):
    # Convert the existing, unmodified app mark to a multi-resolution Windows ICO.
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images = []
    with sync_playwright() as pw:
        binary = next(
            (
                p
                for p in (
                    Path(os.environ.get("COMMITTEE_BROWSER", "")),
                    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                    Path(pw.chromium.executable_path),
                )
                if p.is_file()
            ),
            None,
        )
        if not binary:
            raise RuntimeError("请安装 Chromium 或将 COMMITTEE_BROWSER 指向 Chrome 或 Edge。")
        browser = pw.chromium.launch(executable_path=str(binary), headless=True, chromium_sandbox=True)
        try:
            page = browser.new_page(offline=True)
            page.goto((ROOT / "committee/ui/mark.svg").as_uri())
            for size in sizes:
                page.set_viewport_size({"width": size, "height": size})
                images.append(page.screenshot(omit_background=True))
        finally:
            browser.close()
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + 16 * len(images)
    for size, chunk in zip(sizes, images, strict=True):
        if struct.unpack(">II", chunk[16:24]) != (size, size):
            raise ValueError("图标尺寸与资源索引不符")
        header.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(chunk), offset))
        offset += len(chunk)
    path.write_bytes(header + b"".join(images))


def build(work):
    gcc = shutil.which("gcc.exe")
    windres = shutil.which("windres.exe")
    if (
        not gcc
        or not windres
        or subprocess.check_output([gcc, "-dumpmachine"]).strip() != b"x86_64-w64-mingw32"
    ):
        raise RuntimeError("需要 MinGW-w64 x64 的 gcc 和 windres。")
    src = ROOT / "dev/windows"
    icon(work / "committee.ico")
    numbers = tuple(int(x) for x in __version__.split(".")) + (0,)
    version = ",".join(map(str, numbers))
    (work / "app.rc").write_text(
        f'#define AC_FILEVERSION {version}\n#define AC_VERSION "{__version__}\\0"\n'
        + (src / "launcher.rc").read_text(encoding="utf8"),
        encoding="ascii",
    )
    subprocess.run([windres, "-O", "coff", "app.rc", "app.res"], cwd=work, check=True)
    subprocess.run(
        [
            gcc,
            "-Os",
            "-s",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-municode",
            "-mwindows",
            "-finput-charset=UTF-8",
            "-static-libgcc",
            "-Wl,--no-insert-timestamp",
            src / "launcher.c",
            "app.res",
            "-o",
            "AgentCommittee.exe",
        ],
        cwd=work,
        check=True,
    )
    (work / "version.txt").write_text(
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, fileType=1), "
        "kids=[StringFileInfo([StringTable('040904B0', ["
        "StringStruct('FileDescription','Agent Committee Runtime'),"
        "StringStruct('ProductName','Agent Committee'),"
        f"StringStruct('FileVersion','{__version__}'), StringStruct('ProductVersion','{__version__}')"
        "])]), VarFileInfo([VarStruct('Translation',[1033,1200])])])",
        encoding="ascii",
    )
