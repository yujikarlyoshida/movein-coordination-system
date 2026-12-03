"""
The Agents mode: its own pages in the app's window, in the board's design.

    packages   Package Concierge: switch, Cc and time zone, the template, the
               preview, Send, and who was and was not included
    faqs       FAQ Chatbot: switch, the holding reply, FAQs to add, edit,
               disable and preview
    chats      chats waiting for staff, and closing them
    log        the audit log

The pages are written to the board file without resident data. Names, units
and addresses for a concierge preview reach the page from memory after it
loads (window.__agentFill), the way the confirm sheet gets a resident's
details, so they never land on disk.
"""

from __future__ import annotations

import base64
import html as html_mod
import json
import re

import board
import hero
import welcome

from .faq import is_draft as _is_draft

PAGES = ("packages", "faqs", "chats", "log")
TITLES = {"packages": "Packages", "faqs": "FAQs", "chats": "Chats", "log": "Log"}


def _esc(s) -> str:
    return html_mod.escape(str(s or ""), quote=True)


def _cap(s) -> str:
    s = str(s or "")
    return s[:1].upper() + s[1:]


def _btn(label, action, value="", kind="dark", form="", busy="", disabled=False):
    attrs = f' data-action="{action}"'
    if value != "":
        attrs += f' data-value="{_esc(value)}"'
    if form:
        attrs += f' data-form="{form}"'
    if busy:
        attrs += f' data-busy="{_esc(busy)}"'
    if disabled:
        attrs += " disabled"
    return f'<button class="btn {kind}"{attrs}>{_esc(label)}</button>'


CSS = """
.ag { max-width: 920px; margin: 0 auto; padding-top: 8px }
.ag h1 { font-size: 46px; margin: 40px 0 8px }
.ag .lede { color: var(--ink-2); margin: 0 0 28px; max-width: 640px }
.ag .panel { margin: 0 0 18px; padding: 22px 24px }
.ag .panel h2 { font-size: 19px; margin: 0 0 6px }
.ag .panel p.help { color: var(--ink-2); font-size: 14px; margin: 0 0 14px }
.ag .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap }
.ag .state { font-size: 13px; padding: 4px 12px; border-radius: 999px; background: var(--fill) }
.ag .state.on { background: var(--soft); color: #67e8f9 }
.ag .facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 6px 0 14px }
.ag .facts div { background: var(--fill); border-radius: 14px; padding: 12px 14px }
.ag .facts b { display: block; font-size: 24px }
.ag .facts span { font-size: 12.5px; color: var(--ink-2) }
.ag table.list { width: 100%; border-collapse: collapse; font-size: 14px }
.ag table.list th { text-align: left; font-weight: 500; color: var(--ink-2); padding: 8px 10px; border-bottom: 1px solid var(--line) }
.ag table.list td { padding: 10px; border-bottom: 1px solid var(--line); vertical-align: top }
.ag table.list tr.off td { opacity: .45 }
.ag .field textarea, .ag .field select { width: 100%; font: inherit; font-size: 15px; border: 1px solid var(--line);
  border-radius: 12px; padding: 10px 14px; background: var(--fill); color: var(--ink) }
.ag .field textarea { min-height: 110px; line-height: 1.45 }
.ag .field input[type=checkbox] { width: auto }
.ag iframe.mail { width: 100%; height: 640px; border: 0; border-radius: 16px; background: #fff }
.ag .problems { margin: 0 0 14px }
.ag .notice { margin: 0 0 18px }
.ag .faq { border-top: 1px solid var(--line); padding: 16px 0 }
.ag .faq:first-of-type { border-top: 0 }
.ag details { margin-top: 12px }
.ag details summary { cursor: pointer; font-weight: 600; color: #67e8f9 }
.ag details[open] summary { margin-bottom: 12px }
.ag .faq h3 { font-size: 17px; margin: 0 }
.ag .faq.off h3, .ag .faq.off .answer { opacity: .5 }
.ag .asks { color: var(--ink-2); font-size: 13.5px; margin: 6px 0 10px }
.ag .answer { white-space: pre-wrap; background: var(--fill); border-radius: 12px; padding: 12px 14px; font-size: 14px }
.ag .mock { font-size: 13px; color: #fdba74; margin: 0 0 18px }
"""

_SCRIPT = """<script>
(function () {
  var bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.triage;
  if (!bridge) return;
  function send(action, value) { bridge.postMessage({ action: action, value: value || '' }); }
  function form(id) {
    var out = {};
    document.querySelectorAll('#' + id + ' [name]').forEach(function (e) {
      out[e.name] = e.type === 'checkbox' ? (e.checked ? '1' : '') : e.value;
    });
    return JSON.stringify(out);
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-action]');
    if (!b || b.disabled) return;
    e.preventDefault();
    var value = b.dataset.form ? form(b.dataset.form) : b.dataset.value;
    if (b.dataset.busy) { b.textContent = b.dataset.busy; b.disabled = true; }
    send(b.dataset.action, value);
  });
  // Resident details for a preview arrive from the app, never from the file.
  var data = null;
  function esc(s) { var d = document.createElement('div'); d.textContent = s == null ? '' : String(s); return d.innerHTML; }
  function draw() {
    var host = document.getElementById('recipients');
    if (!host || !data) return;
    var rows = data.recipients.map(function (r) {
      var act = '';
      if (data.editable && (r.status === 'pending' || r.status === 'failed'))
        act = '<button class="btn" data-action="concierge_remove" data-value="' + esc(data.run + ':' + r.id) + '">Remove</button>';
      if (data.editable && r.status === 'removed')
        act = '<button class="btn" data-action="concierge_restore" data-value="' + esc(data.run + ':' + r.id) + '">Put back</button>';
      return '<tr class="' + (r.status === 'removed' ? 'off' : '') + '"><td>' + esc(r.name) + '<br><small>' + esc(r.email || 'no email on file') +
        '</small></td><td>' + esc(r.unit) + '</td><td>' + esc(r.count) + '</td><td>' + esc(r.dates) + '</td><td>' +
        esc(r.last || 'never') + '</td><td>' + esc(r.label) + '</td><td>' + act + '</td></tr>';
    }).join('');
    host.innerHTML = '<table class="list"><thead><tr><th>Recipient</th><th>Unit</th><th>Entries</th><th>Logged</th>' +
      '<th>Last sent this notice</th><th>Status</th><th></th></tr></thead><tbody>' + rows + '</tbody></table>';
  }
  window.__agentFill = function (d) { data = d; draw(); };
  var live = document.getElementById('live');
  if (live && window.MutationObserver) new MutationObserver(function () {
    if (document.getElementById('recipients') && !document.querySelector('#recipients table')) draw();
  }).observe(live, { childList: true, subtree: true });
  send('agent_ready', document.body.dataset.run || '');
})();
</script>"""


def _switch(agent: str, on: bool, label: str) -> str:
    return (f'<div class="row"><span class="state {"on" if on else ""}">{label} is {"on" if on else "off"}</span>'
            + _btn("Turn off" if on else "Turn on", "agent_switch", f"{agent}:{'off' if on else 'on'}",
                   kind="" if on else "dark") + "</div>")


def _notices(ctx) -> str:
    out = ""
    if ctx.get("notice"):
        out += f'<div class="notice">{_esc(ctx["notice"])}</div>'
    if ctx.get("problems"):
        out += '<div class="problems">' + "<br>".join(_esc(_cap(p)) for p in ctx["problems"]) + "</div>"
    return out


def _mock_note(ctx) -> str:
    if not ctx.get("mock"):
        return ""
    return ('<p class="mock">Practice mode: these pages run on fake residents, and nothing is emailed or '
            "posted.</p>")


def _preview_html(html: str, images: dict) -> str:
    """The notice for the preview frame: inline images as data URLs."""
    def sub(m):
        cid = m.group(2)
        if cid in images:
            mime, data = images[cid]
            return f'{m.group(1)}data:{mime};base64,{base64.b64encode(data).decode()}{m.group(3)}'
        return m.group(0)
    return re.sub(r'(src\s*=\s*["\'])cid:([^"\']+)(["\'])', sub, html, flags=re.I)


def packages(ctx) -> str:
    prop, t, p = ctx["property"], ctx.get("template"), ctx.get("preview")
    tmpl_state = ("Not imported. Sending is blocked until it is." if t is None else
                  f"Imported {_esc(t.updated_at[:16].replace('T', ' '))} UTC by {_esc(t.updated_by)}. "
                  f"Subject: {_esc(t.subject)}.")
    tproblems = ctx.get("template_problems") or []
    link = ctx.get("at_your_service")
    out = f"""
<h1>Package Concierge</h1>
<p class="lede">Emails a pickup notice to residents with an oversized package logged in RiseIO over the past 21 days,
using your saved "Oversized Packages" template. Runs only when you start it, and sends nothing until you press Send.</p>
{_mock_note(ctx)}{_notices(ctx)}
<div class="panel">{_switch("concierge", ctx["concierge_on"], "The Package Concierge")}</div>
<div class="panel" id="propform"><h2>Sending</h2>
<p class="help">Sent from {_esc(ctx["staff_email"] or "your address (add it in Settings)")}, residents in Bcc only.</p>
<div class="field"><label>Cc on every notice</label><input name="experience_cc" value="{_esc(prop.get("experience_cc"))}" placeholder="experience@yourproperty.com"></div>
<div class="field"><label>Property time zone (for the 21 days)</label><input name="time_zone" value="{_esc(prop.get("time_zone"))}" placeholder="America/Los_Angeles; blank uses this Mac's"></div>
<div class="field"><label>Your signature, added once below the notice</label><textarea name="signature">{_esc(ctx["signature"])}</textarea></div>
{_btn("Save", "agent_property_save", form="propform", kind="")}
</div>
<div class="panel"><h2>The "Oversized Packages" template</h2>
<p class="help">Captured from Outlook, the way the welcome template is: open the Email tab, start a new message and
insert your "Oversized Packages" template (Mail template), then press Capture. Images are copied in with it. Capture
again whenever the saved template changes. A saved .eml copy can be imported instead.</p>
<p>{tmpl_state}</p>
{"".join(f'<div class="problems">{_esc(_cap(x))}.</div>' for x in tproblems)}
{"" if t is None else ('<p>"At Your Service" link below the message: found.</p>' if link else
  '<div class="problems">No "At Your Service" link was found in the template. Check this before real use.</div>')}
<div class="row">{_btn("Capture from Outlook", "agent_template_capture", busy="Capturing...")}{_btn("Import a .eml file...", "agent_template_import", kind="")}</div>
</div>
<div class="panel"><h2>Prepare a notice</h2>
<p class="help">Reads every "Oversized Package" entry logged in the past 21 days, today included. If any part of the list
can't be read, it stops and nothing is sent.</p>
{_btn("Prepare", "concierge_prepare", busy="Reading RiseIO...", disabled=not ctx["concierge_on"])}
</div>"""
    if p is not None:
        sent = ctx.get("sent_view", False)
        out += f"""
<div class="panel"><h2>{"Result" if sent else "Preview"}</h2>
<div class="facts">
<div><b>{p.start:%b %-d} to {p.end:%b %-d}</b><span>Date range</span></div>
<div><b>{p.entries}</b><span>Oversized entries</span></div>
<div><b>{p.unique_recipients}</b><span>Unique recipients</span></div>
<div><b>{sum(r.status == "no_email" for r in p.recipients)}</b><span>No email on file</span></div>
</div>
{"".join(f'<div class="problems">Not ready to send: {_esc(x)}.</div>' for x in p.problems)}
<div id="recipients"></div>
<div class="row" style="margin-top:16px">
{_btn("Send to the rest" if any(r.status == "sent" for r in p.recipients) else "Send",
      "concierge_send", str(p.run_id), busy="Sending...", disabled=bool(p.problems) or not p.sendable)}
</div></div>
<div class="panel"><h2>The email</h2><p class="help">Subject: {_esc(p.subject)}</p>
<iframe class="mail" sandbox srcdoc="{_esc(_preview_html(p.html, ctx.get("images") or {}))}"></iframe></div>"""
    return out


def faqs(ctx) -> str:
    items = ""
    for f in ctx["faqs"]:
        fid = f"f{f.id}"
        items += f"""
<div class="faq{"" if f.enabled else " off"}" id="{fid}">
<div class="row" style="justify-content:space-between"><h3>{_esc(f.title)}</h3>
<span class="state {"on" if f.enabled else ""}">{"In use" if f.enabled else ("Draft" if _is_draft(f.answer) else "Disabled")}</span></div>
{f'<p class="asks">Asked like: {_esc("; ".join(f.examples))}</p>' if f.examples else ""}
{f'<p class="asks">Not covered: {_esc(f.scope_note)}</p>' if f.scope_note else ""}
<div class="answer">{_esc(f.answer)}</div>
{'<p class="asks">The next message after this answer goes to staff.</p>' if f.flag_follow_up else ""}
<div class="row" style="margin-top:10px">{_btn("Enable" if not f.enabled else "Disable", "faq_toggle", f"{f.id}:{'on' if not f.enabled else 'off'}", kind="")}</div>
<details><summary>Edit</summary>
<input type="hidden" name="id" value="{f.id}">
<div class="field"><label>Title</label><input name="title" value="{_esc(f.title)}"></div>
<div class="field"><label>Approved answer, sent word for word</label><textarea name="answer">{_esc(f.answer)}</textarea></div>
<div class="field"><label>Example questions, one per line</label><textarea name="examples">{_esc(chr(10).join(f.examples))}</textarea></div>
<div class="field"><label>Not covered (optional): what this answer does not answer</label><input name="scope_note" value="{_esc(f.scope_note)}"></div>
<div class="field"><label><input type="checkbox" name="flag_follow_up" {"checked" if f.flag_follow_up else ""}> Send the resident's next message to staff (when the answer asks for details)</label></div>
<div class="row">{_btn("Save", "faq_save", form=fid, kind="")}</div>
</details></div>"""
    pv = ctx.get("faq_preview")
    pv_html = ""
    if pv:
        pv_html = f'<p>{_esc(pv["what"])}</p>' + (f'<div class="answer">{_esc(pv["reply"])}</div>' if pv.get("reply") else "")
    return f"""
<h1>FAQ Chatbot</h1>
<p class="lede">Answers a resident's chat message with an approved answer, word for word, when it matches an FAQ by
meaning. Anything else gets the holding reply and goes to staff. It runs only when a chat message arrives.</p>
{_mock_note(ctx)}{_notices(ctx)}
<div class="panel">{_switch("faq", ctx["faq_on"], "The FAQ Chatbot")}
<p class="help" style="margin-top:12px">{"Listens to RiseIO Chats through your sign-in in the app's browser: RiseIO pushes each new message, and the bot answers it from your account as Message to Resident. Flags for staff go in as an Internal Note. Needs ANTHROPIC_API_KEY." if ctx.get("chat_connected") else "Practice mode: not connected to RiseIO chat. Previews below work."}</p></div>
<div class="panel"><h2>FAQs</h2>
<p class="help">The approved answers, sent word for word. Edit, disable or add more here; no code change needed.</p>
{items or '<p class="help">None yet.</p>'}</div>
<div class="panel"><h2>Try a message</h2>
<p class="help">What the bot would send. Uses the model when ANTHROPIC_API_KEY is set; nothing is posted.</p>
<div id="tryform"><div class="field"><input name="text" placeholder="Is there guest parking?"></div></div>
{_btn("Preview", "faq_preview", form="tryform", busy="Checking...", kind="")}
{pv_html}</div>
<div class="panel" id="newfaq"><h2>Add an FAQ</h2>
<div class="field"><label>Title</label><input name="title"></div>
<div class="field"><label>Approved answer, sent word for word</label><textarea name="answer"></textarea></div>
<div class="field"><label>Example questions, one per line</label><textarea name="examples"></textarea></div>
<div class="field"><label>Not covered (optional)</label><input name="scope_note"></div>
<div class="field"><label><input type="checkbox" name="flag_follow_up"> Send the resident's next message to staff</label></div>
{_btn("Add", "faq_save", form="newfaq")}</div>
<div class="panel" id="holdform"><h2>Holding reply</h2>
<p class="help">Sent when no FAQ answers the message, once while a chat waits for staff.</p>
<div class="field"><textarea name="text">{_esc(ctx["holding"])}</textarea></div>
{_btn("Save", "faq_holding_save", form="holdform", kind="")}</div>"""


def chats(ctx) -> str:
    rows = "".join(
        f'<tr><td>{_esc(c["chat_id"])}</td><td>{"Urgent" if c["urgent"] else ""}</td>'
        f'<td>{_esc({"waiting": "Waiting for staff", "staff": "Staff replied"}.get(c["mode"], c["mode"]))}</td>'
        f'<td>{_esc(c["flag_reason"])}</td><td>{_esc(c["updated_at"][:16].replace("T", " "))}</td>'
        f'<td>{_btn("Close", "chat_close", c["chat_id"], kind="")}</td></tr>' for c in ctx["chats"])
    return f"""
<h1>Chats for staff</h1>
<p class="lede">Chats the bot handed to staff. Read and answer them in RiseIO; residents see only their own chat
there. Close one here when you are done, and the bot may answer that chat again.</p>
{_mock_note(ctx)}{_notices(ctx)}
<div class="panel">{"<table class='list'><thead><tr><th>Chat</th><th></th><th>State</th><th>Why</th><th>Updated (UTC)</th><th></th></tr></thead><tbody>" + rows + "</tbody></table>" if rows else "<p class='help'>Nothing waiting.</p>"}</div>"""


def log(ctx) -> str:
    rows = "".join(
        f'<tr><td>{_esc(e["at"][:19].replace("T", " "))}</td><td>{_esc({"concierge": "Packages", "faq": "FAQs"}.get(e["agent"], e["agent"]))}</td>'
        f'<td>{_esc(e["action"])}</td><td>{_esc(e["actor"])}</td><td>{_esc(e["result"])}</td><td>{_esc(e["detail"])}</td></tr>'
        for e in ctx["log"])
    return f"""
<h1>Agent log</h1>
<p class="lede">Every agent action: what it did, when (UTC), who started it and the result. No resident details.</p>
{_notices(ctx)}
<div class="panel">{"<table class='list'><thead><tr><th>When</th><th>Agent</th><th>Action</th><th>By</th><th>Result</th><th>Detail</th></tr></thead><tbody>" + rows + "</tbody></table>" if rows else "<p class='help'>Nothing yet.</p>"}</div>"""


_RENDER = {"packages": packages, "faqs": faqs, "chats": chats, "log": log}


def render(page: str, ctx: dict) -> str:
    if page not in _RENDER:
        page = "packages"
    nav = [(TITLES[x], "agents_page", x, x == page) for x in PAGES]
    header_html = hero.header(nav, ("Back to board", "agents_close", ""))
    run = ctx.get("preview").run_id if page == "packages" and ctx.get("preview") is not None else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Housewarm agents</title>
<style>{board.CSS}{welcome.CSS}{CSS}{hero.CSS}{hero.THEME_CSS}</style>
</head>
<body data-run="{run}">
{hero.backdrop(ctx.get("logo", ""))}
<div id="live">
{header_html}
<div class="wrap"><div class="ag">
{_RENDER[page](ctx)}
</div></div>
<!--/live--></div>
{_SCRIPT}
{board.SCROLL_JS}
{hero.script()}
</body>
</html>
"""


def fill_payload(preview, editable: bool) -> str:
    """Resident details for the open preview, for window.__agentFill. Memory only."""
    labels = {"pending": "Will be sent", "removed": "Removed by staff", "sent": "Sent", "failed": "Not sent: failed",
              "no_email": "Not sent: no email on file", "duplicate_address": "Not sent: same address as another"}
    return json.dumps({
        "run": preview.run_id, "editable": editable,
        "recipients": [{"id": r.resident_id, "name": r.name, "unit": r.unit, "email": r.email, "count": r.entry_count,
                        "dates": ", ".join(d.strftime("%b %-d") for d in r.log_dates),
                        "last": r.last_sent[:10] if r.last_sent else "", "status": r.status,
                        "label": labels.get(r.status, r.status) + (f" ({r.reason})" if r.status == "failed" and r.reason else "")}
                       for r in preview.recipients]})
