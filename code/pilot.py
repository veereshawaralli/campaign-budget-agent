"""Frozen development manifest and two invented, input-only cases. No answers or SQL writes."""
from campaign.schema import Request
from datetime import date

DEVELOPMENT=("case_01","case_06","case_12","case_16","case_24","case_30","case_33","case_34")
SYNTHETIC=("synthetic_margin","synthetic_routing")


def inputs(cid):
    if cid not in SYNTHETIC:
        raise ValueError("Unknown pilot case")
    finance=cid==SYNTHETIC[0]
    day="2026-08-12"
    question=("Select one signed reservation to maximize net value. No partial blocks. "
              "Use the quoted amount and round the projected count down. Deduct the incentive once."
              if finance else
              "Compare the randomized caption arms across distinct deliveries. Explain any confounding. "
              "Check the pending routing cohort with 100 checkouts. The handoff records 1 misroutes among the 98 adjudicated. "
              "There are 2 unresolved checkouts. Apply the worst-case rate and explain when a change would be justified.")
    req=Request(case_id=cid,campaign_id="lab_campaign",question=question,as_of=date.fromisoformat(day),
                decision_deadline=date(2026,8,13),budget_usd=70,objective="net_value" if finance else "max_confirmed_outcomes",
                success_event="completed_checkout",outcome_value_usd=None,incentive_cost_usd=1 if finance else None,
                secondary_metric="routing_error_rate",secondary_operator="<=",secondary_limit_pct=3)
    scope=dict(case_id=cid,scope_id="town",region="River",eligible=1,language="en",channel="feed",
               platform="demo",audience="new customers",age_band="all",os="any",device="mobile",max_spend_usd=70)
    data=dict(brief="lab_campaign\n**Qualifying outcome** First completed checkout per distinct customer.",
              case_scopes=[scope],ads=[],ad_limits=[],delivery_report=[],outcome_reports=[],secondary_reports=[],
              ab_tests=[],peer_scopes=[],peer_deliveries=[],video_segment_metrics=[],calls=[dict(tool="synthetic",id=cid)])
    for ad,cost,unit in (("north",60,9),("south",50,4)):
        data["ads"].append(dict(ad_id=ad,campaign_id=req.campaign_id,ad_source="campaign",ad_copy="Start "+ad,
                                cta="Try" if finance or ad=="north" else "Start",media_path=""))
        data["ad_limits"].append(dict(scope_id="town",ad_id=ad,limit_id="limit_"+ad,max_spend_usd=cost,
            remaining_capacity=12,reported_on=day,effective_on=day,reason=(
            f"Signed indivisible booking. Contribution is ${unit} per checkout before the per-order incentive."
            if finance else "Signed approval for this market.")))
    for i,ad in enumerate(["north","south"] if finance else ["north","north","south"]):
        key="flight"+str(i)
        data["delivery_report"].append(dict(delivery_id=key,scope_id="town",ad_id=ad,delivery_date="2026-08-02",
                                            spend_usd=[40,35,65][i]))
        data["outcome_reports"].append(dict(delivery_id=key,report_id="out_"+key,stage="outcome",
            measurement_definition="Signed first completed checkout.",event=req.success_event,count=[9,8,14][i],
            reported_on=day,settles_on=None))
        data["secondary_reports"].append(dict(delivery_id=key,report_id="guard_"+key,metric=req.secondary_metric,
            numerator=None if i==2 else 1,denominator=100,window_days=7,reported_on=day,
            settles_on="2026-08-15" if i==2 else None))
        if not finance:
            data["ab_tests"].append(dict(delivery_id=key,comparison_id="trial",arm_id="group_"+ad,
                assignment_method="Randomized across disjoint cohorts with no overlap.",
                changed_element="caption and CTA",held_fixed="market, offer and audience",reported_on=day))
    return req,data


class Lab:
    def __init__(self,root):
        self.root=root

    def load(self,req):
        return inputs(req.case_id)[1]
