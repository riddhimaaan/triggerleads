"""One lead = one trigger seen at one company or channel, with proof and a date."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Lead:
    recipe: str                 # recipe key, e.g. 'content/stopped-posting'
    trigger_id: str             # e.g. 'VE-2'
    entity: str                 # stable id for de-duplication: 'yt:UC..', 'domain:acme.com', 'company:acme'
    name: str                   # channel or company name
    summary: str                # one plain line: what happened
    proof_url: str              # where the user can see it for themselves
    when: str | None            # ISO date the trigger happened (or was first seen)
    website: str | None = None  # only if named by the trigger source or found on the channel/company's own page
    website_source: str | None = None   # where the website came from
    facts: dict = field(default_factory=dict)   # numbers for the 'why now' line
    needs_judge: bool = False   # Claude must review it before it goes in the sheet
    judge_note: str | None = None
    unproven: str | None = None  # what the finder could not prove (the lead is dropped), e.g. 'owner not proven'
    new: bool = True            # False if an earlier run already found this trigger for this entity
    # filled by check / score / enrich
    n: int = 0                  # row number in the run
    status: str = "new"         # ready | to_judge | seen | dropped
    status_reason: str | None = None
    score: int = 0
    heat: str | None = None     # Hot | Warm | Cold
    why_now: str | None = None
    reach: dict = field(default_factory=dict)   # how_to_reach, label, options, person, email...

    def to_dict(self) -> dict:
        return asdict(self)
