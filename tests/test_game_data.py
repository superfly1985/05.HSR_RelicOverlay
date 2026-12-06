"""真实游戏数据校验：数值必须和游戏内显示对得上。

这些用例读 data/ 下由 scripts/bootstrap_data.py 生成的文件。
数据缺失时跳过而不是失败——仓库不保存衍生数据（上游仓库许可限制）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hsr_overlay.game_data import SnapError, load_game_data

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

pytestmark = pytest.mark.skipif(
    not (DATA_DIR / "stat_rolls.json").is_file(),
    reason="data/ 未生成，先跑 scripts/bootstrap_data.py",
)


@pytest.fixture(scope="module")
def data():
    return load_game_data(DATA_DIR)


def test_main_affix_values_match_game(data):
    """三个广为流传的 +15 主词条数值。"""
    assert data.main_value("1", "HPDelta", 15) == pytest.approx(705.6, abs=1e-6)
    assert data.main_value("3", "CriticalChanceBase", 15) == pytest.approx(0.324, abs=1e-9)
    assert data.main_value("4", "SpeedDelta", 15) == pytest.approx(25.032, abs=1e-9)


def test_single_roll_ceiling_matches_game(data):
    """单次命中的最高档：暴击率 3.24%、暴击伤害 6.48%、速度 2.6、固定生命 42.34。"""
    expected = {
        "CriticalChanceBase": 0.0324,
        "CriticalDamageBase": 0.0648,
        "SpeedDelta": 2.6,
        "HPDelta": 42.33752,
    }
    for prop, value in expected.items():
        spec = data.rolls[prop]
        assert spec.base + spec.max_steps * spec.step == pytest.approx(value, rel=1e-5)


def test_theoretical_max_matches_srs_factor(data):
    """5 次全命中最高档时，SRS 等效次数 = 5 + 0.1×10 = 6，正好是 1.2 倍。

    SRS 计算 max 时用的 1.2 系数就是从这里来的；对得上说明 (c, k) 建模正确。
    """
    for prop, spec in data.rolls.items():
        rolls = spec.max_hits + 0.1 * spec.max_hits * spec.max_steps
        assert rolls == pytest.approx(spec.max_hits * 1.2)


def test_known_relic_values_snap_to_expected_counts(data):
    """真实遗器上常见的词条数值，反推命中次数必须落在合理档位。"""
    cases = [
        ("CriticalChanceBase", 0.0324, 1, 2),
        ("CriticalChanceBase", 0.05832, 2, 2),
        ("CriticalDamageBase", 0.2592, 4, 8),
        ("SpeedDelta", 2.6, 1, 2),
        ("HPDelta", 42.338, 1, 2),
        ("HPDelta", 211.688, 5, 10),
    ]
    for prop, value, count, boost in cases:
        snap = data.snap(prop, value)
        assert (snap.count, snap.boost) == (count, boost), prop
        assert snap.rolls == pytest.approx(count + 0.1 * boost)


def test_impossible_value_rejected(data):
    with pytest.raises(SnapError):
        data.snap("CriticalChanceBase", 0.5)


def test_name_index_roundtrip(data):
    """每个词条键都能用中文名 + percent 反查回来，OCR 才不会认错。"""
    for prop in data.rolls:
        info = data.affix_names[prop]
        assert data.resolve_affix(info.name, info.percent) == prop


def test_dataset_scale(data):
    assert len(data.characters) == 99
    assert len(data.rolls) == 12
    assert len(data.relic_sets) >= 60
    assert data.meta["character_count"] == len(data.characters)
