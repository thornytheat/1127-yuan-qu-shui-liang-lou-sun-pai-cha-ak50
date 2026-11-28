"""观测不全水表的本班工单裁决。

两条业务原则：

1. 漏损在整个可行流量区间内都成立 → 不必等补抄，本班先派听漏，避免错过听漏时段；
2. 只有部分可行流量会越过告警线 → 均匀流量估算会误派，先派补抄，拿到真实读数再定级。

所有阈值比较都使用 :class:`Fraction` 精确算术。展示层可以把余流四舍五入，
但贴近告警线时只能用未舍入的余流判级，舍入误差不得改变派次。
整夜没有任何可用抄表区间时直接排补抄。
"""
from dataclasses import dataclass
from fractions import Fraction

from ..night_windows.feasible import WindowFeasibility

# 裁决动作与巡检配次中的任务口径保持一致。
ACTION_SURVEY = "听漏"
ACTION_REREAD = "补抄"
ACTION_HOLD = "观察"


@dataclass(frozen=True, slots=True)
class FeasibleVerdict:
    meter: str
    sector: str
    night: str
    action: str
    low_rate: Fraction
    high_rate: Fraction
    alarm_rate: Fraction
    reason: str

    @property
    def alarm_within_range(self):
        return self.low_rate < self.alarm_rate <= self.high_rate

    @property
    def always_alarm(self):
        return self.low_rate >= self.alarm_rate

    @property
    def never_alarm(self):
        return self.high_rate < self.alarm_rate

    def describe(self):
        return {
            "meter": self.meter,
            "sector": self.sector,
            "night": self.night,
            "action": self.action,
            "feasible_low_lpm": round(float(self.low_rate), 6),
            "feasible_high_lpm": round(float(self.high_rate), 6),
            "alarm_lpm": round(float(self.alarm_rate), 6),
            "reason": self.reason,
        }


def _fraction(value) -> Fraction:
    if isinstance(value, Fraction):
        return value
    return Fraction(str(value))


def classify_feasible_window(entry: WindowFeasibility, alarm_rate, *, allow_hold=False):
    """对单个夜窗的可行余流区间裁决本班动作。

    判定顺序（全部为精确比较，不含任何舍入）：

    * 夜窗因冲洗/生产/覆盖不足而不可比，或整夜无可用抄表区间 → 补抄；
    * 可行下界已达到告警线 → 漏损在可行流量范围内都成立 → 听漏；
    * 告警线落在可行区间内部 → 仅部分流量触发告警 → 补抄；
    * 可行上界仍低于告警线 → 不告警（按需保留观察）。
    """
    alarm = _fraction(alarm_rate)
    if entry.excluded is not None or not entry.has_interval:
        reason = "整夜无可用抄表区间" if not entry.has_interval else f"夜窗不可比：{entry.excluded}"
        return FeasibleVerdict(entry.meter, entry.sector, entry.night, ACTION_REREAD,
                               entry.low_rate, entry.high_rate, alarm, reason)
    low, high = entry.low_rate, entry.high_rate
    if low >= alarm:
        reason = "可行余流下界仍不低于告警线，漏损在可行流量范围内都成立"
        action = ACTION_SURVEY
    elif high < alarm:
        reason = "可行余流上界仍低于告警线"
        action = ACTION_HOLD if allow_hold else ACTION_REREAD
    else:
        reason = "仅部分可行流量越过告警线，均匀流量估算会误派"
        action = ACTION_REREAD
    return FeasibleVerdict(entry.meter, entry.sector, entry.night, action, low, high, alarm, reason)


def classify_meter_windows(entries, alarm_rate):
    """一块表多个夜窗的合并裁决。

    任一可比夜窗在整个可行区间内都告警 → 听漏；
    否则只要存在需要补抄才能定论的夜窗（含整夜无区间）→ 补抄；
    全部夜窗都明确不告警 → 观察。没有任何夜窗证据时返回 ``None``。
    """
    if not entries:
        return None
    verdicts = [classify_feasible_window(entry, alarm_rate, allow_hold=True) for entry in entries]
    meter = entries[0].meter
    sector = entries[0].sector
    nights = "、".join(v.night for v in verdicts)
    low = min(v.low_rate for v in verdicts)
    high = max(v.high_rate for v in verdicts)
    alarm = verdicts[0].alarm_rate
    if any(v.action == ACTION_SURVEY for v in verdicts):
        return FeasibleVerdict(meter, sector, nights, ACTION_SURVEY, low, high, alarm,
                               "存在全可行区间告警的夜窗，本班先听漏")
    if any(v.action == ACTION_REREAD for v in verdicts):
        chosen = next(v for v in verdicts if v.action == ACTION_REREAD)
        return FeasibleVerdict(meter, sector, nights, ACTION_REREAD, low, high, alarm, chosen.reason)
    return FeasibleVerdict(meter, sector, nights, ACTION_HOLD, low, high, alarm,
                           "各夜窗可行余流均低于告警线")


def alarm_decision(exact_rate, alarm_rate):
    """未舍入余流与告警线的精确比较。

    供筛查环节在贴近告警线时调用：先按精确值定级，展示用的舍入值不得参与裁决，
    因此四舍五入后看似压线的记录不会改变派次。
    """
    return _fraction(exact_rate) >= _fraction(alarm_rate)
