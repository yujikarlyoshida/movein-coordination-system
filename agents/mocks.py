"""
Stand-ins for RiseIO and Outlook, with fake data only (.invalid addresses,
made-up names). Used for development, demos and tests until the real adapters
can be built on official APIs (see adapters.py). They send and post nothing:
they record what would have gone out.
"""

from __future__ import annotations

from datetime import datetime

from .adapters import (ChatMessage, Delivery, DeliveryPage, LookupFailed, OutgoingMail, Resident,
                       SendFailed)


class FakeRiseIO:
    """Delivery history and resident lookup, read-only. Any attempt to call
    something that would write is recorded and refused."""

    def __init__(self, deliveries: list[Delivery], residents: list[Resident], page_size: int = 2):
        self._deliveries = list(deliveries)
        self._residents = {r.id: r for r in residents}
        self.page_size = page_size
        self.calls: list[str] = []
        self.fail_on_page: int | None = None      # page number (0-based) that fails
        self.fail_resident: set[str] = set()
        self.write_attempts: list[str] = []

    def __getattr__(self, name):
        if name.startswith(("create", "update", "delete", "post", "put", "patch", "log_", "save", "write")):
            self.__dict__.setdefault("write_attempts", []).append(name)
            raise PermissionError(f"read-only: {name} is not available")
        raise AttributeError(name)

    def list_deliveries(self, property_id, delivery_type, start, end, page=None) -> DeliveryPage:
        n = int(page or 0)
        self.calls.append(f"list_deliveries:{n}")
        if self.fail_on_page is not None and n == self.fail_on_page:
            raise LookupFailed("RiseIO did not answer")
        hits = [d for d in self._deliveries if d.type == delivery_type and start <= d.logged_at <= end]
        hits.sort(key=lambda d: d.logged_at)
        chunk = hits[n * self.page_size:(n + 1) * self.page_size]
        more = (n + 1) * self.page_size < len(hits)
        return DeliveryPage(items=chunk, next_page=str(n + 1) if more else None)

    def get_resident(self, property_id, resident_id) -> Resident:
        self.calls.append("get_resident")
        if resident_id in self.fail_resident:
            raise LookupFailed("RiseIO did not answer")
        try:
            return self._residents[resident_id]
        except KeyError:
            raise LookupFailed("no such resident") from None


class FakeMail:
    """Records every message instead of sending it."""

    def __init__(self, max_recipients: int = 500, signature_added: bool = False):
        self.max_recipients = max_recipients
        self.signature_added = signature_added
        self.sent: list[tuple[str, OutgoingMail]] = []
        self.fail_next = 0

    def adds_signature(self) -> bool:
        return self.signature_added

    def send(self, message: OutgoingMail, idempotency_key: str) -> str:
        if self.fail_next:
            self.fail_next -= 1
            raise SendFailed("the mail service refused the message")
        if any(key == idempotency_key for key, _ in self.sent):
            return idempotency_key          # the same send again: not sent twice
        self.sent.append((idempotency_key, message))
        return idempotency_key


class FakeChat:
    """Records replies and flags instead of posting them."""

    def __init__(self):
        self.replies: list[tuple[str, str, str]] = []      # (chat_id, text, key)
        self.flags: list[tuple[str, str, bool]] = []       # (chat_id, reason, urgent)
        self.fail_next = 0

    def send_reply(self, property_id, chat_id, text, idempotency_key) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise SendFailed("the chat service did not take the reply")
        if any(k == idempotency_key for _, _, k in self.replies):
            return
        self.replies.append((chat_id, text, idempotency_key))

    def flag_for_staff(self, property_id, chat_id, reason, urgent) -> None:
        self.flags.append((chat_id, reason, urgent))


def demo_data(now: datetime) -> tuple[list[Delivery], list[Resident]]:
    """A small fake property for demos: names and addresses are made up."""
    from datetime import timedelta

    residents = [
        Resident("R1", "Resident Alpha", "0101", "r-alpha@example.invalid"),
        Resident("R2", "Resident Bravo", "0202", "r-bravo@example.invalid"),
        Resident("R3", "Sample Holdings LLC", "0303", "housing@sample-co.invalid"),
        Resident("R4", "Resident Delta", "0404", ""),
    ]
    deliveries = [
        Delivery("D1", "Oversized Package", now - timedelta(days=2), "R1"),
        Delivery("D2", "Oversized Package", now - timedelta(days=9), "R1"),
        Delivery("D3", "Oversized Package", now - timedelta(days=5), "R2"),
        Delivery("D4", "Oversized Package", now - timedelta(days=12), "R3"),
        Delivery("D5", "Oversized Package", now - timedelta(days=1), "R4"),
        Delivery("D6", "Package", now - timedelta(days=1), "R2"),
        Delivery("D7", "Oversized Package", now - timedelta(days=30), "R2"),
    ]
    return deliveries, residents


__all__ = ["FakeRiseIO", "FakeMail", "FakeChat", "demo_data", "ChatMessage"]
