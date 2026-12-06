"""托盘图标与偏好设置的测试。

两条约束值得钉死：
1. **菜单勾选状态必须等于实际状态**。反了的话用户点「隐藏浮层」看到的却是勾在
   「显示浮层」上，会以为自己点错了，来回点。
2. **设置文件坏了不能拦住启动**。删了、权限不足、手改成字符串，都要退化成默认值。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtWidgets import QApplication  # noqa: E402

from hsr_overlay.settings import (  # noqa: E402
    DEFAULT_TOP_N,
    TOP_N_CHOICES,
    Settings,
    load_settings,
    save_settings,
    settings_path,
)
from hsr_overlay.tray import ICON_SIZES, Tray, draw_icon, make_icon  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv[:1])


# ---------------------------------------------------------------- 图标


@pytest.mark.parametrize("size", ICON_SIZES)
def test_icon_has_ink_at_every_size(app, size):
    """每个尺寸都要真的画出东西——空图标在托盘上就是一个透明洞。"""
    pm = draw_icon(True, size)
    assert pm.width() == size and pm.height() == size
    image = pm.toImage()
    # 角上必须透明（圆角），中心必须不透明（卡片本体）
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(size // 2, size // 2).alpha() > 200


def test_icon_sizes_are_not_empty_icon(app):
    """QIcon 只要有一个 null pixmap 就算空图标，托盘会什么都不显示。"""
    icon = make_icon(True)
    assert not icon.isNull()
    for size in ICON_SIZES:
        pm = icon.pixmap(size, size)
        assert not pm.isNull() and pm.width() > 0


def test_idle_icon_differs_from_active(app):
    """藏起来时图标要变暗，否则看不出「程序还在，只是收着」。"""
    active = draw_icon(True, 32).toImage()
    idle = draw_icon(False, 32).toImage()
    assert active != idle


# ---------------------------------------------------------------- 菜单状态


def test_menu_defaults_match_state(app):
    tray = Tray(top_n=8, click_through=False)
    assert tray.act_top[8].isChecked()
    assert sum(1 for a in tray.act_top.values() if a.isChecked()) == 1
    assert tray.act_click_through.isChecked() is False
    assert tray.act_page_gate.isChecked() is True
    assert tray.act_toggle.isChecked() is True
    # 标签是「显示浮层」：勾上 = 正在显示，勾掉 = 收起了
    assert tray.act_toggle.text() == "显示浮层"


def test_set_visible_flips_check_and_icon(app):
    """菜单勾选与图标明暗都要跟着实际可见状态走，否则用户会以为自己点错了。"""
    tray = Tray()
    tray.set_visible(False)
    assert tray.act_toggle.isChecked() is False
    assert tray._icon_active is False
    tray.set_visible(True)
    assert tray.act_toggle.isChecked() is True
    assert tray._icon_active is True


def test_act_toggle_emits_toggle_without_checked_flag(app):
    """triggered(bool) 多带一个参数，直接连到无参信号会在 PySide6 里报错。"""
    tray = Tray()
    fired: list[str] = []
    tray.toggle.connect(lambda: fired.append("toggle"))
    tray.act_toggle.trigger()
    assert fired == ["toggle"]


def test_top_n_action_emits_value(app):
    tray = Tray(top_n=5)
    got: list[int] = []
    tray.top_n_changed.connect(got.append)
    tray.act_top[3].trigger()
    assert got == [3]
    assert tray.act_top[3].isChecked() and not tray.act_top[5].isChecked()


def test_click_through_action_emits_state(app):
    tray = Tray(click_through=True)
    got: list[bool] = []
    tray.click_through_changed.connect(got.append)
    tray.act_click_through.trigger()
    assert got == [False]


def test_page_gate_action_emits_state(app):
    """门控误判时用户必须能关掉它——关掉是唯一能让「永不识别」恢复的操作。"""
    tray = Tray(page_gate=True)
    got: list[bool] = []
    tray.page_gate_changed.connect(got.append)
    tray.act_page_gate.trigger()
    assert got == [False]
    assert tray.act_page_gate.isChecked() is False
    tray.set_page_gate(True)
    assert tray.act_page_gate.isChecked() is True
    assert got == [False], "set_page_gate 是回写状态，不能反过来再发信号"


def test_status_is_read_only(app):
    """状态行只是显示，能点会让人以为点一下能刷新。"""
    tray = Tray()
    tray.set_status("流星追迹的怪盗 · 景元 63.7%")
    assert tray.act_status.text() == "流星追迹的怪盗 · 景元 63.7%"
    assert tray.act_status.isEnabled() is False
    assert "景元" in tray.item.toolTip()


def test_left_click_toggles_but_double_click_does_not(app):
    """双击会先来一次 DoubleClick，只认 Trigger，否则等于连点两次自己抵消。"""
    tray = Tray()
    fired: list[str] = []
    tray.toggle.connect(lambda: fired.append("t"))
    from PySide6.QtWidgets import QSystemTrayIcon

    tray._on_activated(QSystemTrayIcon.ActivationReason.DoubleClick)
    assert fired == []
    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)
    assert fired == ["t"]


# ---------------------------------------------------------------- 设置文件


def test_settings_roundtrip(tmp_path: Path):
    path = save_settings(tmp_path, Settings(top_n=8, click_through=False,
                                           anchor=(0.31, 0.42)))
    assert path == settings_path(tmp_path) and path.exists()
    loaded = load_settings(tmp_path)
    assert loaded.top_n == 8
    assert loaded.click_through is False
    assert loaded.anchor == (0.31, 0.42)


def test_page_gate_roundtrip(tmp_path: Path):
    save_settings(tmp_path, Settings(page_gate=False))
    assert load_settings(tmp_path).page_gate is False
    save_settings(tmp_path, Settings(page_gate=True))
    assert load_settings(tmp_path).page_gate is True


def test_missing_settings_use_defaults(tmp_path: Path):
    loaded = load_settings(tmp_path)
    assert loaded.top_n == DEFAULT_TOP_N
    assert loaded.click_through is True
    assert loaded.anchor is None


@pytest.mark.parametrize("content", ["", "not json", "[1,2,3]", "null", '{"top_n": "x"}'])
def test_broken_settings_do_not_raise(tmp_path: Path, content: str):
    """手改坏了也只是回到默认值——偏好文件没资格拦住程序启动。"""
    (tmp_path / "settings.json").write_text(content, encoding="utf-8")
    loaded = load_settings(tmp_path)
    assert loaded.top_n in TOP_N_CHOICES


def test_out_of_range_top_n_is_clamped(tmp_path: Path):
    (tmp_path / "settings.json").write_text(json.dumps({"top_n": 99}), encoding="utf-8")
    assert load_settings(tmp_path).top_n in TOP_N_CHOICES


def test_anchor_is_normalized(tmp_path: Path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"anchor": [-0.5, 1.9]}), encoding="utf-8"
    )
    assert load_settings(tmp_path).anchor == (0.0, 1.0)


def test_save_failure_is_silent(tmp_path: Path):
    """写不进去（比如目录被占成文件）也不该抛：正在跑的浮层不能被存偏好搞崩。"""
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    save_settings(blocked, Settings())  # 不抛算通过


def test_notify_does_not_raise(app):
    """气泡只是提示，系统不支持时也必须安静跳过。"""
    tray = Tray()
    tray.notify("标题", "正文")


def test_cli_anchor_clears_drag_override(tmp_path: Path, monkeypatch):
    """手动校准位置时，必须把「拖出来的位置」清掉，否则改了 layout.json 却没反应。"""
    import argparse
    import shutil

    from hsr_overlay import cli
    from hsr_overlay.locate import load_layout

    src = Path(__file__).resolve().parents[1] / "data" / "layout.json"
    shutil.copy(src, tmp_path / "layout.json")
    save_settings(tmp_path, Settings(anchor=(0.5, 0.5)))

    monkeypatch.setattr(cli, "DATA_DIR", tmp_path)
    assert cli.cmd_anchor(argparse.Namespace(x=0.4, y=0.3)) == 0

    assert load_settings(tmp_path).anchor is None, "拖拽覆盖没被清掉"
    assert load_layout(tmp_path).card == (0.4, 0.3), "校准值没写进 layout.json"
