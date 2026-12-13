"""Read-only request-size and potential pairing inventory. No calls, contracts or predictions."""
from collections import defaultdict
import json
from campaign.store import Store,requests
from campaign.runner import CODE
from campaign.gemini_pair import pack


def inventory():
    source=Store(CODE.parent/"dataset")
    groups=defaultdict(list)
    pairs=singles=0
    try:
        for req in requests(source.root,False):
            groups[req.campaign_id].append(req)
        while any(groups.values()):
            names=sorted((k for k in groups if groups[k]),key=lambda k:-len(groups[k]))
            req=groups[names[0]].pop()
            left=(req,source.load(req))
            for other in names[1:]:
                second=groups[other][-1]
                try:
                    pack([left,(second,source.load(second))])
                except ValueError:
                    continue
                groups[other].pop()
                pairs+=1
                break
            else:
                singles+=1
    finally:
        source.close()
    return dict(requests=pairs*2+singles,structurally_pairable_groups=pairs,unpaired=singles,
                model_equivalence_verified=False,production_enabled=False)


if __name__=="__main__":
    print(json.dumps(inventory(),indent=2))
