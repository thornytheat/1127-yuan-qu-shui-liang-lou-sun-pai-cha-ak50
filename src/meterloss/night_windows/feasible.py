"""观测不全夜窗的可行流量区间。

跨窗抄表只记录整段脉冲，窗内的真实分布不可观测。本模块不按均匀流量猜测，
而是按每个抄表区间的物理上限（升/分钟）推导落在夜窗内的可行升数上下界，
全程使用 :class:`Fraction` 保留未舍入的余流，供漏损分级做精确判定。

半开区间按重叠分钟分摊，同一段水量跨越相邻夜窗时只计一次：
各窗分摊量之和恒等于抄表区间的整段升数。
"""
from dataclasses import dataclass
from fractions import Fraction

from .contracts import NightWindow
from .integration import instant_overlap
from ..meter_ingress.contracts import Span


@dataclass(frozen=True, slots=True)
class WindowFeasibility:
    """单个夜窗内某块表的可行水量与可行余流（升/分钟）。"""

    meter: str
    sector: str
    night: str
    start: int
    full_minutes: int
    covered_minutes: int
    apportioned_l: Fraction
    feasible_low_l: Fraction
    feasible_high_l: Fraction
    has_interval: bool
    excluded: str | None

    @property
    def low_rate(self):
        return self.feasible_low_l / self.full_minutes

    @property
    def high_rate(self):
        return self.feasible_high_l / self.full_minutes

    @property
    def even_rate(self):
        """按均匀流量估算的窗内余流，仅用于对照，不参与分级。"""
        if not self.covered_minutes:
            return None
        return self.apportioned_l / self.covered_minutes

    def describe(self):
        return {
            "meter": self.meter,
            "sector": self.sector,
            "night": self.night,
            "full_minutes": self.full_minutes,
            "covered_minutes": self.covered_minutes,
            "coverage": round(self.covered_minutes / self.full_minutes, 3),
            "apportioned_l": round(float(self.apportioned_l), 6),
            "feasible_low_lpm": round(float(self.low_rate), 6),
            "feasible_high_lpm": round(float(self.high_rate), 6),
            "even_estimate_lpm": round(float(self.even_rate), 6) if self.even_rate is not None else None,
            "has_interval": self.has_interval,
            "excluded": self.excluded,
        }


def _span_limit(span: Span, rate_limits) -> Fraction:
    limit = rate_limits.get((span.sector, span.meter))
    if limit is None:
        raise ValueError(f"缺少 {span.meter} 的可行流量上限")
    if limit <= 0:
        raise ValueError("可行流量上限须为正")
    return Fraction(limit).limit_denominator(10**9)


def feasible_window(meter, sector, spans, window, rate_limits):
    """计算一块表在单个夜窗内的可行升数区间。

    对每个与夜窗半开重叠的抄表区间 [left, right)：
    - 落在窗内的升数最多为 整段升数 与 上限流量×窗内分钟 的较小者；
    - 落在窗内的升数最少为 整段升数减去上限流量可排出到窗外的部分，且不小于零；
    - 整段都在窗内时上下界都等于实际升数（跨窗分摊不改变事实读数）。
    """
    full = window.stop - window.start
    covered = 0
    low = high = Fraction(0)
    apportioned = Fraction(0)
    for span in spans:
        if span.meter != meter or span.sector != sector:
            continue
        overlap = instant_overlap(span.left, span.right, window.start, window.stop)
        if overlap == 0:
            continue
        covered += overlap
        ceiling = _span_limit(span, rate_limits)
        liters = Fraction(span.liters)
        # 与 integration.measure 完全一致的半开区间按分钟分摊（仅作均匀流量对照）。
        apportioned += liters * overlap / span.length
        outside = span.length - overlap
        piece_high = min(liters, ceiling * overlap)
        piece_low = max(Fraction(0), liters - ceiling * outside)
        if overlap >= span.length:
            piece_low = piece_high = liters
        low += piece_low
        high += piece_high
    if low > high:
        raise ValueError("可行流量下界超过上界，抄表区间或流量上限有误")
    return WindowFeasibility(
        meter=meter,
        sector=sector,
        night=window.key,
        start=window.start,
        full_minutes=full,
        covered_minutes=covered,
        apportioned_l=apportioned,
        feasible_low_l=low,
        feasible_high_l=high,
        has_interval=covered > 0,
        excluded=window.flush and "计划冲洗" or window.industrial and "夜班生产" or None,
    )


def feasible_nights(spans, night_specs, rate_limits, minimum=.8):
    """按分区夜窗逐表给出可行流量区间。

    夜窗解析与 :mod:`meterloss.night_windows.integration` 共用同一套半开区间约定，
    跨相邻夜窗的同一抄表区间在各窗按分钟分摊，合计仍是整段升数，绝不重复计数。
    """
    windows = tuple(NightWindow.parse(row) for row in night_specs)
    by_sector = {}
    for window in windows:
        by_sector.setdefault(window.sector, []).append(window)
    meters = sorted({(span.sector, span.meter) for span in spans})
    report = []
    for sector, meter in meters:
        meter_spans = [span for span in spans if span.sector == sector and span.meter == meter]
        for window in sorted(by_sector.get(sector, ()), key=lambda item: item.start):
            entry = feasible_window(meter, sector, meter_spans, window, rate_limits)
            if entry.excluded is None and entry.covered_minutes / entry.full_minutes < minimum:
                object.__setattr__(entry, "excluded", "覆盖不足")
            report.append(entry)
    return tuple(report)


def apportionment_conserves(spans, night_specs):
    """核验跨窗分摊的守恒性：每个抄表区间在所有夜窗中的分摊量之和等于整段升数。"""
    windows = tuple(NightWindow.parse(row) for row in night_specs)
    for span in spans:
        shared = Fraction(0)
        for window in windows:
            if window.sector != span.sector:
                continue
            overlap = instant_overlap(span.left, span.right, window.start, window.stop)
            if overlap:
                shared += Fraction(span.liters * overlap, span.length)
        if shared not in (Fraction(0), Fraction(span.liters)):
            raise ValueError("跨窗水量分摊不守恒")
    return True
