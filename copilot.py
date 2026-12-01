"""
Microsoft Copilot in Outlook, as a last-resort pointer for units the rules
cannot clear.

Used sparingly: only for a unit still open after its thread, the all-folder
search and the other systems were checked; once per lease email (the answer is
kept in memory); at most COPILOT_DAILY_LIMIT questions a day. The question names
the unit only.

Advisory only. An answer can never mark a unit handled, send, skip or fill
anything. It can only (a) name a subject line, which the app then searches for
and reads itself, so the decision rules judge real emails, and (b) turn a unit
from "needs outreach" to "check", the safe direction, so a person looks before a
second welcome, resident or entry is made.

Copilot draws in a frame from another site inside the Outlook tab; the app's
browser reaches it through browser.frame (see browser._frames).
"""

from __future__ import annotations

import re

# Hosts Copilot's frame is served from (checked live; see the probe notes).
HOST_PATTERN = r"copilot|m365\.cloud\.microsoft|substrate|bing\.com"


def frame():
    """Copilot's frame in the Outlook tab, or None if it has not loaded."""
    import browser

    return browser.frame("outlook", HOST_PATTERN)


# What the app asks. The unit only: no names or addresses leave the app.
QUESTION = ("Search all my mail folders for anything after {date} showing that apartment {unit} "
            "was already welcomed or set up: a sent welcome email, or a note that the resident was "
            "added to Xfinity or RiseIO. Answer in exactly this form and nothing else: "
            "HANDLED: yes, no or unsure. SUBJECT: the exact subject line of the one email that shows it, "
            "or none.")

_ANSWER = re.compile(r"HANDLED:\s*(yes|no|unsure)\b", re.I)
_SUBJECT = re.compile(r"SUBJECT:\s*(.+?)\s*$", re.I | re.M)


def parse_answer(text: str) -> tuple[str, str]:
    """('yes'|'no'|'unsure', subject or ''). Anything not in the asked form is 'unsure'."""
    m = _ANSWER.search(text or "")
    verdict = m.group(1).lower() if m else "unsure"
    s = _SUBJECT.search(text or "")
    subject = (s.group(1).strip().strip('"\'') if s else "")
    if subject.lower() in ("none", "n/a", "-", ""):
        subject = ""
    return verdict, subject[:200]


# -- how often -----------------------------------------------------------------

DAILY_LIMIT = 10
# What was asked: lease email id -> verdict, and today's count. Ids and verdicts
# only (an id names an email, not a person). MOVEIN_COPILOT_PATH for tests.
import json  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

STATE_PATH = Path(os.environ.get("MOVEIN_COPILOT_PATH") or
                  Path.home() / "Library" / "Application Support" / "MoveInTriage" / "copilot.json")


def _load() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(STATE_PATH, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def asked(trigger_id: str) -> str | None:
    """The verdict Copilot gave for this lease email, if it was asked."""
    return (_load().get("asked") or {}).get(trigger_id)


def may_ask() -> bool:
    data = _load()
    return data.get("day") != time.strftime("%Y-%m-%d") or int(data.get("count", 0)) < DAILY_LIMIT


def note_asked(trigger_id: str, verdict: str) -> None:
    data = _load()
    today = time.strftime("%Y-%m-%d")
    if data.get("day") != today:
        data["day"], data["count"] = today, 0
    data["count"] = int(data.get("count", 0)) + 1
    asked_ = data.get("asked") or {}
    asked_[trigger_id] = verdict
    # Keep the newest 200; older leases are long settled.
    data["asked"] = dict(list(asked_.items())[-200:])
    _save(data)


# -- driving the pane ----------------------------------------------------------

class Unavailable(Exception):
    """Copilot could not be asked or did not answer; nothing is concluded."""


# In Outlook itself: the "Chat with Copilot" button (id copilot-dab-main-button,
# mapped live) opens the pane; the pane is a frame from another site.
OPEN_JS = """(() => {
  const b = document.getElementById('copilot-dab-main-button')
    || [...document.querySelectorAll('button')].find(e => /^(chat with )?copilot( chat)?$/i.test((e.getAttribute('aria-label') || '').trim()));
  if (b) b.click();
  return JSON.stringify({ clicked: !!b });
})()"""

# Inside the frame. Kept in its own file and read on every use: the pane is
# Microsoft's and changes, and the script can be corrected without a restart.
FRAME_SCRIPT = Path(__file__).resolve().parent / "copilot_frame.js"


def _frame_js(action: str, data: dict | None = None) -> str:
    body = FRAME_SCRIPT.read_text(encoding="utf-8")
    return f"(() => {{ const ACTION = {json.dumps(action)}; const D = {json.dumps(data or {})};\n{body}\n}})()"


def ask(webview, unit: str, since: str, wait: float = 90.0, show=None, restore=None) -> tuple[str, str]:
    """
    Ask about one unit; ('yes'|'no'|'unsure', subject). From a worker thread.
    Raises Unavailable when the pane will not open, take the question or answer.

    The pane only works while the Outlook tab is on screen. show() puts it
    there without taking the keyboard and returns a token (None: not now, you
    are using the browser); restore(token) puts things back afterwards.
    """
    import outlook_web

    token = show() if show else None
    if show and token is None:
        raise Unavailable("you are using the browser; asked on a later check")
    try:
        return _ask(webview, unit, since, wait)
    finally:
        if restore:
            restore(token)


def _ask(webview, unit: str, since: str, wait: float) -> tuple[str, str]:
    import outlook_web

    def in_frame(action, data=None):
        f = frame()
        if f is None:
            raise Unavailable("the Copilot pane is not open")
        out = outlook_web.run_js(webview, _frame_js(action, data), frame=f)
        return out if isinstance(out, dict) else {}

    end = time.monotonic() + 10
    while frame() is not None and not in_frame("state").get("visible") and time.monotonic() < end:
        outlook_web.pause(0.5)
    if frame() is None or not in_frame("state").get("ready"):
        outlook_web.run_js(webview, OPEN_JS)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            outlook_web.pause(1.0)
            try:
                if in_frame("state").get("ready"):
                    break
            except (Unavailable, RuntimeError, TimeoutError):
                continue
        else:
            raise Unavailable("the Copilot pane did not open")
    # A new chat for each question: nothing carried over, fewest tokens.
    if in_frame("state").get("answers", 0):
        in_frame("new")
        outlook_web.pause(2.0)
    q = QUESTION.format(unit=unit.lstrip("0") or unit, date=since or "the lease email")
    if not in_frame("type", {"q": q}).get("typed"):
        raise Unavailable("Copilot's message box would not take the question")
    end = time.monotonic() + 10
    while not in_frame("typed", {"q": q}).get("typed"):
        if time.monotonic() > end:
            raise Unavailable("Copilot's message box did not show the question exactly")
        outlook_web.pause(0.5)
    before = in_frame("state").get("answers", 0)
    if not in_frame("state").get("visible"):
        raise Unavailable("the Copilot pane is not on screen")
    if not in_frame("send").get("sent"):
        raise Unavailable("Copilot's Send button was not found (exactly one, by name)")
    end, last = time.monotonic() + wait, None
    while time.monotonic() < end:
        outlook_web.pause(3.0)
        s = in_frame("state")
        if s.get("answers", 0) > before and not s.get("busy"):
            text = in_frame("answer").get("text", "")
            if text and text == last:
                return parse_answer(text)
            last = text
    raise Unavailable("Copilot did not answer in time")
