from dataclasses import asdict
from .contracts import LossPolicy
from .scoring import screen,tail_probability
from .feasible_dispatch import classify_feasible_window

def assess(baseline,samples,usage,controls):
    policy=LossPolicy.parse(controls)
    findings=screen(baseline,samples,usage,policy)
    return policy,findings

def evidence(findings, policy):
    out=[]
    for item in findings:
        row=asdict(item)
        row["version"]=policy.version
        row["followup"]=item.status in {"关阀仍过水","疑似持续漏损","人工复核"}
        out.append(row)
    return out

def feasible_dispatch_evidence(feasibility_entries, policy):
    """观测不全水表按可行余流区间裁决本班听漏/补抄动作。

    使用关阀余流阈作为告警线，全程精确分数比较，展示舍入不参与判级。
    """
    return [classify_feasible_window(entry, policy.isolation_alarm).describe()
            for entry in feasibility_entries]
