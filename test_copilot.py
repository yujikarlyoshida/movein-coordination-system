"""Copilot as a pointer: the answer form, how often it is asked, and that a
hint can only ever turn "Needs outreach" into "Check"."""

from __future__ import annotations

import os
import tempfile

os.environ["MOVEIN_COPILOT_PATH"] = os.path.join(tempfile.mkdtemp(), "copilot.json")

import copilot  # noqa: E402
import rules  # noqa: E402
from models import Result, Verdict  # noqa: E402


def test_the_answer_is_read_only_in_the_asked_form():
    assert copilot.parse_answer("HANDLED: yes\nSUBJECT: Welcome Home #0611") == ("yes", "Welcome Home #0611")
    assert copilot.parse_answer("HANDLED: No. SUBJECT: none") == ("no", "")
    # Chatty or off-form answers conclude nothing.
    assert copilot.parse_answer("It looks like this unit was probably handled.") == ("unsure", "")
    assert copilot.parse_answer("") == ("unsure", "")


def test_the_question_names_the_unit_and_nothing_else():
    q = copilot.QUESTION.format(unit="0611", date="November 28, 2026")
    assert "0611" in q and "@" not in q


def test_each_lease_email_is_asked_once_and_the_day_has_a_limit():
    assert copilot.asked("A") is None and copilot.may_ask()
    copilot.note_asked("A", "yes")
    assert copilot.asked("A") == "yes"
    for i in range(copilot.DAILY_LIMIT - 1):
        copilot.note_asked(f"B{i}", "no")
    assert not copilot.may_ask()
    assert oct(os.stat(copilot.STATE_PATH).st_mode & 0o777) == "0o600"


def test_a_hint_turns_needs_outreach_into_check_and_never_into_handled():
    rs = [Result("0611", Verdict.NEEDS_OUTREACH, trigger_id="A"),
          Result("0612", Verdict.NEEDS_OUTREACH, trigger_id="B"),
          Result("0504", Verdict.HANDLED, trigger_id="C"),
          Result("0722", Verdict.UNCLEAR, trigger_id="D")]
    out = {r.unit: r for r in rules.with_copilot_hints(rs, {"A", "C", "D"})}
    assert out["0611"].verdict is Verdict.UNCLEAR and "Copilot" in out["0611"].problems[-1]
    assert out["0612"].verdict is Verdict.NEEDS_OUTREACH
    assert out["0504"].verdict is Verdict.HANDLED and not out["0504"].problems
    assert out["0722"].verdict is Verdict.UNCLEAR and not out["0722"].problems


def _rec(subject, received):
    return {"id": subject + received, "conv_id": "c", "subject": subject, "body": "b", "sender": "t@x.invalid",
            "sender_name": "Team", "received": received}


def test_an_email_copilot_names_from_before_the_lease_disproves_its_yes():
    # Found live: asked about 0611 (lease 2026-11-25), Copilot said handled and
    # named "Welcome Home #0611", which was sent to the previous resident in 2025.
    import mailsource
    import menubar

    raw = [{"id": "1", "convId": "c", "subject": "The Property | Welcome Home #0611", "body": "Hello",
            "sender": "t@x.invalid", "senderName": "Team", "received": "2025-12-05T15:00:00Z"}]
    saved = mailsource.owa_messages
    mailsource.owa_messages = lambda records, days=None: [_rec(r["subject"], r["received"]) for r in records]
    try:
        assert menubar.rules_cited_only_before(raw, "The Property | Welcome Home #0611.", "2026-11-25T17:00:00Z")
        newer = [dict(raw[0], received="2026-11-26T09:00:00Z")]
        assert not menubar.rules_cited_only_before(newer, "The Property | Welcome Home #0611", "2026-11-25T17:00:00Z")
        # Not found at all: cannot be checked, so it is not disproved.
        assert not menubar.rules_cited_only_before([], "The Property | Welcome Home #0611", "2026-11-25T17:00:00Z")
    finally:
        mailsource.owa_messages = saved
