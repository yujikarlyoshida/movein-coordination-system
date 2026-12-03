"""
FAQs: stored in the agents database, one row each, added and edited from the
FAQs page. A new FAQ needs no code change.

Resident-facing text (answers, the holding reply) is checked on save: no
emojis, no em dashes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import db

_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")


def text_problems(text: str) -> list[str]:
    """Rules for resident-facing text written in Housewarm."""
    out = []
    if not text.strip():
        out.append("it is empty")
    if "—" in text:
        out.append("it has an em dash")
    if _EMOJI.search(text):
        out.append("it has an emoji or symbol")
    return out


@dataclass
class Faq:
    id: int
    title: str
    answer: str
    examples: list[str]
    scope_note: str = ""            # what it does not cover, for the matcher
    flag_follow_up: bool = False    # the resident's next message goes to staff
    enabled: bool = True
    updated_at: str = ""
    updated_by: str = ""


def _row(r) -> Faq:
    return Faq(id=r["id"], title=r["title"], answer=r["answer"],
               examples=[x for x in r["examples"].split("\n") if x.strip()], scope_note=r["scope_note"],
               flag_follow_up=bool(r["flag_follow_up"]), enabled=bool(r["enabled"]),
               updated_at=r["updated_at"], updated_by=r["updated_by"])


def list_faqs(property_id: str, enabled_only: bool = False) -> list[Faq]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM faq WHERE property = ?" + (" AND enabled = 1" if enabled_only else "")
                         + " ORDER BY id", (property_id,)).fetchall()
    return [_row(r) for r in rows]


def get(property_id: str, faq_id: int) -> Faq | None:
    with db.connect() as c:
        r = c.execute("SELECT * FROM faq WHERE property = ? AND id = ?", (property_id, faq_id)).fetchone()
    return _row(r) if r else None


def save(property_id: str, actor: str, *, title: str, answer: str, examples: list[str], scope_note: str = "",
         flag_follow_up: bool = False, faq_id: int | None = None) -> int:
    """Add (faq_id None) or edit an FAQ. Raises ValueError with the problem."""
    title, answer = title.strip(), answer.strip()
    if not title:
        raise ValueError("the FAQ needs a title")
    bad = text_problems(answer)
    if bad:
        raise ValueError("the answer cannot be sent to residents: " + ", ".join(bad))
    examples_text = "\n".join(e.strip() for e in examples if e.strip())
    with db.connect() as c:
        if faq_id is None:
            cur = c.execute("INSERT INTO faq (property, title, answer, examples, scope_note, flag_follow_up, enabled, "
                            "created_at, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                            (property_id, title, answer, examples_text, scope_note.strip(), int(flag_follow_up),
                             db.now(), db.now(), actor))
            faq_id = cur.lastrowid
            action = "FAQ added"
        else:
            n = c.execute("UPDATE faq SET title = ?, answer = ?, examples = ?, scope_note = ?, flag_follow_up = ?, "
                          "updated_at = ?, updated_by = ? WHERE property = ? AND id = ?",
                          (title, answer, examples_text, scope_note.strip(), int(flag_follow_up), db.now(), actor,
                           property_id, faq_id)).rowcount
            if not n:
                raise ValueError("no such FAQ")
            action = "FAQ edited"
    db.audit(property_id, "faq", action, actor, "ok", f"FAQ {faq_id}")
    return faq_id


# A draft's answer starts with this. A draft is never sent: it is added switched
# off and cannot be switched on until staff replace the answer with their own.
DRAFT_MARK = "[Draft"


def is_draft(answer: str) -> bool:
    return answer.lstrip().startswith(DRAFT_MARK)


def set_enabled(property_id: str, faq_id: int, on: bool, actor: str) -> None:
    """Raises ValueError when switching on a draft whose answer is not written yet."""
    if on:
        f = get(property_id, faq_id)
        if f and is_draft(f.answer):
            raise ValueError(f"\"{f.title}\" is a draft: write the approved answer and save it before enabling it")
    with db.connect() as c:
        c.execute("UPDATE faq SET enabled = ?, updated_at = ?, updated_by = ? WHERE property = ? AND id = ?",
                  (int(on), db.now(), actor, property_id, faq_id))
    db.audit(property_id, "faq", "FAQ enabled" if on else "FAQ disabled", actor, "ok", f"FAQ {faq_id}")


def holding_reply(property_id: str) -> str:
    return (db.get_property(property_id) or {}).get("holding_reply") or db.HOLDING_REPLY


def set_holding_reply(property_id: str, text: str, actor: str) -> None:
    bad = text_problems(text)
    if bad:
        raise ValueError("the holding reply cannot be sent to residents: " + ", ".join(bad))
    db.update_property(property_id, holding_reply=text.strip())
    db.audit(property_id, "faq", "holding reply edited", actor, "ok")


# The FAQs to start with, as approved. Added once, when a property has none.
STARTING = [
    dict(title="Guest parking",
         examples=["Is there guest parking at {property}?", "Where can my guest park?",
                   "My friend is visiting, can they park in the garage?"],
         answer=("Yes! Guest parking is available through the Parkade app. As a resident, you'll book the spot for "
                 "your guest.\n\n"
                 "1. Download the Parkade app and create your account.\n"
                 "2. When setting up, enter the property code {property}.\n"
                 "3. Reserve and pay for a parking spot. When asked who's parking, choose \"Someone Else\" and send "
                 "your guest the link. Send it to only one person.\n"
                 "4. Have your guest open the link, set up the app, add their vehicle, and accept the reservation.\n"
                 "5. During the reservation, your guest can tap \"Open Gate\" in the app to open the garage. The app "
                 "works as their garage remote.\n\n"
                 "Visitors cannot book on their own.")),
    dict(title="Package delivery",
         examples=["Are packages being delivered?", "Are they still delivering packages today?",
                   "Do packages come on weekends?"],
         scope_note=("General delivery questions only. A question about a specific package that is missing, late, "
                     "damaged or not yet received is NOT covered."),
         answer=("Yes, packages are delivered daily. Please note that Amazon, UPS, and USPS deliveries that arrive "
                 "after 5:30 PM will be processed the following day.")),
    dict(title="Wi-Fi (temporary)",
         examples=["Is the Wi-Fi down?", "The Wi-Fi has been unreliable for weeks.", "My internet keeps dropping."],
         flag_follow_up=True,
         answer=("We're sorry for the frustration. We're aware of the ongoing Wi-Fi issues and have escalated them to "
                 "Xfinity. We don't have a confirmed fix date yet, but we'll share updates as we get them.\n\n"
                 "Please try these steps:\n"
                 "1. Forget the Wi-Fi network, then reconnect.\n"
                 "2. Restart your device.\n"
                 "3. If that doesn't help, reset your network settings. This may erase saved Wi-Fi networks and "
                 "passwords.\n\n"
                 "If you're still having issues, we can open a support ticket with Xfinity for you. Please send us "
                 "your unit number, whether all your devices are affected or only some, and about when the issue "
                 "happens. Thank you for your patience.")),
]


def _draft(what: str) -> str:
    return (f"{DRAFT_MARK}, never sent to residents. Replace this with the approved answer, then Save and Enable. "
            f"Cover: {what}.]")


# Move-in and delivery questions that fill the inbox. Added switched off, with
# what each answer should cover: the property's own rules go in, word for word,
# once staff have written and approved them.
DRAFTS = [
    dict(title="Elevator reservations for moves",
         examples=["How do I reserve the elevator for my move?", "Do I need to book the freight elevator?",
                   "Can I move in on a Sunday?"],
         scope_note=("How to reserve. Changing or cancelling a booking already made, or a booking confirmation, is "
                     "NOT covered."),
         answer=_draft("how to reserve, how far ahead, the days and hours moves are allowed, how long a slot is, "
                       "any fee or deposit, and padding or protection rules")),
    dict(title="Moving company requirements",
         examples=["What does my moving company need?", "Do movers need a certificate of insurance?",
                   "Where do I send the COI?"],
         scope_note=("What movers need. Whether a specific certificate was approved is NOT covered."),
         answer=_draft("that movers need a COI, the exact certificate holder and additional insured wording, the "
                       "minimum coverage, workers compensation, where to send it and how far ahead")),
    dict(title="Moving trucks and the loading dock",
         examples=["Where can the moving truck park?", "How big a truck fits in the loading dock?",
                   "Is there a loading zone?"],
         answer=_draft("where trucks load, the height or length limit, how long a truck may stay, and street "
                       "loading if the dock is not usable")),
    dict(title="Furniture and mattress deliveries",
         examples=["I have a couch being delivered, what do I do?", "Can my mattress be delivered to the building?",
                   "Do furniture deliveries need the elevator?"],
         answer=_draft("whether large deliveries need an elevator booking, the delivery hours, that someone must be "
                       "home to receive them, and taking away old furniture or mattresses")),
    dict(title="Package holding policy",
         examples=["How long do you hold packages?", "Where do I pick up my packages?",
                   "Can you hold my packages while I'm traveling?"],
         scope_note=("General policy only. A question about a specific package that is missing, late, damaged or "
                     "not yet received is NOT covered."),
         answer=_draft("where packages are picked up, the pickup hours, how long they are held, oversized packages, "
                       "and perishables")),
    dict(title="Mail and packages after moving out",
         examples=["What happens to my packages after I move out?", "How do I forward my mail?",
                   "I moved out but a package still went to my old apartment."],
         scope_note=("General policy only. Tracking down a specific package is NOT covered."),
         answer=_draft("filing a USPS change of address, updating addresses with retailers, how long packages are "
                       "held for former residents, and how to ask for one to be forwarded")),
    dict(title="Parking waitlist",
         examples=["Is there resident parking?", "How do I get on the parking waitlist?",
                   "Where am I on the parking waitlist?"],
         scope_note=("How the waitlist works and the options meanwhile. A resident's own place on the list is NOT "
                     "covered."),
         flag_follow_up=True,
         answer=_draft("how to join the waitlist, the monthly price, roughly how long the wait is, and the options "
                       "meanwhile such as guest parking or nearby garages")),
]


def add_drafts(property_id: str, property_name: str, actor: str = "setup") -> int:
    """Add each draft FAQ whose title the property does not have yet, switched
    off. Returns how many were added."""
    have = {f.title.strip().lower() for f in list_faqs(property_id)}
    added = 0
    for f in DRAFTS:
        if f["title"].lower() in have:
            continue
        fid = save(property_id, actor, title=f["title"], answer=f["answer"],
                   examples=[e.replace("{property}", property_name) for e in f["examples"]],
                   scope_note=f.get("scope_note", ""), flag_follow_up=f.get("flag_follow_up", False))
        with db.connect() as c:
            c.execute("UPDATE faq SET enabled = 0 WHERE property = ? AND id = ?", (property_id, fid))
        added += 1
    return added


def seed(property_id: str, property_name: str, actor: str = "setup") -> None:
    """Add the starting FAQs to a property that has none, and any draft FAQs it
    does not have yet."""
    if not list_faqs(property_id):
        _seed_starting(property_id, property_name, actor)
    add_drafts(property_id, property_name, actor)


def _seed_starting(property_id: str, property_name: str, actor: str) -> None:
    for f in STARTING:
        save(property_id, actor, title=f["title"], answer=f["answer"].replace("{property}", property_name),
             examples=[e.replace("{property}", property_name) for e in f["examples"]],
             scope_note=f.get("scope_note", ""), flag_follow_up=f.get("flag_follow_up", False))
