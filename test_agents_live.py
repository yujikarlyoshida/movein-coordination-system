"""
The FAQ matcher against the real model: different wordings pick the right FAQ,
and unrelated or missing-package questions pick none. Skipped unless
ANTHROPIC_API_KEY is set and HOUSEWARM_LIVE_EVAL=1 (it costs a few cents and
needs the network). Messages are made up; no resident data.

    HOUSEWARM_LIVE_EVAL=1 ANTHROPIC_API_KEY=... .venv/bin/python -m pytest test_agents_live.py -q
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("MOVEIN_AGENTS_DB", os.path.join(tempfile.mkdtemp(), "agents.sqlite3"))

from agents import db, faq  # noqa: E402

LIVE = bool(os.environ.get("ANTHROPIC_API_KEY")) and os.environ.get("HOUSEWARM_LIVE_EVAL") == "1"

CASES = {
    "Guest parking": ["Is there guest parking at Sample Property?", "where can my visitor leave their car",
                      "My parents are coming Saturday, how do they park?"],
    "Package delivery": ["Are packages being delivered?", "Are they still delivering packages today?",
                         "do you guys get deliveries on weekends"],
    "Wi-Fi (temporary)": ["Is the Wi-Fi down?", "The Wi-Fi has been unreliable for weeks.",
                          "internet keeps cutting out in my apartment"],
    None: ["Can I get a second key fob?", "My Amazon package from Tuesday never showed up, where is it?",
           "What time does the pool open?"],
}


def test_the_model_picks_by_meaning():
    if not LIVE:
        try:
            import pytest
            pytest.skip("set ANTHROPIC_API_KEY and HOUSEWARM_LIVE_EVAL=1 to run against the model")
        except ImportError:
            return
    from agents.selector import ClaudeSelector

    pid = "live-eval"
    db.ensure_property(pid, "Sample Property")
    faq.seed(pid, "Sample Property", "test")
    faqs = faq.list_faqs(pid, enabled_only=True)
    by_title = {f.title: f.id for f in faqs}
    s = ClaudeSelector()
    misses = []
    for title, messages in CASES.items():
        for m in messages:
            d = s.select(m, faqs)
            got = d.faq_id if d.confident else None
            if got != (by_title[title] if title else None):
                misses.append((m, title, got))
    assert not misses, misses
