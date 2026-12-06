"""真实 UI 回归测试。

夹具 tests/fixtures/bag_relic_panel.tsv 是 2026-12-06 从实机截图跑 OCR 得到的
原始输出（背包-遗器界面，2560x1440）。它比合成图有价值的地方在于保留了真实
UI 的三个坑：

1. 词条名左对齐、数值右对齐，两者相距约 0.17（合成图里只有 0.06）
2. 主词条与副词条字号只差 0.004，靠字号判主词条会翻车
3. 「+0」写成「0+」，并且有一条「防御力（+3可激活）」的未激活词条

改解析逻辑后跑这个用例，能立刻发现是否把上面任何一点改坏了。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hsr_overlay.game_data import load_game_data
from hsr_overlay.parse import OcrLine, build_relic, merge_fragments

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bag_relic_panel.tsv"

pytestmark = pytest.mark.skipif(
    not (DATA_DIR / "stat_rolls.json").is_file(),
    reason="缺少 data/，需先运行 scripts/bootstrap_data.py",
)

DATA = load_game_data(DATA_DIR)


def load_fixture() -> list[OcrLine]:
    lines: list[OcrLine] = []
    for raw in FIXTURE.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        x, y, w, h, score, text = raw.split("\t", 5)
        lines.append(
            OcrLine(text=text, x=float(x), y=float(y), w=float(w), h=float(h), score=float(score))
        )
    return lines


@pytest.fixture(scope="module")
def panel():
    return build_relic(load_fixture(), DATA)


def test_panel_parses(panel):
    assert panel.relic is not None, f"解析失败：{panel.warnings}"


def test_slot_and_level(panel):
    """「手部」直接可读；等级在面板里写成「0+」，不是「+0」。"""
    assert panel.slot == "2"
    assert panel.level == 0


def test_left_right_fragments_merged(panel):
    """词条名与数值相距 0.17 仍必须合并成一行。"""
    merged = merge_fragments(load_fixture())
    texts = [m.text.replace(" ", "") for m in merged]
    assert any(t.startswith("攻击力") and t.endswith("56") for t in texts)


def test_main_affix_is_topmost_not_tallest(panel):
    """主词条与副词条框高只差 0.003~0.006，必须按位置取最上面那行。"""
    assert panel.relic.main_key == "AttackDelta"
    # 手部 +0 固定攻击 56.448，屏幕显示 56（截断）
    assert panel.relic.main_value == pytest.approx(56.448)


def test_locked_affix_excluded(panel):
    """「防御力（+3可激活）」是未生效词条，不能计入副词条。"""
    keys = [s.key for s in panel.relic.substats]
    assert keys == ["HPAddedRatio", "DefenceAddedRatio", "StatusResistanceBase"]
    assert len(panel.locked) == 1
    assert "可激活" in panel.locked[0]


def test_values_snap_to_legal_rolls(panel):
    """读到的 3.4% / 4.3% / 3.8% 必须吸附到真实档位。"""
    got = {s.key: s.value for s in panel.relic.substats}
    assert got["HPAddedRatio"] == pytest.approx(0.03456)  # 3.456% → 显示 3.4%
    assert got["DefenceAddedRatio"] == pytest.approx(0.0432)  # 4.32% → 显示 4.3%
    assert got["StatusResistanceBase"] == pytest.approx(0.03888)  # 3.888% → 显示 3.8%


def test_set_name_survives_ocr_typo(panel):
    """套装名被读成「毁煜焚骨的大公」（烬→煜），模糊匹配应还原。"""
    assert panel.set_name == "毁烬焚骨的大公"
