"""Commercial authority is separate from observations, budgets and end-customer offers."""
import re
from datetime import date, datetime
from decimal import Decimal
from .terms import Price, Slot, current_limits
from .reference_domains import rows

USD=r"\$(\d+(?:\.\d{1,2})?)(?![\d,]|\.\d)"
INACTIVE=re.compile(r"\b(?:provisional|unsigned|revoked|expired|draft|withdrawn|superseded|historical|previously|"
                    r"advertised|competitor|peer|proposed|estimate|hypothetical|not (?:yet )?(?:signed|approved|authorized)|"
                    r"next[- ]cycle|no longer|do not use)\b",re.I)
SIGN=re.compile(r"\b(?:signed|authorized|approved|agreed)\b",re.I)
CREDIT=re.compile(r"already reflect[^.!?]{0,64}\b(?:credits?|incentives?)\b|after (?:offer )?credits|net of (?:offer )?credits|after (?:the )?(?:per-order )?incentive",re.I)
ACCOUNT=re.compile(USD+r" (?:per qualifying unit )?for (ad_\w+)\b",re.I)
PLACEMENT=re.compile(r"\bcontribution (?:is |of )?"+USD,re.I)
ARM=re.compile(USD+r" (?:of media )?(?:per|for each) arm\b",re.I)
TOTAL=re.compile(USD+r" (?:total|for both arms)\b",re.I)
FEE=re.compile(r"(?:setup(?: fee)? (?:is |of )?"+USD+r"|(?:one[- ]time )?"+USD+r" (?:one[- ]time )?setup(?: fee)?)",re.I)
DATE=r"(?:\d{4}-\d\d-\d\d|(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}\b(?:, \d{4})?)"


def unique(items,message):
    values=set(items)
    if len(values)>1:
        raise ValueError(message)
    return next(iter(values),None)


def credit(text):
    included=bool(CREDIT.search(text))
    if included and re.search(r"\bbefore (?:the |offer |per-order )*(?:credits?|incentive)",text,re.I):
        raise ValueError("Ambiguous margin")
    return included


def account_clauses(text,cutoff):
    """Tie each amount to its own signed clause, version and credit treatment."""
    versions={}
    lines=re.split(r"(?<=[.!?])\s+|\n+",text)
    for i,line in enumerate(lines):
        if not re.search(r"\bcontribution\b",line,re.I) or not SIGN.search(line) or INACTIVE.search(line):
            continue
        when=unique(re.findall(r"(?:published and )?effective (?:on )?(\d{4}-\d\d-\d\d)",line,re.I),"Ambiguous margin") or ""
        published=unique(re.findall(r"published on (\d{4}-\d\d-\d\d)",line,re.I),"Ambiguous margin") or ""
        if any(d and date.fromisoformat(d)>date.fromisoformat(cutoff) for d in (when,published)):
            continue
        clause=line
        if i+1<len(lines) and re.match(r"(?:These amounts|These contributions|This amount)\b",lines[i+1],re.I):
            clause+=" "+lines[i+1]
        found=list(ACCOUNT.finditer(line))
        if not found:
            if re.search(r"contribution (?:terms |is |of |per qualifying unit )?.{0,30}\$",line,re.I):
                raise ValueError("Ambiguous margin")
            continue
        if len(found)!=line.count("$"):
            raise ValueError("Ambiguous margin")
        if re.search(r"\b(?:spend|spent|budget|cap|costs?|fees?|per (?:arm|click|install|impression|day)|offer price|discount|production|incentive of)\b",line,re.I):
            raise ValueError("Ambiguous margin")
        for m in found:
            if not re.search(r"\bcontribution\b",line[:m.start()],re.I):
                raise ValueError("Ambiguous margin")
            versions.setdefault(m[2],{}).setdefault(when,[]).append((m,credit(clause)))
    for dates in versions.values():
        latest=dates[max(dates)]
        if len(latest)!=1:
            raise ValueError("Ambiguous margin")
        yield latest[0]


def price_candidates(request,data,*,strict=True):
    stamp=request["as_of"]
    flights={(r["scope_id"],r["ad_id"]) for r in rows(data,"delivery_report") if r.get("delivery_date","")<=stamp}
    ads={a for _,a in flights}
    approved=current_limits({"ad_limits":rows(data,"ad_limits")},stamp,set())
    result=[]
    for src,text in ((request["case_id"],request["question"]),(request["campaign_id"],data["brief"])):
        for match,included in account_clauses(text,stamp):
            if strict and match[2] not in ads:
                raise ValueError("Price scope")
            result.append(Price(ad=match[2],contribution=float(match[1]),source_id=src,
                                quote=match[0],includes_credit=included))
    for (scope,ad),row in sorted(approved.items()):
        reason=row["reason"]
        if INACTIVE.search(reason):
            continue
        matches=list(PLACEMENT.finditer(reason))
        if not matches:
            if re.search(r"\bcontribution (?:is |of )?\$",reason,re.I):
                raise ValueError("Ambiguous margin")
            continue
        dates=re.findall(r"(?:published|effective)(?: on)? (\d{4}-\d\d-\d\d)",reason,re.I)
        if any(date.fromisoformat(d)>date.fromisoformat(stamp) for d in dates):
            raise ValueError("Inactive margin terms")
        if (len(matches)!=1 or not SIGN.search(reason) or (scope,ad) not in flights
                or set(re.findall(r"\bad_\w+",reason))-{ad}
                or re.search(r"\b(?:production|customer|sponsor|creative|merchant|advertiser) contribution\b",reason,re.I)
                or re.search(r"per arm|production (?:fee|cost)|per click|per impression|spend cap",matches[0].string[matches[0].end():].split(".")[0],re.I)):
            raise ValueError("Ambiguous margin")
        match=matches[0]
        result.append(Price(ad=ad,scope=scope,contribution=float(match[1]),source_id=row["limit_id"],
                            quote=match[0],includes_credit=credit(reason)))
    for i,x in enumerate(result):
        if any(x.ad==y.ad and (not x.scope or not y.scope or x.scope==y.scope) for y in result[:i]):
            raise ValueError("Conflicting prices")
    return result


def check_prices(request,data,claims):
    available=price_candidates(request,data)
    for value in claims:
        if not any(v.source_id==value.source_id and v.ad==value.ad and
                   (v.scope==value.scope or value.scope is None and v.scope is not None and
                    len({f["scope_id"] for f in data["delivery_report"] if f["ad_id"]==v.ad})==1)
                   and v.quote in value.quote and v.contribution==value.contribution
                   and v.includes_credit==value.includes_credit for v in available):
            raise ValueError("Wrong contribution for ad")
    if len(available)!=len(claims):
        raise ValueError("Missing signed contribution")


def fee(text):
    if re.search(r"\$[\d.]+ (?:production|creative|design|filming|editing) (?:cost|fee)|(?:production|creative) (?:cost|fee) (?:of |is )?\$",text,re.I):
        raise ValueError("Ambiguous test authority")
    values=[Decimal(a or b) for a,b in FEE.findall(text)]
    if len(values)>1 or (values and re.search(r"no setup|setup waived",text,re.I)):
        raise ValueError("Wrong setup")
    if (not values and re.search(r"\bsetup (?:fee|charge|cost)\b",text,re.I)
            and not re.search(r"(?:no|without (?:a )?) setup|setup (?:fee |charge )?(?:waived|free)",text,re.I)):
        raise ValueError("Wrong setup")
    if not values and re.search(r"one[- ]time .{0,12}\$|\$[\d.]+ (?:one[- ]time |setup )?fee|setup (?:fee )?(?:is |of )?\$",text,re.I):
        raise ValueError("Wrong setup")
    return float(values[0]) if values else 0.0


def calendar(text,year):
    if text is None:
        return None
    if text[0].isdigit():
        return date.fromisoformat(text)
    if "," in text:
        return datetime.strptime(text,"%B %d, %Y").date()
    return datetime.strptime(text+f", {year}","%B %d, %Y").date()


def slots(request,data):
    """Resolve media, fee, enrollment and timing separately for each quoted option."""
    q=request["question"]
    year=int(request["as_of"][:4])
    live=current_limits({"ad_limits":rows(data,"ad_limits")},request["as_of"],set())
    sources=[(request["case_id"],q),(request["campaign_id"],data["brief"])]
    sources.extend((r["limit_id"],r["reason"]) for _,r in sorted(live.items()))
    result=[]
    for src,text in sources:
        arms=list(ARM.finditer(text))
        totals=list(TOTAL.finditer(text)) if re.search(r"\b(?:arms?|test slot|slots|experiment)\b",text,re.I) else []
        if re.search(r"\b(?:not a per-arm test|signed indivisible booking|full block price)\b",text,re.I):
            if arms:
                raise ValueError("Ambiguous test authority")
            continue
        if not arms and not totals:
            continue
        if (arms and totals or len(arms)>1 or INACTIVE.search(text) or
                re.search(r"\b(?:spent|historical|observed|reported|paid|production)\b[^.]{0,40}\$[\d.]+ (?:of media )?per arm",text,re.I)):
            raise ValueError("Ambiguous test authority")
        start=calendar(unique(re.findall(r"(?:begins |slot is |start )("+DATE+")",text,re.I),"Unverified test date"),year)
        end=calendar(unique(re.findall(r"(?:by (?:the )?|the )("+DATE+")",q,re.I),"Unverified test date"),year)
        if end is None and re.search(r"by (?:that|the) review",q,re.I):
            end=calendar(unique(re.findall(r"review is on ("+DATE+")",q,re.I),"Unverified test date"),year)
        delay=unique(re.findall(r"allow (one|two|three|\d+) (?:more )?days? after",text,re.I),"Readout delay")
        wait={"one":1,"two":2,"three":3}.get((delay or "").lower(),delay or 0)
        for i,match in enumerate(arms or totals):
            quote=text
            if len(totals)>1:
                quote=next(x for x in re.split(r"(?<=\.)\s+",text) if match[0] in x)
                if sum(match[0] in x for x in re.split(r"(?<=\.)\s+",text))!=1 or len(TOTAL.findall(quote))!=1 or fee(text):
                    raise ValueError("Ambiguous test authority")
            def count(pattern):
                n=unique(re.findall(pattern,quote,re.I),"Ambiguous test authority")
                return int(n) if n else None
            daily=count(r"(\d+) (?:assigned )?per arm (?:per|each) day")
            required=count(r"(\d+) (?:unique eligible|unique people|distinct eligible|assigned users|per arm, can deliver)")
            available=count(r"(\d+) (?:available per arm|approved unique users)")
            if daily==0 or (daily or available is not None) and not required:
                raise ValueError("Ambiguous test authority")
            result.append(Slot(source_id=src,quote=quote,name=f"{src} option {i+1}",
                        per_arm=float(match[1]) if arms else None,total_media=float(match[1]) if totals else None,
                        setup=fee(quote),start=start,result_by=end,required=required or 0,
                        available=available,daily=daily,review_days=int(wait)))
    return result
