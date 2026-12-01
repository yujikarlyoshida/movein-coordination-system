"""
FAQ Chatbot: answers a resident's chat message with an approved FAQ answer, or
sends the holding reply and flags the chat for staff.

It runs only when a new chat message arrives, from the chat source's event
(handle_event). Nothing here polls or runs on a timer. RiseIO has no message
event or webhook this project can use yet, so nothing calls handle_event in the
app today; see adapters.py and the README for what connecting it needs.

Per message, in order:
  - an event already handled is ignored (one reply per message, however often
    the event is delivered); one whose reply failed is tried again, sending only
    what did not go out
  - staff messages hand the chat to staff: the bot stays quiet there until
    staff close it or turn the bot back on; bot messages are ignored
  - the bot switched off: nothing is sent
  - a possible emergency: flagged urgent, staff alerted at once, holding reply
  - a reply to an FAQ that asks for details (Wi-Fi): flagged for staff, holding
  - otherwise the selector picks an FAQ by meaning; the approved text goes out
    word for word. Uncertain, unmatched, or an FAQ asked again: holding reply
    and a flag. An FAQ plus another question: the answer, the holding reply and
    a flag.
  - the holding reply is not repeated while the chat already waits for staff
"""

from __future__ import annotations

from . import db, faq
from .adapters import ChatChannel, ChatMessage, SendFailed
from .selector import Selector, SelectorError, looks_urgent

AGENT = "faq"


def _chat(c, property_id: str, chat_id: str) -> dict:
    row = c.execute("SELECT * FROM chat WHERE property = ? AND chat_id = ?", (property_id, chat_id)).fetchone()
    if row is None:
        c.execute("INSERT INTO chat (property, chat_id, mode, updated_at) VALUES (?, ?, 'bot', ?)",
                  (property_id, chat_id, db.now()))
        row = c.execute("SELECT * FROM chat WHERE property = ? AND chat_id = ?", (property_id, chat_id)).fetchone()
    return dict(row)


def _update_chat(property_id: str, chat_id: str, **fields) -> None:
    with db.connect() as c:
        _chat(c, property_id, chat_id)
        sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
        c.execute(f"UPDATE chat SET {sets} WHERE property = ? AND chat_id = ?",
                  (*fields.values(), db.now(), property_id, chat_id))


def get_chat(property_id: str, chat_id: str) -> dict:
    with db.connect() as c:
        return _chat(c, property_id, chat_id)


def chats_for_staff(property_id: str) -> list[dict]:
    with db.connect() as c:
        rows = c.execute("SELECT * FROM chat WHERE property = ? AND mode != 'bot' ORDER BY urgent DESC, updated_at DESC",
                         (property_id,)).fetchall()
    return [dict(r) for r in rows]


def close_chat(property_id: str, chat_id: str, actor: str) -> None:
    """Staff are done: the bot may answer this chat again."""
    _update_chat(property_id, chat_id, mode="bot", urgent=0, flag_reason="", follow_up_faq=None, last_faq=None)
    db.audit(property_id, AGENT, "chat closed by staff", actor, "ok", f"chat {chat_id}")


class Chatbot:
    def __init__(self, property_id: str, chat: ChatChannel, selector: Selector, alert=None):
        self.property_id = property_id
        self.chat = chat
        self.selector = selector
        self.alert = alert or (lambda chat_id, reason: None)     # immediate staff alert (urgent)

    # -- sending, once ------------------------------------------------------------------

    def _reply(self, event: ChatMessage, kind: str, text: str, faq_id: int | None = None) -> bool:
        """Post one reply for this event, at most once. True when it is out."""
        key = f"{self.property_id}:{event.event_id}:{kind}"
        with db.connect() as c:
            row = c.execute("SELECT status FROM chat_reply WHERE idem_key = ?", (key,)).fetchone()
            if row and row["status"] == "sent":
                return True
            if row is None:
                c.execute("INSERT INTO chat_reply (idem_key, property, event_id, chat_id, kind, faq_id, status, "
                          "created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                          (key, self.property_id, event.event_id, event.chat_id, kind, faq_id, db.now()))
        try:
            self.chat.send_reply(self.property_id, event.chat_id, text, key)
        except SendFailed as exc:
            with db.connect() as c:
                c.execute("UPDATE chat_reply SET status = 'failed', attempts = attempts + 1, error = ? "
                          "WHERE idem_key = ?", (str(exc)[:200], key))
            return False
        with db.connect() as c:
            c.execute("UPDATE chat_reply SET status = 'sent', attempts = attempts + 1, error = '', sent_at = ? "
                      "WHERE idem_key = ?", (db.now(), key))
        return True

    def _flag(self, event: ChatMessage, reason: str, urgent: bool = False) -> None:
        try:
            self.chat.flag_for_staff(self.property_id, event.chat_id, reason, urgent)
        finally:
            fields = {"flag_reason": reason}
            if urgent:
                fields["urgent"] = 1
            _update_chat(self.property_id, event.chat_id, **fields)
            if urgent:
                self.alert(event.chat_id, reason)

    def _hold(self, event: ChatMessage, chat: dict, reason: str, urgent: bool = False) -> bool:
        """The holding reply (unless the chat already waits for staff) and a flag."""
        ok = True
        if chat["mode"] != "waiting":
            ok = self._reply(event, "holding", faq.holding_reply(self.property_id))
        self._flag(event, reason, urgent)
        _update_chat(self.property_id, event.chat_id, mode="waiting", follow_up_faq=None)
        return ok

    # -- one incoming message -------------------------------------------------------------

    def handle_event(self, event: ChatMessage) -> str:
        """Handle one incoming chat event. Returns the outcome, also audited."""
        with db.connect() as c:
            seen = c.execute("SELECT outcome FROM chat_event WHERE property = ? AND event_id = ?",
                             (self.property_id, event.event_id)).fetchone()
            if seen is None:
                c.execute("INSERT INTO chat_event (property, event_id, chat_id, received_at) VALUES (?, ?, ?, ?)",
                          (self.property_id, event.event_id, event.chat_id, db.now()))
        if seen is not None and seen["outcome"] != "failed":
            db.audit(self.property_id, AGENT, "duplicate event ignored", "bot", "ok", f"chat {event.chat_id}")
            return "duplicate"
        outcome = self._decide(event, retry=seen is not None)
        with db.connect() as c:
            c.execute("UPDATE chat_event SET outcome = ? WHERE property = ? AND event_id = ?",
                      (outcome, self.property_id, event.event_id))
        db.audit(self.property_id, AGENT, "message handled", "bot", outcome, f"chat {event.chat_id}")
        return outcome

    def _decide(self, event: ChatMessage, retry: bool) -> str:
        if event.author == "bot":
            return "ignored: bot message"
        if event.author == "staff":
            _update_chat(self.property_id, event.chat_id, mode="staff", follow_up_faq=None)
            return "staff took over"
        if not db.enabled(self.property_id, AGENT):
            return "bot off: nothing sent"
        chat = get_chat(self.property_id, event.chat_id)
        if chat["mode"] == "staff":
            return "quiet: staff have this chat"

        if retry:
            # Only what did not go out the first time.
            with db.connect() as c:
                rows = c.execute("SELECT kind, faq_id FROM chat_reply WHERE property = ? AND event_id = ? "
                                 "AND status != 'sent'", (self.property_id, event.event_id)).fetchall()
            ok = True
            for r in rows:
                if r["kind"] == "holding":
                    ok = self._reply(event, "holding", faq.holding_reply(self.property_id)) and ok
                else:
                    f = faq.get(self.property_id, r["faq_id"])
                    ok = bool(f) and self._reply(event, r["kind"], f.answer, f.id) and ok
            return "retried" if ok else "failed"

        text = event.text or ""
        if looks_urgent(text):
            return "urgent: flagged" if self._hold(event, chat, "possible emergency or safety risk", urgent=True) \
                else "failed"
        if chat.get("follow_up_faq"):
            f = faq.get(self.property_id, chat["follow_up_faq"])
            reason = f"reply to the {f.title} answer: staff to follow up" if f else "follow-up for staff"
            return "follow-up: flagged" if self._hold(event, chat, reason) else "failed"

        faqs = faq.list_faqs(self.property_id, enabled_only=True)
        try:
            d = self.selector.select(text, faqs)
        except SelectorError as exc:
            return "no match: flagged" if self._hold(event, chat, f"could not be matched ({exc})") else "failed"
        if d.safety_risk:
            return "urgent: flagged" if self._hold(event, chat, "possible emergency or safety risk", urgent=True) \
                else "failed"
        chosen = next((f for f in faqs if f.id == d.faq_id), None)
        if chosen is None or not d.confident:
            return "no match: flagged" if self._hold(event, chat, "not covered by an FAQ") else "failed"
        if chat.get("last_faq") == chosen.id:
            return "asked again: flagged" if self._hold(event, chat, f"asked about {chosen.title} again") else "failed"

        ok = self._reply(event, f"faq{chosen.id}", chosen.answer, chosen.id)
        _update_chat(self.property_id, event.chat_id, last_faq=chosen.id,
                     follow_up_faq=chosen.id if chosen.flag_follow_up else None)
        if not d.whole_message:
            ok = self._hold(event, get_chat(self.property_id, event.chat_id),
                            f"answered {chosen.title}; the rest of the message needs staff") and ok
            return f"answered FAQ {chosen.id} and flagged" if ok else "failed"
        return f"answered FAQ {chosen.id}" if ok else "failed"
