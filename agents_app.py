"""
The Agents mode inside the menu bar app: builds the agent services for this
property, handles the mode's buttons and writes its pages (agents/ui.py) into
the board's window.

Adapters: the agents use the same access as the move-in onboarding, the app's
own browser and your sign-ins (agents/browser_adapters.py): RiseIO for
deliveries, residents and chat, Outlook for the notice. Demo and practice mode
(and HOUSEWARM_AGENTS_ADAPTERS=mock) run them on fake data instead.

The browser is shared: a concierge run takes it the way a guided run does (the
mail reader keeps its hands off meanwhile) and waits for a running one. Chat
replies run in the hidden Chats page, one message at a time.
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

    def __init__(self, demo: bool = False):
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
        self.mock = demo or os.environ.get("HOUSEWARM_AGENTS_ADAPTERS", "browser") == "mock"
        db.ensure_property(self.property_id, self.property_name)
        faq.seed(self.property_id, self.property_name, self.actor)
        if self.mock:
            deliveries, residents = demo_data(datetime.now(timezone.utc))
            rise = FakeRiseIO(deliveries, residents, page_size=3)
            self.mail = FakeMail()
            self.chat = FakeChat()
        else:
            import browser
            from agents.browser_adapters import OutlookWebMail, RiseIOBrowser, RiseIOChat

            rise = RiseIOBrowser(browser.view("riseio"))
            self.mail = OutlookWebMail(browser.view("outlook"))
            self.chat = RiseIOChat(browser.chat_view(on_chat_message))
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


_delegate = None


def services(delegate) -> Services:
    global _delegate
    _delegate = delegate
    if delegate._agent_services is None:
        delegate._agent_services = Services(demo=bool(getattr(delegate, "demo", False)))
        attach_chat(delegate)
    return delegate._agent_services


# -- the FAQ Chatbot on RiseIO chat ----------------------------------------------------

_chat_lock = threading.Lock()


def attach_chat(delegate) -> None:
    """Attach the listener in the hidden Chats page (again, if the page
    reloaded). Only when the bot is on and RiseIO is the real one."""
    from agents import db

    s = delegate._agent_services
    if s is None or s.mock or not db.enabled(s.property_id, "faq"):
        return

    def run():
        import outlook_web

        for _ in range(30):            # the page loading after a start: a few tries, then give up
            if s.chat.watch():
                native_window._trace("faq bot", "listening to RiseIO chat")
                return
            outlook_web.pause(2.0)
        native_window._trace("faq bot", "could not attach to RiseIO chat (signed out, or the page did not load)")
    threading.Thread(target=run, daemon=True).start()


def _author(s, event: dict) -> str:
    """resident, staff or bot. The bot posts from your account, so a team
    message that is exactly an approved answer or the holding reply is its own;
    internal notes (the bot's flags, or staff notes) are not replies."""
    from agents import faq

    if event.get("teamOnly"):
        return "bot"
    if not event.get("senderIsTeam"):
        return "resident"
    said = " ".join((event.get("content") or "").split())
    own = {" ".join(f.answer.split()) for f in faq.list_faqs(s.property_id)} | {" ".join(faq.holding_reply(s.property_id).split())}
    return "bot" if said in own else "staff"


def on_chat_message(event: dict) -> None:
    """Main thread, from the Chats page: one new message. Handled on a worker,
    one at a time (replies drive that page)."""
    delegate = _delegate
    if delegate is None or delegate._agent_services is None:
        return
    s = delegate._agent_services

    def run():
        from agents import chatbot
        from agents.adapters import ChatMessage
        from agents.selector import ClaudeSelector

        with _chat_lock:
            try:
                msg = ChatMessage(event_id=event.get("messageId", ""), chat_id=event.get("conversationId", ""),
                                  author=_author(s, event), text=event.get("content", ""))
                if not msg.event_id or not msg.chat_id:
                    return
                bot = chatbot.Chatbot(s.property_id, s.chat, ClaudeSelector(), alert=lambda chat_id, reason:
                                      _urgent(chat_id, reason))
                outcome = bot.handle_event(msg)
                native_window._trace("faq bot", f"chat message: {outcome}")
            except Exception as exc:  # noqa: BLE001 -- one message never stops the listener
                traceback.print_exc()
                native_window._trace("faq bot", f"FAILED: {type(exc).__name__}")
    threading.Thread(target=run, daemon=True).start()


def _urgent(chat_id: str, reason: str) -> None:
    import menubar

    menubar.notify("Housewarm", "Urgent resident chat", f"A chat may be an emergency ({reason}). Open RiseIO Chats now.")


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
        "chat_connected": not s.mock, "chats": chatbot.chats_for_staff(pid), "log": db.audit_log(pid),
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
        if agent == "faq" and state == "on" and not s.mock and not os.environ.get("ANTHROPIC_API_KEY"):
            _redraw(delegate, notice="", problems=["The FAQ Chatbot needs ANTHROPIC_API_KEY in the app's environment "
                                                   "to match messages; without it every message would get the holding "
                                                   "reply. It stays off."])
            return
        if agent in db.AGENTS:
            db.set_enabled(pid, agent, state == "on", s.actor)
        if agent == "faq" and state == "on":
            attach_chat(delegate)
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
            with _browser_taken(delegate, s):
                p = s.concierge.prepare(s.actor)
            return {"run_id": p.run_id, "notice": "Preview ready. Nothing has been sent.", "problems": []}
        _in_background(delegate, work)
    elif action == "agent_template_capture":
        def work():
            if s.mock:
                return {"notice": "", "problems": ["Practice mode: capture from Outlook works only on the live app."]}
            import browser
            from agents.browser_adapters import capture_template

            with _browser_taken(delegate, s):
                got = capture_template(browser.view("outlook"))
            if not got.get("ok"):
                return {"notice": "", "problems": [got.get("detail") or "nothing to capture"]}
            if got.get("missing"):
                return {"notice": "", "problems": [f"{got['missing']} image(s) could not be read from the message; "
                                                   "nothing was saved. Try again once the message has fully loaded."]}
            t = template.Template(subject=(got.get("subject") or "").strip(), html=got.get("html") or "")
            template.save(pid, t, s.actor)
            bad = template.problems(t)
            return {"notice": "" if bad else "Template captured. You can discard that message in Outlook now.",
                    "problems": bad}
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
            with _browser_taken(delegate, s):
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
            try:
                faq.set_enabled(pid, int(fid), state == "on", s.actor)
            except ValueError as exc:
                _redraw(delegate, notice="", problems=[str(exc)])
                return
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


class _browser_taken:
    """The app's browser for a concierge step, as a guided run takes it: the
    mail reader keeps its hands off; refused while a guided run is going."""

    def __init__(self, delegate, s):
        self.delegate, self.mock = delegate, s.mock

    def __enter__(self):
        if self.mock:
            return self
        if self.delegate._running:
            raise RuntimeError("A move-in run is using the browser. Try again when it finishes.")
        self.delegate._running = True
        return self

    def __exit__(self, *exc):
        if not self.mock:
            self.delegate._running = False
        return False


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
