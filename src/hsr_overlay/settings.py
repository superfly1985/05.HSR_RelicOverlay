"""用户偏好持久化：`data/settings.json`。

为什么不写进 `layout.json`：
    那里存的是**实机量出来的版面校准值**（面板裁剪框、卡片锚点），属于要入库的
    项目数据，换台机器、换个分辨率就该重新量。这里存的是「这个人喜欢看几条角色」
    「要不要鼠标穿透」——每个用户自己的口味，不该混进校准文件里互相覆盖。

文件读不出来不是错误：删了、权限不足、手改坏了，都退化成默认值继续跑。一个锦上
添花的偏好文件没有资格拦住程序启动。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

# 面板高度有限，超过 8 行卡片会盖住词条区；少于 3 行看不出「给谁练」。
TOP_N_CHOICES = (3, 5, 8)
DEFAULT_TOP_N = 5

SETTINGS_NAME = "settings.json"


@dataclass
class Settings:
    """一次运行开始时读一次、改动时写一次的全部偏好。"""

    top_n: int = DEFAULT_TOP_N
    # 默认鼠标穿透：卡片不抢焦点，也不挡拖拽视角。要调位置时临时关掉。
    click_through: bool = True
    # 用户拖过卡片后记在这里（窗口内相对比例）。None = 用 layout.json 校准值。
    anchor: tuple[float, float] | None = None
    # 页面门控：只在上衣背包-遗器页识别。关掉它等于退回「靠识别失败判页面」，
    # 是误判时的救命开关（门控若把真页面判成「不在」，就永远不识别了）。
    page_gate: bool = True

    def normalized(self) -> Settings:
        """把越界值夹回合法范围——手改过的 json 什么样都可能。"""
        top_n = self.top_n if self.top_n in TOP_N_CHOICES else DEFAULT_TOP_N
        anchor = self.anchor
        if anchor is not None:
            try:
                ax, ay = float(anchor[0]), float(anchor[1])
            except (TypeError, ValueError, IndexError):
                anchor = None
            else:
                anchor = (min(1.0, max(0.0, ax)), min(1.0, max(0.0, ay)))
        return Settings(
            top_n=top_n,
            click_through=bool(self.click_through),
            anchor=anchor,
            page_gate=bool(self.page_gate),
        )


def settings_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / SETTINGS_NAME


def load_settings(data_dir: str | Path) -> Settings:
    path = settings_path(data_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    try:
        anchor = raw.get("anchor")
        return Settings(
            top_n=int(raw.get("top_n", DEFAULT_TOP_N)),
            click_through=bool(raw.get("click_through", True)),
            anchor=None if anchor is None else (anchor[0], anchor[1]),
            page_gate=bool(raw.get("page_gate", True)),
        ).normalized()
    except (TypeError, ValueError, IndexError):
        return Settings()


def save_settings(data_dir: str | Path, settings: Settings) -> Path:
    """写盘。写失败也返回路径、不抛异常——存偏好不该让正在跑的浮层崩掉。"""
    path = settings_path(data_dir)
    payload = {
        "top_n": settings.top_n,
        "click_through": settings.click_through,
        "anchor": list(settings.anchor) if settings.anchor else None,
        "page_gate": settings.page_gate,
        "_note": "界面上的改动会自动写回这里；删掉此文件即恢复默认。",
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError:
        pass
    return path
