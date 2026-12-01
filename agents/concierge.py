"""
Package Concierge: emails a pickup notice to residents with an oversized
package logged in RiseIO over the past 21 days. Started by staff; never
scheduled.

    prepare(actor)              read every Oversized Package entry in the range
                                (all pages), look up each resident, build the
                                preview. A failed read stops here: nothing is
                                sent from a partial list.
    remove / restore            staff take a recipient out, or put them back
    send(run_id, actor)         one message (or batches under the provider's
                                limit): staff member as sender, residents only
                                in Bcc, the property's experience address in Cc
    send again (same run)       only to recipients not already sent

It handles oversized packages only, reads RiseIO only through the read-only
adapters, and never creates or changes a record there. Delivery notes are
never read: the type, date and resident on the record are all it uses.

Names, units and addresses live in memory for the preview only. The database
keeps each resident's RiseIO id, a hash of the address sent to and the outcome.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import db, template
from .adapters import (DeliveryHistory, LookupFailed, MailSender, OutgoingMail, ResidentDirectory,
                       SendFailed)

AGENT = "concierge"
DELIVERY_TYPE = "Oversized Package"
WINDOW_DAYS = 21
MAX_PAGES = 1000


class ConciergeError(RuntimeError):
    """Stopped, with nothing sent. The message says why, for staff."""


@dataclass
class Recipient:
    resident_id: str
    name: str
    unit: str
    email: str
    entry_count: int
    log_dates: list[date]
    last_sent: str = ""                 # when this notice last went to them (an earlier run)
    status: str = "pending"             # pending, removed, sent, failed, no_email, duplicate_address
    reason: str = ""


@dataclass
class Preview:
    run_id: int
    start: date
    end: date
    entries: int
    recipients: list[Recipient] = field(default_factory=list)
    subject: str = ""
    html: str = ""
    problems: list[str] = field(default_factory=list)    # anything here blocks sending
    at_your_service_link: bool = False

    @property
    def sendable(self) -> list[Recipient]:
        return [r for r in self.recipients if r.status in ("pending", "failed")]

    @property
    def unique_recipients(self) -> int:
        return sum(1 for r in self.recipients if r.status not in ("no_email", "duplicate_address"))


def _hash(addr: str) -> str:
    return hashlib.sha256(addr.strip().lower().encode()).hexdigest()


def _tz(property_id: str) -> ZoneInfo | timezone:
    prop = db.get_property(property_id) or {}
    name = (prop.get("time_zone") or "").strip()
    if name:
        return ZoneInfo(name)
    return datetime.now().astimezone().tzinfo or timezone.utc


def date_range(property_id: str, now: datetime) -> tuple[datetime, datetime]:
    """The past 21 days including the day of the run, in the property's time
    zone: from the start of the day 20 days ago to the end of today."""
    tz = _tz(property_id)
    today = now.astimezone(tz).date()
    start = datetime.combine(today - timedelta(days=WINDOW_DAYS - 1), time.min, tz)
    end = datetime.combine(today, time.max, tz)
    return start, end


class Concierge:
    def __init__(self, property_id: str, deliveries: DeliveryHistory, residents: ResidentDirectory,
                 mail: MailSender, staff_email: str, staff_signature: str = "", clock=None):
        self.property_id = property_id
        self.deliveries = deliveries
        self.residents = residents
        self.mail = mail
        self.staff_email = staff_email
        self.staff_signature = staff_signature
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._previews: dict[int, Preview] = {}

    # -- preview ------------------------------------------------------------------

    def _all_entries(self, start: datetime, end: datetime):
        out, page, seen_pages = [], None, set()
        for _ in range(MAX_PAGES):
            result = self.deliveries.list_deliveries(self.property_id, DELIVERY_TYPE, start, end, page)
            out.extend(result.items)
            if not result.next_page:
                return out
            if result.next_page in seen_pages:
                raise LookupFailed("RiseIO returned the same page twice")
            seen_pages.add(result.next_page)
            page = result.next_page
        raise LookupFailed("more pages than expected")

    def prepare(self, actor: str) -> Preview:
        if not db.enabled(self.property_id, AGENT):
            raise ConciergeError("The Package Concierge is switched off.")
        start, end = date_range(self.property_id, self.clock())
        try:
            # Only the type, date and resident on each record are used.
            entries = [d for d in self._all_entries(start, end)
                       if d.type == DELIVERY_TYPE and start <= d.logged_at <= end]
        except LookupFailed as exc:
            db.audit(self.property_id, AGENT, "prepare", actor, "failed", f"delivery list incomplete: {exc}")
            raise ConciergeError(f"Could not get the full list of oversized packages from RiseIO ({exc}). "
                                 "Nothing was sent. Try again.") from exc

        by_resident: dict[str, list] = {}
        for d in entries:
            by_resident.setdefault(d.resident_id, []).append(d)

        tz = _tz(self.property_id)
        recipients: list[Recipient] = []
        try:
            for resident_id, items in by_resident.items():
                r = self.residents.get_resident(self.property_id, resident_id)
                recipients.append(Recipient(
                    resident_id=resident_id, name=r.name, unit=r.unit, email=(r.email or "").strip(),
                    entry_count=len(items),
                    log_dates=sorted({d.logged_at.astimezone(tz).date() for d in items})))
        except LookupFailed as exc:
            db.audit(self.property_id, AGENT, "prepare", actor, "failed", f"resident lookup failed: {exc}")
            raise ConciergeError(f"Could not look up every resident in RiseIO ({exc}). Nothing was sent. "
                                 "Try again.") from exc

        # Once per resident, once per address. No email: listed for staff,
        # never replaced by someone else in the unit.
        seen_addr: set[str] = set()
        for r in sorted(recipients, key=lambda r: (r.unit, r.name)):
            if not r.email:
                r.status, r.reason = "no_email", "no email on file"
            elif r.email.lower() in seen_addr:
                r.status, r.reason = "duplicate_address", "same email address as another recipient"
            else:
                seen_addr.add(r.email.lower())
        recipients.sort(key=lambda r: (r.unit, r.name))

        with db.connect() as c:
            for r in recipients:
                row = c.execute("SELECT MAX(sent_at) AS last FROM concierge_recipient cr JOIN concierge_run run "
                                "ON run.id = cr.run_id WHERE run.property = ? AND cr.resident_id = ? "
                                "AND cr.status = 'sent'", (self.property_id, r.resident_id)).fetchone()
                r.last_sent = (row["last"] or "") if row else ""
            cur = c.execute("INSERT INTO concierge_run (property, started_by, started_at, range_start, range_end, "
                            "entries, status) VALUES (?, ?, ?, ?, ?, ?, 'previewed')",
                            (self.property_id, actor, db.now(), start.date().isoformat(), end.date().isoformat(),
                             len(entries)))
            run_id = cur.lastrowid
            c.executemany("INSERT INTO concierge_recipient (run_id, resident_id, entry_count, status, reason) "
                          "VALUES (?, ?, ?, ?, ?)",
                          [(run_id, r.resident_id, r.entry_count, r.status, r.reason) for r in recipients])

        t = template.load(self.property_id)
        preview = Preview(run_id=run_id, start=start.date(), end=end.date(), entries=len(entries),
                          recipients=recipients, problems=self._blockers(t),
                          at_your_service_link=template.has_at_your_service_link(t))
        if t is not None:
            preview.subject = t.subject
            preview.html = template.render(t, template.signature_html(self.staff_signature),
                                           self.mail.adds_signature())
        self._previews[run_id] = preview
        db.audit(self.property_id, AGENT, "prepare", actor, "ok",
                 f"run {run_id}: {len(entries)} entries, {preview.unique_recipients} recipients, "
                 f"{sum(r.status == 'no_email' for r in recipients)} without email")
        return preview

    def _blockers(self, t) -> list[str]:
        out = list(template.problems(t))
        if not self.staff_email:
            out.append("no sender: add your email address in Settings")
        if not self.mail.adds_signature() and not self.staff_signature.strip():
            out.append("no signature: add yours in Settings")
        prop = db.get_property(self.property_id) or {}
        if not (prop.get("experience_cc") or "").strip():
            out.append("no Cc address for the property: set it on the Packages page")
        return out

    def preview(self, run_id: int) -> Preview | None:
        return self._previews.get(run_id)

    def _set_status(self, run_id: int, resident_id: str, status: str, reason: str = "", email: str = "") -> None:
        with db.connect() as c:
            c.execute("UPDATE concierge_recipient SET status = ?, reason = ?, email_hash = CASE WHEN ? != '' "
                      "THEN ? ELSE email_hash END, sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END "
                      "WHERE run_id = ? AND resident_id = ?",
                      (status, reason, email, _hash(email) if email else "", status, db.now(), run_id, resident_id))

    def remove(self, run_id: int, resident_id: str, actor: str) -> None:
        p = self._previews.get(run_id)
        for r in (p.recipients if p else []):
            if r.resident_id == resident_id and r.status in ("pending", "failed"):
                r.status, r.reason = "removed", "removed by staff"
                self._set_status(run_id, resident_id, "removed", "removed by staff")
                db.audit(self.property_id, AGENT, "remove recipient", actor, "ok", f"run {run_id}")

    def restore(self, run_id: int, resident_id: str, actor: str) -> None:
        p = self._previews.get(run_id)
        for r in (p.recipients if p else []):
            if r.resident_id == resident_id and r.status == "removed":
                r.status, r.reason = "pending", ""
                self._set_status(run_id, resident_id, "pending")
                db.audit(self.property_id, AGENT, "restore recipient", actor, "ok", f"run {run_id}")

    # -- send -----------------------------------------------------------------------

    def send(self, run_id: int, actor: str) -> Preview:
        """Send to everyone still pending (or failed last time) in this run.
        Anyone already sent in this run is never sent again."""
        p = self._previews.get(run_id)
        if p is None:
            raise ConciergeError("That preview is no longer open. Prepare a new one.")
        if not db.enabled(self.property_id, AGENT):
            raise ConciergeError("The Package Concierge is switched off.")
        t = template.load(self.property_id)
        p.problems = self._blockers(t)
        if p.problems:
            db.audit(self.property_id, AGENT, "send", actor, "blocked", "; ".join(p.problems))
            raise ConciergeError("Not sent: " + "; ".join(p.problems) + ".")
        with db.connect() as c:
            stuck = c.execute("SELECT COUNT(*) FROM concierge_recipient WHERE run_id = ? AND status = 'sending'",
                              (run_id,)).fetchone()[0]
        if stuck:
            raise ConciergeError("An earlier send in this run did not finish. Check Sent Items before sending "
                                 "again; nothing was sent now.")
        html = template.render(t, template.signature_html(self.staff_signature), self.mail.adds_signature())
        cc = [(db.get_property(self.property_id) or {}).get("experience_cc", "").strip()]
        room = max(1, self.mail.max_recipients - len(cc))
        todo = p.sendable
        for start in range(0, len(todo), room):
            batch = todo[start:start + room]
            key = f"concierge-{self.property_id}-{run_id}-" + hashlib.sha256(
                ",".join(sorted(r.resident_id for r in batch)).encode()).hexdigest()[:16]
            for r in batch:
                self._set_status(run_id, r.resident_id, "sending")
            msg = OutgoingMail(sender=self.staff_email, subject=t.subject, html=html,
                               bcc=[r.email for r in batch], cc=cc, images=dict(t.images))
            try:
                self.mail.send(msg, key)
            except SendFailed as exc:
                for r in batch:
                    r.status, r.reason = "failed", f"not sent: {exc}"
                    self._set_status(run_id, r.resident_id, "failed", r.reason)
                db.audit(self.property_id, AGENT, "send batch", actor, "failed",
                         f"run {run_id}: {len(batch)} recipient(s): {exc}")
                continue
            for r in batch:
                r.status, r.reason = "sent", ""
                self._set_status(run_id, r.resident_id, "sent", "", r.email)
            db.audit(self.property_id, AGENT, "send batch", actor, "ok", f"run {run_id}: {len(batch)} recipient(s)")
        sent = sum(r.status == "sent" for r in p.recipients)
        failed = sum(r.status == "failed" for r in p.recipients)
        status = "sent" if sent and not failed else "partly sent" if sent else "failed" if failed else "nothing to send"
        with db.connect() as c:
            c.execute("UPDATE concierge_run SET status = ? WHERE id = ?", (status, run_id))
        db.audit(self.property_id, AGENT, "send", actor, status, f"run {run_id}: {sent} sent, {failed} failed")
        return p
