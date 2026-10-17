# Build with build_windows.ps1. Only default app templates and library resources are bundled;
# credentials, profiles, settings, documents, and databases stay outside the EXE.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

project = Path(SPECPATH)

a = Analysis(
    [str(project / "main.py")],
    pathex=[str(project)],
    binaries=[],
    datas=[
        (str(project / "prompts" / "cover_letter.md"), "prompts"),
        (str(project / "preferences.example.json"), "."),
    ]
    + collect_data_files("agents")
    + collect_data_files("reportlab", includes=["fonts/*"])
    + copy_metadata("openai-agents", recursive=True),
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Application Assistant",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
