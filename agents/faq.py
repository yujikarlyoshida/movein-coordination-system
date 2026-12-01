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


def set_enabled(property_id: str, faq_id: int, on: bool, actor: str) -> None:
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


def seed(property_id: str, property_name: str, actor: str = "setup") -> None:
    """Add the starting FAQs to a property that has none."""
    if list_faqs(property_id):
        return
    for f in STARTING:
        save(property_id, actor, title=f["title"], answer=f["answer"].replace("{property}", property_name),
             examples=[e.replace("{property}", property_name) for e in f["examples"]],
             scope_note=f.get("scope_note", ""), flag_follow_up=f.get("flag_follow_up", False))
