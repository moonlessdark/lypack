"""发布、下载与加速线路配置（唯一改动点）。

换发布仓库或换加速线路时只改这里，不需要动界面代码。

- ``OWNER`` / ``REPO``：GitHub 上的**发布仓库**。源码仓库可以保持私有，
  另外建一个只放 Release 的公开仓库即可。
- ``ACCELERATORS``：国内加速前缀。它们是第三方公益服务，可能随时失效。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

OWNER = "moonlessdark"
REPO = "lypack"

# 固定资源名：releases/latest/download/<name> 才能长期指向最新版。
# 发版时同时上传这个固定名和带版本号的副本即可。
ASSET_NAME = "LYPackTool-win64.zip"
# 版本号文件：只写一行版本号（如 2.1.3），放在同一个 Release 里用于检查更新。
VERSION_ASSET_NAME = "version.txt"

# 可选：填写后“全部线路都失效”时界面会显示这个联系方式。
QQ_GROUP = ""


@dataclass(frozen=True)
class Accelerator:
    """一个 GitHub 加速前缀，例如 ``https://ghfast.top/``。"""

    name: str
    prefix: str


# 两条线路，按界面展示顺序排列；发版前实测，失效就替换。
# 失效了，就来 https://freevaults.com/github-mirror-daily-updates/ 这个网站找找新的
ACCELERATORS: tuple[Accelerator, ...] = (
    # Accelerator("homeboyc.cn", "https://ghproxy.homeboyc.cn/"),
    Accelerator("gh-proxy.com", "https://gh-proxy.com/"),
    Accelerator("ghproxy.net", "https://ghproxy.net/"),
)


def is_configured() -> bool:
    """OWNER 还是占位符时，界面只显示配置提示，不打开无效链接。"""
    return bool(OWNER and REPO and not OWNER.startswith("YOUR_"))


def releases_url() -> str:
    return f"https://github.com/{OWNER}/{REPO}/releases/latest"


def latest_asset_url(*, cache_bust: bool = False) -> str:
    """最新版 zip 的下载地址。

    ``releases/latest/download/<固定文件名>`` 会由 GitHub 解析到最新正式版；
    加 ``?t=`` 只是为了绕开加速站 / 浏览器的旧缓存，GitHub 会忽略它。
    """
    url = f"https://github.com/{OWNER}/{REPO}/releases/latest/download/{ASSET_NAME}"
    if cache_bust:
        url += f"?t={int(time.time())}"
    return url


def latest_version_url(*, cache_bust: bool = False) -> str:
    """最新版 version.txt 的地址，用于检查是否有新版本。

    与 zip 一样走 ``releases/latest/download/``，缓存参数只用来绕开
    加速站 / 浏览器的旧缓存。
    """
    url = (f"https://github.com/{OWNER}/{REPO}/releases/latest/download/"
           f"{VERSION_ASSET_NAME}")
    if cache_bust:
        url += f"?t={int(time.time())}"
    return url


def accelerated_url(prefix: str, url: str | None = None) -> str:
    """把加速前缀拼到原始地址前；兼容结尾有没有斜杠。"""
    base = (url or latest_asset_url()).strip()
    p = prefix.strip().rstrip("/")
    return f"{p}/{base}"


def proxy_links(url: str | None = None) -> list[tuple[str, str]]:
    """返回 ``[(线路名, 加速后的下载地址), ...]``，供界面和测试共用。"""
    return [(acc.name, accelerated_url(acc.prefix, url)) for acc in ACCELERATORS]
