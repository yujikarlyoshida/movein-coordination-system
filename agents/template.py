"""
The "Oversized Packages" mail template, as saved in Outlook.

Outlook keeps saved mail templates ("My templates") in the mailbox's own
settings, and no authorized integration here can read them: Microsoft Graph
documents no endpoint for them, and the app's Graph access is read-only. So a
copy is imported into Housewarm, images included, and staff update it from the
Packages page whenever the saved one changes.

How to make the copy: in Outlook, start a new message, insert the "Oversized
Packages" template, send it to yourself, open it and use Download (or drag it
from Outlook for Mac to the desktop) to get a .eml file. Import that file. The
copy keeps the subject, wording, images and layout as saved; only Outlook's
automatic signature block (id "Signature") is removed, because the sending
staff member's signature is added once when the notice goes out.

Sending is blocked while the template or any image it uses is missing.
"""

from __future__ import annotations

import email
import email.policy
import html as html_mod
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from . import db

NAME = "Oversized Packages"


@dataclass
class Template:
    subject: str
    html: str
    images: dict[str, tuple[str, bytes]] = field(default_factory=dict)   # cid -> (mime, data)
    updated_at: str = ""
    updated_by: str = ""


class _DropSignature(HTMLParser):
    """The HTML without Outlook's automatic signature block (id Signature)."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.depth:
            if tag not in self.VOID:
                self.depth += 1
            return
        if (a.get("id") or "").lower() in ("signature", "x_signature") and tag not in self.VOID:
            self.depth = 1
            return
        self.out.append(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        if not self.depth:
            self.out.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            self.depth -= 1
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.depth:
            self.out.append(data)

    def handle_entityref(self, name):
        if not self.depth:
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if not self.depth:
            self.out.append(f"&#{name};")

    def handle_comment(self, data):
        if not self.depth:
            self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        self.out.append(f"<!{decl}>")


def _without_signature(html: str) -> str:
    p = _DropSignature()
    p.feed(html)
    p.close()
    return "".join(p.out)


def parse_eml(raw: bytes) -> Template:
    """Subject, HTML body and inline images from a saved message (.eml)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(msg.get("Subject") or "").strip()
    body = msg.get_body(preferencelist=("html",))
    if body is None:
        raise ValueError("the file has no HTML body; export the message with its formatting")
    html = _without_signature(body.get_content())
    images: dict[str, tuple[str, bytes]] = {}
    for part in msg.walk():
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        if cid and part.get_content_maintype() == "image":
            images[cid] = (part.get_content_type(), part.get_payload(decode=True) or b"")
    return Template(subject=subject, html=html, images=images)


def save(property_id: str, t: Template, actor: str) -> None:
    with db.connect() as c:
        c.execute("INSERT INTO mail_template (property, name, subject, html, updated_at, updated_by) "
                  "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (property, name) DO UPDATE SET subject = excluded.subject, "
                  "html = excluded.html, updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                  (property_id, NAME, t.subject, t.html, db.now(), actor))
        c.execute("DELETE FROM mail_template_image WHERE property = ? AND template = ?", (property_id, NAME))
        c.executemany("INSERT INTO mail_template_image (property, template, cid, mime, data) VALUES (?, ?, ?, ?, ?)",
                      [(property_id, NAME, cid, mime, data) for cid, (mime, data) in t.images.items()])
    db.audit(property_id, "concierge", "template imported", actor, "ok",
             f"{len(t.images)} image(s); problems: {', '.join(problems(t)) or 'none'}")


def import_eml(property_id: str, raw: bytes, actor: str) -> Template:
    t = parse_eml(raw)
    save(property_id, t, actor)
    return t


def load(property_id: str) -> Template | None:
    with db.connect() as c:
        row = c.execute("SELECT * FROM mail_template WHERE property = ? AND name = ?", (property_id, NAME)).fetchone()
        if row is None:
            return None
        imgs = c.execute("SELECT cid, mime, data FROM mail_template_image WHERE property = ? AND template = ?",
                         (property_id, NAME)).fetchall()
    return Template(subject=row["subject"], html=row["html"],
                    images={r["cid"]: (r["mime"], bytes(r["data"])) for r in imgs},
                    updated_at=row["updated_at"], updated_by=row["updated_by"])


_IMG_SRC = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*([\"'])(.*?)\1", re.I | re.S)


def image_sources(html: str) -> list[str]:
    return [m.group(2) for m in _IMG_SRC.finditer(html)]


def problems(t: Template | None) -> list[str]:
    """What blocks sending. Empty when the copy is complete."""
    if t is None:
        return [f'the "{NAME}" template has not been imported']
    out = []
    if not t.subject:
        out.append("the template has no subject")
    if not re.sub(r"<[^>]+>|\s|&nbsp;", "", t.html):
        out.append("the template has no body")
    srcs = image_sources(t.html)
    if not srcs:
        out.append("the template has no images; import it with its images")
    for src in srcs:
        if src.lower().startswith("cid:"):
            cid = src[4:]
            if cid not in t.images or not t.images[cid][1]:
                out.append(f"an image is missing ({cid})")
        elif not src.lower().startswith("data:image/"):
            out.append("an image is linked from the web rather than stored with the template")
    return out


def has_at_your_service_link(t: Template | None) -> bool:
    """Is there an "At Your Service" link in the saved template?"""
    if t is None:
        return False
    for m in re.finditer(r"<a\b[^>]*\bhref\s*=\s*([\"'])(.*?)\1[^>]*>(.*?)</a>", t.html, re.I | re.S):
        text = re.sub(r"<[^>]+>", "", m.group(3))
        if m.group(2).strip() and "at your service" in html_mod.unescape(text).lower():
            return True
    return False


_MOBILE = ('<meta name="viewport" content="width=device-width, initial-scale=1">'
           '<style>img{max-width:100%!important;height:auto!important}'
           'table{max-width:100%!important}</style>')


def render(t: Template, signature_html: str, mail_adds_signature: bool) -> str:
    """
    The notice as it goes out: the template unchanged, a viewport and an image
    rule so it fits a phone, and the staff member's signature once, after the
    sign-off. None added when the mail system adds its own.
    """
    html = t.html
    if re.search(r"<head[^>]*>", html, re.I):
        html = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + _MOBILE, html, count=1, flags=re.I)
    else:
        html = _MOBILE + html
    if signature_html and not mail_adds_signature:
        block = f'<div id="housewarm-signature">{signature_html}</div>'
        if re.search(r"</body>", html, re.I):
            html = re.sub(r"(</body>)", lambda m: block + m.group(1), html, count=1, flags=re.I)
        else:
            html += block
    return html


def signature_html(text: str) -> str:
    """Staff signature from plain text (one line per line)."""
    lines = [html_mod.escape(x) for x in (text or "").strip().splitlines()]
    return "<br>".join(lines)
