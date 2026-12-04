# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（窗口程序 + --onedir）。

用法：

```bat
python -m PyInstaller --noconfirm --clean LYPackTool.spec
```

或直接双击 / 运行 ``build.bat``。产物在 ``dist\\LYPackTool-win64\\``，
请整个文件夹一起分发。

说明：
- 只从 ``main.py`` 出发分析依赖；``tools/``、``tests/``、``demo/`` 不会被打包。
- 版本信息、清单、图标都在本文件里指定，不需要额外 ``--add-data``。
- 更新日志在 ``ly/changelog.py`` 里，随代码自动进入包内，不依赖根目录的
  ``CHANGELOG.md``。
- 这里会排除未使用的重型依赖（numpy / pandas / Qt 等）和 Tcl/Tk 自带的
  demos、msgs、tzdata 等运行时不用的数据，减小发布包体积。
"""

from pathlib import Path

ROOT = Path(SPECPATH)

# 开发 / 测试 / 打包工具，以及本项目明确不用的重型依赖。
EXCLUDES = [
    # 仓库内的开发目录（即使以后被误导入也不打包）
    "tools",
    "tests",
    "demo",
    # 打包 / 测试工具本身
    "PyInstaller",
    "pyinstaller",
    "pytest",
    "_pytest",
    "unittest",
    "doctest",
    "pydoc",
    "distutils",
    "setuptools",
    "pkg_resources",
    "pip",
    "wheel",
    # pathlib 在 as_uri()/from_uri() 里才用 urllib.request，本工具不调用；
    # 排除后可连带去掉 ssl / libcrypto / libssl（约 6 MB）。
    "urllib.request",
    # hashlib 会自动回退到内置的 _md5 / _sha2，不需要 OpenSSL 版实现。
    "_hashlib",
    # Pillow 的可选加速与其他 GUI 后端：本项目没有用到
    "numpy",
    "pandas",
    "scipy",
    "matplotlib",
    "PIL.ImageQt",
    # 图片预览只用到 PNG / GIF / JPG / BMP / DDS，AVIF 会额外带进 7.5 MB 的
    # libavif，排除插件与扩展模块。
    "PIL.AvifImagePlugin",
    "PIL._avif",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    # 用不到的标准库测试包
    "tkinter.test",
    "test",
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# Tcl/Tk 的示例、本地化消息和时区数据在运行时用不到，过滤掉约 2 MB。
_DROP_DATA_PREFIXES = (
    "_tk_data/demos/",
    "_tk_data/images/",
    "_tk_data/msgs/",
    "_tcl_data/msgs/",
    "_tcl_data/tzdata/",
    "_tcl_data/http1.0/",
    "_tcl_data/opt0.4/",
)


def _keep_data(entry) -> bool:
    name = entry[0].replace("\\", "/")
    return not name.startswith(_DROP_DATA_PREFIXES)


a.datas = [entry for entry in a.datas if _keep_data(entry)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LYPackTool",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "app.ico"),
    version=str(ROOT / "version_info.txt"),
    manifest=str(ROOT / "app.manifest"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="LYPackTool-win64",
)
