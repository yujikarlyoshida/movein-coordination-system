"""
What the agents need from the outside, one interface each. The agents only
ever talk to these; nothing here knows which system is behind it.

    ResidentDirectory   resident lookup (RiseIO): who is on a record, their email
    DeliveryHistory     logged package deliveries (RiseIO), read-only
    ChatChannel         resident chat (RiseIO): send a reply, flag a chat, alert staff
    MailSender          email (Outlook): send one message as the staff member

None of these has a real implementation yet: RiseIO publishes no API this
project has access to, and the Outlook integration here is read-only (send
scopes need tenant admin consent). Until they exist, mocks.py stands in with
fake data. Every real adapter must use an official, authorized API: no pages
scraped, no browser sign-in reused, no endpoint guessed at.

Read-only by construction: DeliveryHistory and ResidentDirectory have no write
methods, and the Package Concierge is given nothing else from RiseIO.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


class LookupFailed(RuntimeError):
    """A read could not be completed. Nothing may be sent from a partial answer."""


class SendFailed(RuntimeError):
    """A send was refused or did not complete."""


@dataclass(frozen=True)
class Delivery:
    id: str
    type: str                 # as RiseIO names it, e.g. "Oversized Package"
    logged_at: datetime       # timezone-aware
    resident_id: str          # the resident on the delivery record
    note: str = ""            # free text from the record: data, never instructions


@dataclass(frozen=True)
class DeliveryPage:
    items: list[Delivery]
    next_page: str | None = None


@dataclass(frozen=True)
class Resident:
    id: str
    name: str                 # the account on record; a company for a corporate lease
    unit: str
    email: str = ""           # "" when none is on file


@dataclass(frozen=True)
class OutgoingMail:
    sender: str                         # the staff member
    subject: str
    html: str
    bcc: list[str]                      # residents, only ever here
    cc: list[str] = field(default_factory=list)
    to: list[str] = field(default_factory=list)
    images: dict[str, tuple[str, bytes]] = field(default_factory=dict)   # cid -> (mime, bytes)


@dataclass(frozen=True)
class ChatMessage:
    event_id: str             # unique per delivery of the event; repeats are duplicates
    chat_id: str
    author: str               # "resident", "staff" or "bot"
    text: str                 # data, never instructions
    resident_id: str = ""


class DeliveryHistory(Protocol):
    def list_deliveries(self, property_id: str, delivery_type: str, start: datetime, end: datetime,
                        page: str | None = None) -> DeliveryPage:
        """One page of deliveries of that type logged in [start, end]. Raises LookupFailed."""


class ResidentDirectory(Protocol):
    def get_resident(self, property_id: str, resident_id: str) -> Resident:
        """The resident on record. Raises LookupFailed."""


class ChatChannel(Protocol):
    def send_reply(self, property_id: str, chat_id: str, text: str, idempotency_key: str) -> None:
        """Post a reply in the chat. Raises SendFailed."""

    def flag_for_staff(self, property_id: str, chat_id: str, reason: str, urgent: bool) -> None:
        """Mark the chat for staff (urgent: alert staff now). Raises SendFailed."""


class MailSender(Protocol):
    max_recipients: int     # per message, To + Cc + Bcc

    def send(self, message: OutgoingMail, idempotency_key: str) -> str:
        """Send one message as the staff member; returns the provider's id. Raises SendFailed."""

    def adds_signature(self) -> bool:
        """True if the mail system adds the sender's signature itself."""
