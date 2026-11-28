from .integration import slice_nights
from .feasible import feasible_nights

def build_baseline(spans,night_specs):
    records=slice_nights(spans,night_specs)
    training=tuple(row for row in records if row.excluded is None and not row.target)
    return training,tuple(row for row in records if row.target),tuple(row for row in records if row.excluded)

def summarize_rates(daily):
    return [{"meter":row.meter,"sector":row.sector,"night":row.night,"minutes":row.minutes,
             "coverage":round(row.coverage,3),"rate_lpm":round(row.rate,3) if row.rate is not None else None,
             "isolation_rate":round(row.test_rate,3) if row.test_rate is not None else None,
             "status":row.excluded or "可比较"} for row in daily]

def rate_limits_from_readings(raw_readings):
    """从原始抄表台账提取每块表的物理流量上限（升/分钟）。"""
    limits={}
    for row in raw_readings:
        limits[(row["sector"],row["meter"])]=row["max_rate"]
    return limits

def feasible_evidence(spans,night_specs,rate_limits,minimum=.8):
    """观测不全夜窗的可行流量区间证据（精确分数，展示层才舍入）。"""
    return [entry.describe() for entry in feasible_nights(spans,night_specs,rate_limits,minimum)]

