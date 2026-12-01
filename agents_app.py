"""
The Agents mode inside the menu bar app: builds the agent services for this
property, handles the mode's buttons and writes its pages (agents/ui.py) into
the board's window.

Adapters: until RiseIO and Outlook offer official, authorized APIs, the app
runs the agents on the mocks (fake residents; nothing is emailed or posted).
HOUSEWARM_AGENTS_ADAPTERS=mock is the only choice today; anything else stops
with a message rather than reaching a real system some other way.
"""

from __future__ import annotations

import json
import os
import re
import threading
import traceback
from datetime import datetime, timezone

from PyObjCTools import AppHelper

import window as native_window


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or "property"


class Services:
    """The agents for one property, with the adapters behind them."""

    def __init__(self):
        import settings
        from agents import concierge, db, faq
        from agents.mocks import FakeChat, FakeMail, FakeRiseIO, demo_data

        import staging

        data = settings.load()
        raw = data["property"]["name"] or "Property"
        # The property itself, without a "Welcome Home" of its own: residents
        # are told its name (the Parkade property code, for one).
        self.property_name = staging.property_for_subject(raw)
        self.property_id = _slug(self.property_name)
        if _slug(raw) != self.property_id and db.rename_property(_slug(raw), self.property_id, self.property_name):
            fix_property_name(self.property_id, raw, self.property_name)
        self.staff_name = data["you"]["name"]
        self.staff_email = data["you"]["email"]
        kind = os.environ.get("HOUSEWARM_AGENTS_ADAPTERS", "mock")
        if kind != "mock":
            raise RuntimeError(f"no {kind!r} adapters exist yet: RiseIO and Outlook need official APIs first")
        self.mock = True
        db.ensure_property(self.property_id, self.property_name)
        faq.seed(self.property_id, self.property_name, self.actor)
        deliveries, residents = demo_data(datetime.now(timezone.utc))
        rise = FakeRiseIO(deliveries, residents, page_size=3)
        self.mail = FakeMail()
        self.chat = FakeChat()
        self.concierge = concierge.Concierge(self.property_id, rise, rise, self.mail, self.staff_email,
                                             self.signature())

    @property
    def actor(self) -> str:
        return self.staff_email or self.staff_name or "staff"

    def signature(self) -> str:
        import settings
        from agents import db

        saved = db.staff_signature(self.staff_email) if self.staff_email else None
        if saved is not None:
            return saved
        team = settings.load()["property"]["signature"]
        return "\n".join(x for x in (self.staff_name, team) if x)


def fix_property_name(property_id: str, wrong: str, right: str) -> None:
    """Starting FAQs filled in with the wrong name: put the right one in."""
    from agents import db

    with db.connect() as c:
        for row in c.execute("SELECT id, answer, examples FROM faq WHERE property = ?", (property_id,)).fetchall():
            if wrong in row["answer"] or wrong in row["examples"]:
                c.execute("UPDATE faq SET answer = ?, examples = ? WHERE id = ?",
                          (row["answer"].replace(wrong, right), row["examples"].replace(wrong, right), row["id"]))
    db.audit(property_id, "faq", "property name corrected in FAQs", "setup", "ok")


def services(delegate) -> Services:
    if delegate._agent_services is None:
        delegate._agent_services = Services()
    return delegate._agent_services


# -- pages -------------------------------------------------------------------------

def write(delegate) -> None:
    from agents import chatbot, db, faq, template, ui

    st = delegate._agents
    s = services(delegate)
    pid = s.property_id
    t = template.load(pid)
    preview = s.concierge.preview(st.get("run_id")) if st.get("run_id") else None
    ctx = {
        "notice": st.get("notice", ""), "problems": st.get("problems", []), "mock": s.mock,
        "logo": delegate._has_logo(), "property": db.get_property(pid) or {},
        "staff_email": s.staff_email, "signature": s.signature(),
        "concierge_on": db.enabled(pid, "concierge"), "faq_on": db.enabled(pid, "faq"),
        "template": t, "template_problems": template.problems(t),
        "at_your_service": template.has_at_your_service_link(t),
        "preview": preview, "images": dict(t.images) if t else {},
        "sent_view": bool(preview and any(r.status in ("sent", "failed") for r in preview.recipients)),
        "faqs": faq.list_faqs(pid), "holding": faq.holding_reply(pid), "faq_preview": st.get("faq_preview"),
        "chat_connected": False, "chats": chatbot.chats_for_staff(pid), "log": db.audit_log(pid),
    }
    page = ui.render(st.get("page", "packages"), ctx)
    with delegate._board_lock:
        fd = os.open(delegate.board_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(page)
        os.chmod(delegate.board_path, 0o600)
    native_window.refresh_if_open(delegate.board_path)
    fill(delegate)


def fill(delegate) -> None:
    """Resident details for the open preview, from memory into the page."""
    from agents import ui

    st = delegate._agents
    if not st or st.get("page") != "packages" or not st.get("run_id"):
        return
    preview = services(delegate).concierge.preview(st["run_id"])
    if preview is not None:
        editable = not any(r.status == "sent" for r in preview.recipients)
        native_window.run_board_js(f"window.__agentFill && window.__agentFill({ui.fill_payload(preview, editable)})")


def _redraw(delegate, **changes) -> None:
    if delegate._agents is None:
        return
    delegate._agents.update(changes)
    write(delegate)


def _in_background(delegate, work, done_page=None) -> None:
    """Run work() off the main thread (it may wait on RiseIO or Outlook), then redraw."""
    def run():
        try:
            changes = work() or {}
        except Exception as exc:  # noqa: BLE001 -- shown to staff, never hidden
            traceback.print_exc()
            changes = {"notice": "", "problems": [str(exc)]}
        AppHelper.callAfter(_redraw, delegate, **changes)
    threading.Thread(target=run, daemon=True).start()


# -- buttons -----------------------------------------------------------------------

def on_action(delegate, action: str, value: str) -> None:
    """Main thread, from the page."""
    from agents import chatbot, concierge, db, faq, template

    if action == "agents_open":
        delegate._agents = {"page": value if value in ("packages", "faqs", "chats", "log") else "packages"}
        try:
            write(delegate)
        except Exception as exc:  # noqa: BLE001
            delegate._agents = None
            native_window._trace(action, f"FAILED: {exc}")
            raise
        return
    if delegate._agents is None:
        return
    if action == "agents_close":
        delegate._agents = None
        delegate._write_board(*delegate._board_args)
        native_window.refresh_if_open(delegate.board_path)
        return
    if action == "agent_ready":
        fill(delegate)
        return

    s = services(delegate)
    pid = s.property_id
    clear = {"notice": "", "problems": []}

    if action == "agents_page":
        _redraw(delegate, page=value, **clear)
    elif action == "agent_switch":
        agent, _, state = value.partition(":")
        if agent in db.AGENTS:
            db.set_enabled(pid, agent, state == "on", s.actor)
        _redraw(delegate, **clear)
    elif action == "agent_property_save":
        form = json.loads(value or "{}")
        problems = []
        tz = (form.get("time_zone") or "").strip()
        if tz:
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(tz)
            except Exception:  # noqa: BLE001
                problems.append(f"{tz!r} is not a time zone name (for example America/Los_Angeles)")
        cc = (form.get("experience_cc") or "").strip()
        if cc and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", cc):
            problems.append("the Cc address does not look like an email address")
        if not problems:
            db.update_property(pid, time_zone=tz, experience_cc=cc)
            if s.staff_email:
                db.set_staff_signature(s.staff_email, s.staff_name, (form.get("signature") or "").strip())
                s.concierge.staff_signature = s.signature()
            db.audit(pid, "concierge", "settings saved", s.actor, "ok")
        _redraw(delegate, notice="" if problems else "Saved.", problems=problems)
    elif action == "agent_template_import":
        import menubar

        path = menubar._open_panel(("eml",))
        if not path:
            return
        try:
            with open(path, "rb") as fh:
                t = template.import_eml(pid, fh.read(), s.actor)
            bad = template.problems(t)
            _redraw(delegate, notice="Template imported." if not bad else "", problems=bad)
        except (OSError, ValueError) as exc:
            db.audit(pid, "concierge", "template import", s.actor, "failed", str(exc))
            _redraw(delegate, notice="", problems=[f"Not imported: {exc}"])
    elif action == "concierge_prepare":
        def work():
            p = s.concierge.prepare(s.actor)
            return {"run_id": p.run_id, "notice": "Preview ready. Nothing has been sent.", "problems": []}
        _in_background(delegate, work)
    elif action in ("concierge_remove", "concierge_restore"):
        run, _, resident = value.partition(":")
        if run.isdigit():
            (s.concierge.remove if action == "concierge_remove" else s.concierge.restore)(int(run), resident, s.actor)
        fill(delegate)
    elif action == "concierge_send":
        if not value.isdigit():
            return

        def work():
            p = s.concierge.send(int(value), s.actor)
            sent = sum(r.status == "sent" for r in p.recipients)
            failed = sum(r.status == "failed" for r in p.recipients)
            note = (f"Sent to {sent} recipient(s)." + (f" {failed} failed; Send to the rest tries only those." if failed else "")
                    + (" (Practice: recorded, not emailed.)" if s.mock else ""))
            return {"notice": note, "problems": []}
        _in_background(delegate, work)
    elif action == "faq_save":
        form = json.loads(value or "{}")
        try:
            faq.save(pid, s.actor, title=form.get("title", ""), answer=form.get("answer", ""),
                     examples=(form.get("examples") or "").splitlines(), scope_note=form.get("scope_note", ""),
                     flag_follow_up=bool(form.get("flag_follow_up")),
                     faq_id=int(form["id"]) if str(form.get("id", "")).isdigit() else None)
            _redraw(delegate, notice="Saved.", problems=[])
        except ValueError as exc:
            _redraw(delegate, notice="", problems=[str(exc)])
    elif action == "faq_toggle":
        fid, _, state = value.partition(":")
        if fid.isdigit():
            faq.set_enabled(pid, int(fid), state == "on", s.actor)
        _redraw(delegate, **clear)
    elif action == "faq_holding_save":
        try:
            faq.set_holding_reply(pid, json.loads(value or "{}").get("text", ""), s.actor)
            _redraw(delegate, notice="Saved.", problems=[])
        except ValueError as exc:
            _redraw(delegate, notice="", problems=[str(exc)])
    elif action == "faq_preview":
        text = (json.loads(value or "{}").get("text") or "").strip()[:1500]
        if not text:
            return

        def work():
            return {"faq_preview": preview_reply(pid, text), "notice": "", "problems": []}
        _in_background(delegate, work)
    elif action == "chat_close":
        chatbot.close_chat(pid, value, s.actor)
        _redraw(delegate, **clear)


def preview_reply(property_id: str, text: str) -> dict:
    """What the bot would send for a typed message. Posts nothing."""
    from agents import faq
    from agents.selector import ClaudeSelector, SelectorError, looks_urgent

    holding = faq.holding_reply(property_id)
    if looks_urgent(text):
        return {"what": "Flagged as urgent and staff alerted; the holding reply goes out.", "reply": holding}
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return {"what": "Matching needs ANTHROPIC_API_KEY in the app's environment. Without it, every message would "
                        "get the holding reply and go to staff.", "reply": holding}
    faqs = faq.list_faqs(property_id, enabled_only=True)
    try:
        d = ClaudeSelector().select(text, faqs)
    except SelectorError as exc:
        return {"what": f"No match ({exc}): holding reply, flagged for staff.", "reply": holding}
    chosen = next((f for f in faqs if f.id == d.faq_id), None)
    if d.safety_risk:
        return {"what": "Flagged as urgent and staff alerted; the holding reply goes out.", "reply": holding}
    if chosen is None or not d.confident:
        return {"what": "No FAQ fits: holding reply, flagged for staff.", "reply": holding}
    if not d.whole_message:
        return {"what": f"Matches {chosen.title}, plus something else: this answer, then the holding reply, flagged.",
                "reply": chosen.answer + "\n\n" + holding}
    return {"what": f"Matches {chosen.title}: this answer, word for word.", "reply": chosen.answer}
