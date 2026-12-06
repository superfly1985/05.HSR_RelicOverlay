"""识别一致性测试：「浮窗上的那件」必须就是「玩家当前选中的那件」。

这是这套工具唯一不能错的指标。分数算错还能靠肉眼对照面板发现，而**显示成
上一件遗器**会被当成真的——用户看到「+0 生命% 位面球」的分数，以为是新翻的
这一件，然后按它去强化。

三个会导致「张冠李戴」的时机：
1. 翻页动画没结束就 OCR（部件是新的、副词条还是旧的）
2. OCR 那 300ms 里玩家又翻了一页
3. 关掉面板后卡片还留着上一件的分数

这里不碰 OCR：把 grab 换成返回纯色帧、把 read_panel 换成打桩，只测调度逻辑。
"""

from __future__ import annotations

import pytest

from hsr_overlay.capture import WindowInfo
from hsr_overlay.parse import ParsedPanel

SIZE = (720, 1280, 3)


class Rig:
    """一次测试用的「假游戏窗口」。

    frames 是每次抓帧拿到的灰度值，签名完全由它决定，所以能精确控制
    「画面在动 / 画面稳住了 / 读完又变了」。
    """

    def __init__(self, frames, **kwargs):
        import hsr_overlay.monitor as m

        self.frames = list(frames)
        self.grabs = 0
        self.reads = 0
        self.pending = 0
        self.settled = 0
        self.monitor = m.Monitor(
            None, [], WindowInfo(0, "test", 0, 0, 1280, 720), layout=None,
            settle=kwargs.get("settle", 0.01),
            recheck=kwargs.get("recheck", True),
            absent_after=kwargs.get("absent_after", 2),
            on_pending=self._on_pending,
            on_settled=self._on_settled,
        )

    def _on_pending(self):
        self.pending += 1

    def _on_settled(self):
        self.settled += 1

    def grab(self, _rect):
        import numpy as np

        value = self.frames[min(len(self.frames) - 1, self.grabs)]
        self.grabs += 1
        return np.full(SIZE, value, np.uint8)

    def read(self, _frame, _data, layout=None):
        self.reads += 1
        return ParsedPanel(warnings=["读不出"])


@pytest.fixture
def live(monkeypatch):
    """返回一个构造函数：把「实时路径」的三个外部依赖都换成打桩。"""
    import hsr_overlay.monitor as m

    box: dict[str, Rig] = {}

    monkeypatch.setattr(m, "grab", lambda rect: box["rig"].grab(rect))
    monkeypatch.setattr(
        m, "read_panel",
        lambda frame, data, layout=None: box["rig"].read(frame, data),
    )
    monkeypatch.setattr(m, "is_foreground", lambda win: True)

    def build(frames, **kwargs) -> Rig:
        box["rig"] = Rig(frames, **kwargs)
        return box["rig"]

    return build


def test_settle_skips_ocr_while_frame_is_still_changing(live):
    """翻页动画中间：两张签名不一致 → 一次 OCR 都不跑。"""
    rig = live([30, 200])
    assert rig.monitor.poll() is None
    assert rig.reads == 0, "画面还在动就去 OCR，读到的是过渡帧"
    assert rig.pending == 1, "画面一变就要立刻通知 UI 旧数据过期"


def test_settle_runs_ocr_once_frame_holds_still(live):
    rig = live([30, 30, 30])
    assert rig.monitor.poll() is None  # 桩说读不出，但确实走了 OCR
    assert rig.reads == 1


def test_result_is_dropped_when_frame_changes_during_ocr(live):
    """OCR 期间玩家又翻页：结果与当前选中不符，整份丢弃。"""
    rig = live([30, 30, 200])
    assert rig.monitor.poll() is None
    assert rig.reads == 1
    assert "丢弃" in rig.monitor.last_note


def test_force_read_bypasses_the_unchanged_check(live, monkeypatch):
    """F8 手动重读：画面没变也要再读一次。"""
    import hsr_overlay.monitor as m

    rig = live([30, 30, 30, 30, 30, 30])
    data, relic = _tiny_game()
    rig.monitor.data = data
    panel = ParsedPanel(relic=relic, slot="1", set_name="测试套装", level=0)

    def read(frame, _data, layout=None):
        rig.reads += 1
        return panel

    monkeypatch.setattr(m, "read_panel", read)

    rig.monitor.poll()
    reads = rig.reads
    rig.monitor.poll()
    assert rig.reads == reads, "画面没变不该重复 OCR"
    rig.monitor.poll(force=True)
    assert rig.reads == reads + 1


def test_panel_absent_only_after_repeated_failures(live):
    """一次读不出来可能只是动画没稳住；连续两次才算面板关了。"""
    rig = live([30, 30, 30, 60, 60, 60])
    rig.monitor.poll()
    assert rig.monitor.present is None
    rig.monitor.poll()
    assert rig.monitor.present is False


# ---------------------------------------------------------------- 切换太快：丢弃，但别卡住


def _static_panel(rig, monkeypatch):
    """读面板换成「永远成功」，用来单独观察调度逻辑。"""
    import hsr_overlay.monitor as m

    data, relic = _tiny_game()
    rig.monitor.data = data
    panel = ParsedPanel(relic=relic, slot="1", set_name="测试套装", level=0)

    def read(frame, _data, layout=None):
        rig.reads += 1
        return panel

    monkeypatch.setattr(m, "read_panel", read)
    return panel


def test_discarded_frame_is_still_read_once_it_settles(live, monkeypatch):
    """被丢弃的那一帧，画面稳住之后必须补读一次。

    实机症状：连点翻页停下来后，卡片永远停在「识别中」。原因是丢弃分支把
    `_sig` 更新成了最新帧，下一轮帧差于是说「没变化」，那件东西一次都没读过
    就再也不会读了。丢弃 ≠ 放弃，欠的账要记着。
    """
    rig = live([30, 200, 200, 200, 200, 200])
    _static_panel(rig, monkeypatch)

    assert rig.monitor.poll() is None, "画面还在动，本轮丢弃"
    assert rig.reads == 0, "画面没稳就去 OCR，白跑"
    report = rig.monitor.poll()
    assert report is not None, "画面已经稳住，这一件必须补读出来"


def test_fast_flipping_reads_only_the_final_relic(live, monkeypatch):
    """连点翻三页：中间几件直接丢弃，只读最后停住的那件。"""
    rig = live([10, 20, 30, 40, 60, 60, 60])
    _static_panel(rig, monkeypatch)

    assert rig.monitor.poll() is None  # 第 1 页：还在动
    assert rig.monitor.poll() is None  # 第 2 页：还在动
    assert rig.reads == 0, "追不上的帧不要硬追"
    assert rig.monitor.dropped == 2
    assert rig.monitor.poll() is not None
    assert rig.reads == 1, "只读最后停住的那一件"


def test_pending_is_cleared_when_the_same_relic_comes_back(live, monkeypatch):
    """A→B→A：最后回到 A，指纹与上一份报告相同，不出新结果也必须撤掉「识别中」。"""
    rig = live([30, 30, 30, 60, 60, 60])
    _static_panel(rig, monkeypatch)

    assert rig.monitor.poll() is not None
    assert rig.monitor.poll() is None, "同一件不该重复上报"
    assert rig.settled >= 1, "没新结果也要通知 UI 结束 pending"
    assert rig.monitor._dirty is False


def test_continuous_motion_does_not_stay_pending_forever(live):
    """一直走动画（永远稳不住）时，也要给出「暂不识别」，否则卡片永远灰着。"""
    rig = live([10, 20, 30, 40, 50, 60])
    for _ in range(3):
        rig.monitor.poll()
    assert rig.monitor.present is False
    assert "变化" in rig.monitor.last_note


def test_not_foreground_resets_presence(live, monkeypatch):
    """切出游戏再切回来，不该沿用「面板不在」的判断。"""
    import hsr_overlay.monitor as m

    rig = live([30, 30, 30, 60, 60, 60])
    rig.monitor.poll()
    rig.monitor.poll()
    assert rig.monitor.present is False

    monkeypatch.setattr(m, "is_foreground", lambda win: False)
    rig.monitor.poll()
    assert rig.monitor.present is None


# ---------------------------------------------------------------- 去重不能挡住「重新打开同一件」

def _tiny_game():
    """最小可用数据集：一件头部，主词条生命值，没有副词条。"""
    from hsr_overlay.game_data import GameData
    from hsr_overlay.models import AffixInfo, Relic, RollSpec

    data = GameData(
        rolls={"SpeedDelta": RollSpec(base=2.0, step=0.2)},
        main_affixes={"1": {"HPDelta": {"base": 112.0, "step": 0.0}}},
        affix_names={
            "HPDelta": AffixInfo("生命值", False),
            "SpeedDelta": AffixInfo("速度", False),
        },
        characters={},
        relic_sets={"0": "测试套装"},
    )
    relic = Relic(relic_id="r1", slot="1", set_id="0", level=0, rarity=5,
                  main_key="HPDelta", main_value=112.0, substats=[])
    return data, relic


def test_reopening_the_same_relic_reports_again(live, monkeypatch):
    """关掉面板 → 再打开同一件，必须重新上报。

    指纹去重原本是为了「同一件只上报一次」。但面板关掉时卡片被清空了，
    这时同一件再打开反而被判成「没变化」，卡片就永远空着——用户会以为
    工具坏了，或者更糟：把上一次的残影当成这一件。
    """
    import hsr_overlay.monitor as m

    rig = live([30, 30, 30])
    data, relic = _tiny_game()
    rig.monitor.data = data

    panel_ok = ParsedPanel(relic=relic, slot="1", set_name="测试套装", level=0)
    panel_empty = ParsedPanel(warnings=["未识别到部位"])

    queue = [panel_ok, panel_empty, panel_empty, panel_ok]

    def read(frame, _data, layout=None):
        rig.reads += 1
        return queue.pop(0) if queue else panel_ok

    monkeypatch.setattr(m, "read_panel", read)
    # 每轮都要「画面变了」，否则第二轮直接被帧差挡掉，测不到去重
    # 四轮 × 每轮 3 次抓帧（首帧 / 稳定确认 / 识别后复核），每轮画面都要变
    rig.frames = [30] * 3 + [60] * 3 + [90] * 3 + [120] * 3

    assert rig.monitor.poll() is not None, "第一次打开应该出结果"
    rig.monitor.poll()          # 第一次读失败
    assert rig.monitor.poll() is None
    assert rig.monitor.present is False, "连续失败应判定面板不在"

    assert rig.monitor.poll() is not None, "重新打开同一件必须再上报一次"


def test_two_relics_with_same_stats_are_not_confused(live, monkeypatch):
    """+0 的遗器经常「同部位、同主词条、没副词条」，不同套装会撞成同一个指纹。

    撞了以后翻页卡片不更新，显示的套装名还是上一件——这正是用户要杜绝的
    「浮窗和当前选中不一致」。所以指纹里必须带上套装名。
    """
    import hsr_overlay.monitor as m

    rig = live([30] * 3 + [60] * 3)
    data, relic = _tiny_game()
    rig.monitor.data = data

    panels = [
        ParsedPanel(relic=relic, slot="1", set_name="流星追迹的怪盗", level=0),
        ParsedPanel(relic=relic, slot="1", set_name="过客", level=0),
    ]

    def read(frame, _data, layout=None):
        rig.reads += 1
        return panels.pop(0) if panels else ParsedPanel(relic=relic, set_name="过客")

    monkeypatch.setattr(m, "read_panel", read)

    assert rig.monitor.poll() is not None
    again = rig.monitor.poll()
    assert again is not None, "换了套装就是另一件，必须重新上报"
    assert again.panel.set_name == "过客"


def test_abort_round_releases_the_pending_debt(live):
    """抓帧/OCR 抛错时也要结账，否则每轮都重试同一件失败的事，卡片永远灰着。"""
    rig = live([10, 20, 30, 40])
    assert rig.monitor.poll() is None
    assert rig.monitor._dirty is True
    rig.monitor.abort_round("识别异常：boom")
    assert rig.monitor._dirty is False
    assert "异常" in rig.monitor.last_note
