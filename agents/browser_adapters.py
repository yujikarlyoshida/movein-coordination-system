"""
The agents on the app's own browser: RiseIO and Outlook through the same
signed-in tabs the move-in onboarding uses (browser.py). Nothing here holds a
password or a token; the pages are driven as staff would drive them.

Mapped read-only on the live pages (structure only, 2026-12-01):

  RiseIO Deliveries   /app/delivery?status=all&page=N&sort=created&desc=created,
                      50 per page, newest first. Each row's own record
                      (AngularJS scope "delivery"): type ("Oversized Package",
                      "Box", ...), deliveryTimestamp (epoch ms), residentId,
                      residentName, residenceNumber. Paging: tableParams page,
                      count and total.
  RiseIO resident     /app/resident/<id> (via $state.href('app.resident-profile')):
                      scope "user" with firstName, lastName, email,
                      emailIsBlacklisted.
  RiseIO chats        /app/messages: scope "conversations", each with id,
                      status, lastMessage {id, content, senderId, teamOnly,
                      createdTimestamp} and participants {userId, isTeamMember}.
                      The list updates itself as messages arrive (RiseIO pushes
                      them). Reply: textarea bound to conversationNewMessage
                      (teamOnly false is "Message to Resident"), sent with Enter.
  Outlook compose     New mail; To, Cc and (after the Bcc button) Bcc fields;
                      Subject; Message body; Send. Your signature is added by
                      Outlook itself to a new message.

Read-only where the agent must be: the Package Concierge's RiseIO adapter only
navigates and reads. The chat adapter posts replies only (no internal notes, no
closing chats). Every page script runs in the page as data in, JSON out; text
from RiseIO is never run or followed.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from .adapters import Delivery, DeliveryPage, LookupFailed, OutgoingMail, Resident, SendFailed

_ANGULAR_IDLE = ("(() => { try { return angular.element(document.body).injector().get('$http')"
                 ".pendingRequests.length === 0; } catch (e) { return false; } })()")


def _guided(views: dict):
    """A Guided engine over the given tabs, for its page helpers."""
    import guided

    hooks = guided.Hooks(views=views, show_tab=lambda s: None, progress=lambda *a: None,
                         skipped=lambda: False, user_done=lambda: False)
    return guided.Guided(hooks)


class RiseIOBrowser:
    """Delivery history and resident lookup, read-only, in the RiseIO tab."""

    _GO_PAGE = ("const want = '/app/delivery?status=all&page=' + D.page + '&sort=created&desc=created';"
                "if (location.pathname + location.search !== want) location.assign(location.origin + want);")
    _READ_PAGE = r"""
      if (/\/(page\/)?login/.test(location.pathname)) return JSON.stringify({ ok: false, detail: 'RiseIO is signed out: sign in from the RiseIO tab, then try again' });
      const rows = [...document.querySelectorAll('tr[data-ng-repeat="delivery in $data"], tr[ng-repeat="delivery in $data"]')];
      const here = new URLSearchParams(location.search).get('page') === String(D.page) && location.pathname === '/app/delivery';
      let tp = null; if (rows[0]) { let s = angular.element(rows[0]).scope(); while (s && !s.tableParams) s = s.$parent; tp = s && s.tableParams; }
      const idle = """ + _ANGULAR_IDLE + r""";
      const empty = G.all('td,div,p').some(e => G.shown(e) && !e.children.length && /no (deliveries|results|records)/i.test(e.textContent || ''));
      if (!here || !idle || (!tp && !empty)) return JSON.stringify({ ok: true, ready: false });
      if (tp && tp.page() !== D.page) return JSON.stringify({ ok: true, ready: false });
      const items = rows.map(r => angular.element(r).scope().delivery).filter(Boolean).map(d => ({
        id: String(d.id), type: String(d.type || ''), ts: Number(d.deliveryTimestamp) || 0,
        residentId: String(d.residentId || ''), unit: String(d.residenceNumber || '') }));
      return JSON.stringify({ ok: true, ready: true, items, total: tp ? Number(tp.total()) : 0, count: tp ? tp.count() : 50 });"""
    _GO_RESIDENT = ("const st = angular.element(document.body).injector().get('$state');"
                    "const href = st.href('app.resident-profile', { id: D.id });"
                    "if (!href) throw new Error('RiseIO has no resident page');"
                    "if (location.pathname !== href) location.assign(href);")
    _READ_RESIDENT = r"""
      if (/\/(page\/)?login/.test(location.pathname)) return JSON.stringify({ ok: false, detail: 'RiseIO is signed out: sign in from the RiseIO tab, then try again' });
      const idle = """ + _ANGULAR_IDLE + r""";
      let user = null;
      document.querySelectorAll('[ui-view]').forEach(e => { const s = angular.element(e).scope(); if (s && s.user && String(s.user.id) === D.id) user = s.user; });
      if (!idle || !user) return JSON.stringify({ ok: true, ready: false });
      return JSON.stringify({ ok: true, ready: true, name: [user.firstName, user.lastName].filter(Boolean).join(' '),
        email: user.emailIsBlacklisted ? '' : String(user.email || ''), blocked: !!user.emailIsBlacklisted });"""

    def __init__(self, view, wait: float = 30.0):
        self.g = _guided({"riseio": view})
        self.g.wait = wait
        self.wait = wait
        self._units: dict[str, str] = {}

    def _settled(self, read: str, data: dict) -> dict:
        import outlook_web

        end, prev = time.monotonic() + self.wait, None
        while time.monotonic() < end:
            r = self.g._js("riseio", read, data)
            if not r.get("ok"):
                raise LookupFailed(r.get("detail", "RiseIO did not answer"))
            if r.get("ready"):
                if prev is not None and prev == r:
                    return r
                prev = r
            else:
                prev = None
            outlook_web.pause(0.8)
        raise LookupFailed("RiseIO did not finish loading the page")

    def list_deliveries(self, property_id, delivery_type, start, end, page=None) -> DeliveryPage:
        n = int(page or 1)
        try:
            self.g._do("riseio", self._GO_PAGE, {"page": n})
        except RuntimeError as exc:
            raise LookupFailed(str(exc)) from exc
        r = self._settled(self._READ_PAGE, {"page": n})
        items = []
        oldest = None
        for x in r["items"]:
            when = datetime.fromtimestamp(x["ts"] / 1000, tz=timezone.utc) if x["ts"] else None
            if when is None:
                raise LookupFailed("a delivery had no date")
            oldest = when if oldest is None or when < oldest else oldest
            self._units[x["residentId"]] = x["unit"]
            if start <= when <= end:
                items.append(Delivery(x["id"], x["type"], when, x["residentId"]))
        last_page = max(1, -(-int(r.get("total") or 0) // int(r.get("count") or 50)))
        # Newest first. Read on until one whole page is older than the range
        # (that page is read too, in case registration order and delivery
        # time differ a little).
        whole_page_older = oldest is not None and oldest < start and not items
        more = n < last_page and not whole_page_older
        return DeliveryPage(items=items, next_page=str(n + 1) if more else None)

    def get_resident(self, property_id, resident_id) -> Resident:
        try:
            self.g._do("riseio", self._GO_RESIDENT, {"id": resident_id})
        except RuntimeError as exc:
            raise LookupFailed(str(exc)) from exc
        r = self._settled(self._READ_RESIDENT, {"id": resident_id})
        return Resident(resident_id, r["name"], self._units.get(resident_id, ""), r["email"])


class OutlookWebMail:
    """One message in the Outlook tab, sent with the onboarding's checks: every
    field read back, one Send button found by name, pressed once, and Outlook's
    own confirmation (the message closes)."""

    max_recipients = 500

    _BCC_SHOWN = "G.all('[contenteditable=\"true\"][aria-label=\"Bcc\"]').some(G.shown)"
    _SHOW_BCC = ("const b = G.all('button,[role=button]').filter(G.shown)"
                 ".find(e => ((e.getAttribute('aria-label') || G.text(e)) || '').trim() === 'Bcc');"
                 "if (!b) throw new Error('could not find the Bcc button'); b.click();")
    _CHECK = r"""
      const body = G.all('[contenteditable="true"][aria-label="Message body"]').find(G.shown);
      const subj = G.all('input').find(i => G.shown(i) && i.getAttribute('aria-label') === 'Subject');
      const html = body ? body.innerHTML : '';
      return JSON.stringify({ ok: true, subjectOk: !!subj && subj.value === D.subject,
        bodyOk: D.marks.every(m => html.includes(m)) });"""

    def __init__(self, view, confirm_timeout: float = 45.0):
        self.view = view
        self.g = _guided({"outlook": view})
        self.confirm_timeout = confirm_timeout
        self._sent_keys: set[str] = set()

    def adds_signature(self) -> bool:
        # A new message in Outlook gets the sender's own signature.
        return True

    def send(self, message: OutgoingMail, idempotency_key: str) -> str:
        import re

        import outlook_web

        if idempotency_key in self._sent_keys:
            return idempotency_key
        g = self.g
        if g._yes("outlook", g._OW_IN_PROGRESS):
            raise SendFailed("a message is already open in Outlook; send or discard it first")
        g._do("outlook", "const b = G.all('button,[role=button]').find(e => G.shown(e) && "
                         "/^new( (mail|email|message))?$/i.test((e.getAttribute('aria-label') || G.text(e)).trim()));"
                         "if (!b) throw new Error('could not find New mail'); b.click();")
        g._until("outlook", g._OW_BODY, "the new message to open", timeout=30)
        g._do("outlook", self._SHOW_BCC)
        g._until("outlook", self._BCC_SHOWN, "the Bcc field", timeout=10)
        cc_ok = g._recipients("Cc", message.cc) if message.cc else True
        bcc_ok = g._recipients("Bcc", message.bcc)
        html = message.html
        g._do("outlook", g._OW_FILL, {"subject": message.subject, "html": html})
        outlook_web.pause(0.5)
        # Marks the body must contain: the template's visible sentences.
        text = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(style|head)[^>]*>.*?</\1>", " ", html))
        marks = [m.strip() for m in re.split(r"\s{2,}", text) if len(m.strip()) > 30][:3]
        check = g._js("outlook", self._CHECK, {"subject": message.subject, "marks": marks})
        to = g._js("outlook", g._OW_RECIPIENTS, {"label": "To"})
        problems = [w for ok, w in ((cc_ok, "the Cc"), (bcc_ok, "a Bcc recipient"), (check.get("subjectOk"), "the subject"),
                                    (check.get("bodyOk"), "the body"), (to.get("count", 0) == 0, "an empty To"))
                    if not ok]
        if problems:
            raise SendFailed("not sent: " + ", ".join(problems) + " did not read back exactly; the message is "
                             "still open in Outlook")
        before = g._js("outlook", g._OW_ALERTS).get("texts", [])
        got = g._js("outlook", g._OW_PRESS_SEND)
        if not got.get("pressed"):
            raise SendFailed(f"not sent: {got.get('n', 0)} Send buttons were showing, not one")
        self._sent_keys.add(idempotency_key)
        end, heard = time.monotonic() + self.confirm_timeout, ""
        while time.monotonic() < end:
            if not g._yes("outlook", g._OW_BODY):
                return idempotency_key
            said = g._js("outlook", g._OW_SAID, {"before": before}).get("text")
            if said and said == heard:
                raise SendFailed(f"Outlook did not send it: \"{said[:160]}\"")
            heard = said or ""
            outlook_web.pause(0.5)
        raise SendFailed("Outlook did not confirm the send; Send was pressed once. Check Sent Items before trying again")


# The template, captured from a message in Outlook: the body as it shows, with
# every image read into the copy (data URLs), so nothing depends on that window.
CAPTURE_BODY = r"""
  const body = [...document.querySelectorAll('[contenteditable="true"][aria-label="Message body"]')]
    .find(e => e.offsetWidth || e.offsetHeight);
  if (!body) return JSON.stringify({ ok: false, detail: 'no new message is open in Outlook' });
  const subj = [...document.querySelectorAll('input')].find(i => (i.offsetWidth || i.offsetHeight) && i.getAttribute('aria-label') === 'Subject');
  const copy = body.cloneNode(true);
  copy.querySelectorAll('[id="Signature"],[id="x_Signature"],[id^="Signature"]').forEach(e => e.remove());
  let missing = 0;
  for (const img of copy.querySelectorAll('img')) {
    const src = img.getAttribute('src') || '';
    if (src.startsWith('data:')) continue;
    try {
      const blob = await (await fetch(src, { credentials: 'include' })).blob();
      img.setAttribute('src', await new Promise(r => { const f = new FileReader(); f.onload = () => r(f.result); f.readAsDataURL(blob); }));
    } catch (e) { missing++; }
  }
  return JSON.stringify({ ok: true, subject: subj ? subj.value : '', html: copy.innerHTML, images: copy.querySelectorAll('img').length, missing });
"""


def capture_template(view) -> dict:
    """The message open in the Outlook tab: subject, body HTML with images
    inlined, image count, and how many images could not be read."""
    import outlook_web

    return outlook_web.run_async_js(view, CAPTURE_BODY, timeout=60) or {}


class RiseIOChat:
    """Resident chat in the hidden RiseIO Chats page (browser.chat_view).

    watch() attaches a listener to the page's own conversation list: RiseIO
    pushes each new message into it, and the listener reports it to the app
    once (hwChat), with only what the bot needs. Nothing runs on a timer.
    Replies go in as "Message to Resident"; flags for staff as an Internal
    Note, which residents never see."""

    _SCOPE = r"""
      let S = null; document.querySelectorAll('[ui-view]').forEach(e => { const x = angular.element(e).scope(); if (x && Array.isArray(x.conversations)) S = x; });"""
    WATCH = _SCOPE + r"""
      if (!S) return JSON.stringify({ ok: true, watching: false });
      if (window.__hwChatWatch) return JSON.stringify({ ok: true, watching: true });
      const seen = {};
      (S.conversations || []).forEach(c => { if (c.lastMessage) seen[c.id] = c.lastMessage.id; });
      window.__hwChatWatch = S.$watch(() => (S.conversations || []).map(c => c.id + ':' + (c.lastMessage ? c.lastMessage.id : '')).join('|'), () => {
        (S.conversations || []).forEach(c => {
          const m = c.lastMessage;
          if (!m || seen[c.id] === m.id) return;
          seen[c.id] = m.id;
          const who = (c.participants || []).find(p => p.userId === m.senderId);
          window.webkit.messageHandlers.hwChat.postMessage({ conversationId: String(c.id), messageId: String(m.id),
            content: String(m.content || ''), teamOnly: !!m.teamOnly, senderIsTeam: who ? !!who.isTeamMember : false });
        });
      });
      return JSON.stringify({ ok: true, watching: true });"""
    _OPEN = _SCOPE + r"""
      if (!S) throw new Error('the Chats page is not ready');
      const row = [...document.querySelectorAll('[data-ng-click="openConversation(conversation.id)"],[ng-click="openConversation(conversation.id)"]')]
        .find(e => { const x = angular.element(e).scope(); return x && x.conversation && String(x.conversation.id) === D.id; });
      if (!row) throw new Error('that chat is not in the open list');
      row.click();"""
    _BOX = r"""G.all('textarea').find(e => G.shown(e) && /conversationNewMessage/.test(e.getAttribute('ng-model') || e.getAttribute('data-ng-model') || ''))"""
    _READY = "(b => !!b && angular.element(b).scope().conversationNewMessage && String(angular.element(b).scope().conversationNewMessage.conversationId) === D.id)(" + _BOX + ")"
    _FILL = r"""
      const box = """ + _BOX + r""";
      if (!box) throw new Error('no message box');
      const s = angular.element(box).scope();
      s.$apply(() => { s.conversationNewMessage.teamOnly = !!D.note; });
      G.type(box, D.text);
      const m = s.conversationNewMessage;
      if (m.content !== D.text || !!m.teamOnly !== !!D.note || String(m.conversationId) !== D.id)
        throw new Error('the message box did not take the reply exactly');"""
    _SEND = r"""
      const box = """ + _BOX + r""";
      const s = angular.element(box).scope(); let x = s; while (x && !x.displayedMessages) x = x.$parent;
      const before = x ? x.displayedMessages.length : 0;
      box.focus();
      box.dispatchEvent(new KeyboardEvent('keypress', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }));
      return JSON.stringify({ ok: true, before });"""
    _SENT = r"""(() => { const box = """ + _BOX + r"""; if (!box) return false; let x = angular.element(box).scope();
      while (x && !x.displayedMessages) x = x.$parent; if (!x) return false;
      return x.displayedMessages.some(m => m.content === D.text && !!m.teamOnly === !!D.note && m.createdTimestamp >= D.since); })()"""

    def __init__(self, view, wait: float = 20.0):
        self.view = view
        self.g = _guided({"riseio_chat": view})
        self.g.wait = wait

    def watch(self) -> bool:
        """Attach the listener (again, after the page reloads). True when attached."""
        try:
            return bool(self.g._js("riseio_chat", self.WATCH).get("watching"))
        except Exception:  # noqa: BLE001 -- not loaded or signed out: not attached
            return False

    def _post(self, chat_id: str, text: str, note: bool) -> None:
        since = int(time.time() * 1000) - 5000
        try:
            self.g._do("riseio_chat", self._OPEN, {"id": chat_id})
            self.g._until("riseio_chat", self._READY, "the chat to open", data={"id": chat_id})
            self.g._do("riseio_chat", self._FILL, {"id": chat_id, "text": text, "note": note})
            self.g._js("riseio_chat", self._SEND)
            self.g._until("riseio_chat", self._SENT, "RiseIO to show the reply", timeout=20,
                          data={"text": text, "note": note, "since": since})
        except (RuntimeError, TimeoutError) as exc:
            raise SendFailed(str(exc)) from exc

    def send_reply(self, property_id, chat_id, text, idempotency_key) -> None:
        self._post(chat_id, text, note=False)

    def flag_for_staff(self, property_id, chat_id, reason, urgent) -> None:
        self._post(chat_id, ("URGENT. " if urgent else "") + f"Housewarm: needs staff ({reason}).", note=True)
