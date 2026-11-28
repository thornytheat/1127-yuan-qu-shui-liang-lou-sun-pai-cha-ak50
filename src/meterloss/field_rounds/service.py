from collections import defaultdict
from dataclasses import asdict
from .assignment import round_book
from .replan import replan

def route_work(findings, roster, capacity):
    return round_book(findings,roster["crews"],capacity,roster["walks"])

def regrade_after_late_readings(previous_work, revised_tracks, roster, capacity, now):
    """迟到记录补齐断档后的改派：已出发保留原派次，未出发按重算分级改派。"""
    merged, changes = replan(previous_work, revised_tracks, roster["crews"],
                             capacity, roster["walks"], now)
    return merged, [change.describe() for change in changes]

def details(work):
    return [asdict(job) for job in work]

def crew_summary(work):
    totals=defaultdict(int)
    for row in work:
        if row.crew:
            totals[row.crew]+=row.minutes
    return dict(sorted(totals.items()))
