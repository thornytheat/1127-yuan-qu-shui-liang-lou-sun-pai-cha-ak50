"""迟到记录补齐断档后的工单改派。

重算分级后：

* 已出发（已派单且已到开始时刻）的工单保留原派次，现场不撤回；
* 尚未出发的工单（含下一轮、值班协调、归档等）按重算分级重新配次。

改派只在原工单集合内进行，重算后消失的表不再进入新派次，并逐条留痕。
"""
from dataclasses import dataclass

from .assignment import round_book
from .contracts import Work

DEPARTED_STATE = "已派单"


@dataclass(frozen=True, slots=True)
class ReplanChange:
    meter: str
    prior_state: str
    after_state: str
    prior_crew: str | None
    new_crew: str | None
    kept: bool
    reason: str

    def describe(self):
        return {
            "meter": self.meter,
            "prior_state": self.prior_state,
            "after_state": self.after_state,
            "prior_crew": self.prior_crew,
            "new_crew": self.new_crew,
            "kept": self.kept,
            "reason": self.reason,
        }


def has_departed(work: Work, now: int) -> bool:
    """已派单且到达现场开始时刻即视为已出发。"""
    return work.state == DEPARTED_STATE and work.from_minute is not None and work.from_minute <= now


def replan(previous_work, revised_tracks, rosters, capacity, walks, now):
    """按重算分级重新配次，保留已出发工单的原派次。

    ``previous_work`` 为迟到记录补齐前的本班工单，``revised_tracks`` 为补齐后
    重新筛查得到的分级（:class:`~meterloss.loss_screen.contracts.Track`）。
    """
    if type(capacity) is not int or not 1 <= capacity <= 100:
        raise ValueError("巡检容量须在 1 至 100")
    prior = {work.meter: work for work in previous_work}
    revised = {track.meter: track for track in revised_tracks}

    kept = tuple(work for meter, work in sorted(prior.items())
                 if meter in revised and has_departed(work, now))
    pending_tracks = tuple(track for meter, track in sorted(revised.items())
                           if meter not in {work.meter for work in kept})

    # 未出发工单按重算分级重新走同一套优先队列与班组约束。
    rerouted = round_book(pending_tracks, rosters, capacity, walks)
    rerouted_map = {work.meter: work for work in rerouted}

    merged = list(kept)
    changes = []
    for meter in sorted(set(prior) | set(revised)):
        old = prior.get(meter)
        new = rerouted_map.get(meter)
        if old is not None and meter in {work.meter for work in kept}:
            changes.append(ReplanChange(meter, old.state, old.state, old.crew, old.crew,
                                        True, "已出发，保留原派次"))
            continue
        if new is not None:
            merged.append(new)
        if old is None:
            reason = "补齐断档后新进入分级"
            changes.append(ReplanChange(meter, "未记录",
                                        new.state if new else "未复算",
                                        None, new.crew if new else None,
                                        False, reason))
        elif new is None:
            changes.append(ReplanChange(meter, old.state, "未复算", old.crew, None,
                                        False, "重算后不再需要工单"))
        elif (old.state, old.crew, old.from_minute) != (new.state, new.crew, new.from_minute):
            changes.append(ReplanChange(meter, old.state, new.state, old.crew, new.crew,
                                        False, "未出发，按重算分级改派"))
        else:
            changes.append(ReplanChange(meter, old.state, new.state, old.crew, new.crew,
                                        False, "分级未变，派次维持"))
    return tuple(sorted(merged, key=lambda work: work.meter)), tuple(changes)
