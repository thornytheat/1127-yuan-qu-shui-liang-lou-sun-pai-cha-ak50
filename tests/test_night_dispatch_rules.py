from fractions import Fraction

import pytest

from meterloss.meter_ingress.contracts import Span
from meterloss.night_windows.contracts import NightWindow
from meterloss.night_windows.feasible import (
    feasible_nights,
    feasible_window,
    apportionment_conserves,
)
from meterloss.night_windows.integration import measure
from meterloss.loss_screen.feasible_dispatch import (
    ACTION_HOLD,
    ACTION_REREAD,
    ACTION_SURVEY,
    alarm_decision,
    classify_feasible_window,
    classify_meter_windows,
)
from meterloss.field_rounds.assignment import round_book
from meterloss.field_rounds.replan import has_departed, replan
from meterloss.loss_screen.contracts import Track


def window(key="夜甲", start=30, stop=90, sector="环东", **edits):
    values = dict(key=key, start=start, stop=stop, target=True, industrial=False,
                  flush=False, rain=0, sector=sector, pipe_kpa=420, ambient=9)
    values.update(edits)
    return NightWindow(**values)


def span(left, right, liters, meter="M1", sector="环东", isolated=False):
    return Span(meter, sector, left, right, liters, isolated, False)


def limits(value=10, meter="M1", sector="环东"):
    return {(sector, meter): value}


# --- R2/R3：跨窗抄表的可行流量区间与半开分摊 ---------------------------------

def test_cross_window_span_keeps_feasible_range_not_uniform_guess():
    # 60 分钟 240 升的抄表区间横跨两个相邻夜窗，窗内真实分布不可观测。
    pulse = span(30, 90, 240)
    first = feasible_window("M1", "环东", [pulse], window("夜甲", 30, 60), limits())
    second = feasible_window("M1", "环东", [pulse], window("夜乙", 60, 90), limits())
    # 上限 10 L/min：窗内最多放 240 升，最少可以为 0（整段水量都可落在另一窗）。
    assert first.feasible_low_l == 0 and first.feasible_high_l == 240
    assert first.low_rate == 0 and first.high_rate == Fraction(8)
    assert second.feasible_low_l == 0 and second.feasible_high_l == 240
    # 均匀流量估算只是对照值，分级不得使用它。
    assert first.even_rate == 4


def test_half_open_apportionment_counts_cross_window_volume_once():
    pulse = span(30, 90, 240)
    specs = [window("夜甲", 30, 60).as_record(), window("夜乙", 60, 90).as_record()]
    a = measure("M1", [pulse], window("夜甲", 30, 60))
    b = measure("M1", [pulse], window("夜乙", 60, 90))
    assert a.total_l + b.total_l == 240
    assert apportionment_conserves([pulse], specs)
    # 同一份台账逐窗复核，结论与单窗一致且不重复计水。
    rows = feasible_nights([pulse], specs, limits())
    assert sum(row.feasible_high_l for row in rows) == Fraction(480)  # 各窗独立极值，非实抄翻倍
    assert sum(measure("M1", [pulse], NightWindow.parse(spec)).total_l for spec in specs) == 240


def test_span_fully_inside_window_pins_both_bounds_to_actual_liters():
    pulse = span(15, 45, 180)
    entry = feasible_window("M1", "环东", [pulse], window(start=15, stop=75), limits())
    assert entry.feasible_low_l == entry.feasible_high_l == 180
    assert entry.low_rate == entry.high_rate == Fraction(3)


def test_feasible_lower_bound_uses_physical_capacity_outside_window():
    # 整段 40 分钟 200 升（上限 10），窗内 30 分钟：窗外 10 分钟最多带走 100 升。
    pulse = span(20, 60, 200)
    entry = feasible_window("M1", "环东", [pulse], window(start=30, stop=60), limits())
    assert entry.feasible_low_l == 100 and entry.feasible_high_l == 200
    assert entry.low_rate == Fraction(10, 3) and entry.high_rate == Fraction(20, 3)


# --- R1：全区间告警先听漏，部分流量告警先补抄 --------------------------------

def test_leak_holding_across_full_feasible_range_dispatches_survey_first():
    # 窗内可行余流恰为 3 L/min，告警线 2.5：任何可行流量都触发，先听漏不等补抄。
    pulse = span(15, 45, 180)
    entry = feasible_window("M1", "环东", [pulse], window(start=15, stop=75), limits())
    verdict = classify_feasible_window(entry, 2.5)
    assert verdict.action == ACTION_SURVEY and verdict.always_alarm


def test_only_partial_feasible_flow_alarming_dispatches_reread():
    # 可行余流 [0, 8] L/min，告警线 5.5：均匀估算会误派，先补抄。
    pulse = span(30, 90, 240)
    entry = feasible_window("M1", "环东", [pulse], window(start=30, stop=60), limits())
    verdict = classify_feasible_window(entry, 5.5)
    assert verdict.action == ACTION_REREAD and verdict.alarm_within_range
    assert not verdict.always_alarm


def test_whole_feasible_range_below_alarm_holds_without_ticket():
    pulse = span(15, 45, 60)  # 整窗 60 分钟 → 1 L/min
    entry = feasible_window("M1", "环东", [pulse], window(start=15, stop=75), limits())
    verdict = classify_feasible_window(entry, 5.5, allow_hold=True)
    assert verdict.action == ACTION_HOLD and verdict.never_alarm


def test_meter_level_verdict_survey_overrides_other_nights():
    survey_pulse = span(15, 45, 300)  # 5 L/min 恒定
    reread_pulse = span(200, 260, 240)
    specs = [window("夜甲", start=15, stop=75).as_record(),
             window("夜乙", start=200, stop=260).as_record()]
    rows = feasible_nights([survey_pulse, reread_pulse], specs, limits())
    verdict = classify_meter_windows(rows, 4.0)
    assert verdict.action == ACTION_SURVEY


# --- R4：整夜无可用抄表区间排补抄；不可比夜窗同样补抄 -------------------------

def test_night_without_any_reading_interval_dispatches_reread():
    entry = feasible_window("M1", "环东", [], window(), limits())
    verdict = classify_feasible_window(entry, 5.5)
    assert verdict.action == ACTION_REREAD and "无可用抄表区间" in verdict.reason


def test_missing_or_nonpositive_rate_limit_is_rejected():
    pulse = span(30, 60, 100)
    with pytest.raises(ValueError, match="上限"):
        feasible_window("M1", "环东", [pulse], window(), {})
    with pytest.raises(ValueError, match="上限"):
        feasible_window("M1", "环东", [pulse], window(), {("环东", "M1"): 0})


def test_meter_verdict_without_any_night_returns_none():
    assert classify_meter_windows([], 5.5) is None


def test_under_covered_and_excluded_nights_require_reread():
    pulse = span(30, 45, 60)  # 60 分钟窗只覆盖 15 分钟
    specs = [window().as_record()]
    rows = feasible_nights([pulse], specs, limits(), minimum=.8)
    assert rows[0].excluded == "覆盖不足"
    assert classify_feasible_window(rows[0], 5.5).action == ACTION_REREAD
    flush = feasible_window("M1", "环东", [span(30, 80, 100)], window(flush=True), limits())
    assert classify_feasible_window(flush, 5.5).action == ACTION_REREAD


# --- R6：贴近告警线时用未舍入余流判级 ----------------------------------------

@pytest.mark.parametrize(("exact", "alarm", "expected"), [
    (Fraction(5499, 1000), Fraction(55, 10), False),   # 5.499 四舍五入成 5.5，但真值未压线
    (Fraction(55, 10), Fraction(55, 10), True),        # 恰好压线，严格 >= 触发
    (Fraction(5501, 1000), Fraction(55, 10), True),
])
def test_unrounded_residual_flow_decides_grade(exact, alarm, expected):
    assert alarm_decision(exact, alarm) is expected


def test_rounding_to_display_precision_cannot_flip_dispatch():
    # 抄表区间与夜窗完全对齐，真实余流 5.4999 L/min，展示保留两位小数会显示 5.50，
    # 但派次必须按未舍入真值留在观察。
    below = span(15, 75, Fraction(54999, 10000) * 60, meter="M1")
    entry = feasible_window("M1", "环东", [below], window(start=15, stop=75),
                            limits(50, meter="M1"))
    assert entry.low_rate == entry.high_rate == Fraction(54999, 10000)
    verdict = classify_feasible_window(entry, 5.5, allow_hold=True)
    assert verdict.action == ACTION_HOLD
    assert round(float(entry.high_rate), 2) == 5.5  # 舍入后看似压线
    # 真值恰好 5.5 L/min（舍入后显示相同）必须派听漏，不能被舍入误差降级。
    edge = feasible_window("M2", "环东", [span(15, 75, 330, meter="M2")],
                           window(start=15, stop=75), limits(50, meter="M2"))
    edge_verdict = classify_feasible_window(edge, 5.5)
    assert round(float(edge.high_rate), 2) == 5.5
    assert edge_verdict.action == ACTION_SURVEY


# --- R5：迟到记录补齐断档后，未出发改派、已出发保留原派次 ---------------------

def finding(key, state, excess=4):
    return Track(key, "南区", state, 2, 2, excess, .2, 2, "A", "依据", None)


def crew():
    return dict(name="巡检一组", zones=["南区"], hours=300, acoustic=True, valve=True,
                max_cases=4, base="南区", starts=60)


def test_departed_ticket_keeps_original_dispatch_while_pending_regrades():
    initial_tracks = [finding("W1", "关阀仍过水"), finding("W2", "需补采", 0),
                      finding("W3", "疑似持续漏损")]
    booked = round_book(initial_tracks, [crew()], 2, {})
    by_meter = {work.meter: work for work in booked}
    assert by_meter["W1"].state == "已派单" and by_meter["W1"].from_minute == 60
    assert by_meter["W2"].state == "下一轮"

    # 迟到记录补齐后 W2 升级为持续漏损；此刻 W1 已出发。
    revised = [finding("W1", "关阀仍过水"), finding("W2", "疑似持续漏损", 7),
               finding("W3", "疑似持续漏损")]
    merged, changes = replan(booked, revised, [crew()], 3, {}, now=100)
    final = {work.meter: work for work in merged}
    kept = next(change for change in changes if change.meter == "W1")
    moved = next(change for change in changes if change.meter == "W2")
    assert kept.kept and final["W1"] == by_meter["W1"]
    assert not moved.kept and moved.prior_state == "下一轮" and moved.after_state == "已派单"
    assert final["W2"].state == "已派单"


def test_before_departure_every_ticket_is_regraded_freely():
    initial_tracks = [finding("W1", "关阀仍过水")]
    booked = round_book(initial_tracks, [crew()], 2, {})
    revised = [finding("W1", "观察", 0)]
    merged, changes = replan(booked, revised, [crew()], 2, {}, now=0)
    assert not any(change.kept for change in changes)
    assert {work.meter for work in merged} == {"W1"}
    assert merged[0].state == "归档"


def test_replan_records_new_and_removed_meters():
    booked = round_book([finding("W1", "需补采", 0)], [crew()], 2, {})
    revised = [finding("W2", "疑似持续漏损", 6)]
    _, changes = replan(booked, revised, [crew()], 2, {}, now=0)
    catalog = {change.meter: change for change in changes}
    assert catalog["W1"].after_state == "未复算"
    assert catalog["W2"].prior_state == "未记录"


def test_has_departed_requires_started_dispatch():
    pending = Work_like("W", "下一轮", None)
    departed = Work_like("W", "已派单", 60)
    assert not has_departed(pending, 100)
    assert has_departed(departed, 60) and not has_departed(departed, 59)


def Work_like(meter, state, from_minute):
    from meterloss.field_rounds.contracts import Work
    return Work(meter, "南区", "夜间听漏", "巡检一组" if state == "已派单" else None,
                35 if state == "已派单" else 20, from_minute,
                from_minute + 35 if from_minute is not None else None, state, "")
