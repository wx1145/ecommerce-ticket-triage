"""数据模型。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    channel: str
    message: str
    provided_order_id: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "ticket_id": self.ticket_id,
            "channel": self.channel,
            "message": self.message,
            "provided_order_id": self.provided_order_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Ticket":
        return cls(
            ticket_id=str(data.get("ticket_id", "")).strip(),
            channel=str(data.get("channel", "")).strip(),
            message=str(data.get("message", "")).strip(),
            provided_order_id=str(data.get("provided_order_id", "")).strip(),
        )


def blank_review(status: str = "待审核") -> dict[str, Any]:
    return {
        "status": status,
        "reviewer": "",
        "reviewed_at": "",
        "note": "",
        "final": None,
    }
