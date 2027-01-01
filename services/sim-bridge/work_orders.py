"""Maintenance work orders of the data center, kept in one JSON file."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PRIORITIES = ("now", "this week", "next stop")
MOST_KEPT = 200


class WorkOrders:
    def __init__(self, file: Path) -> None:
        self.file, self.lock = file, threading.Lock()

    def all(self) -> list[dict[str, Any]]:
        return json.loads(self.file.read_text("utf-8")) if self.file.exists() else []

    def _save(self, orders: list[dict[str, Any]]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        new = self.file.with_name(self.file.name + ".new")
        new.write_text(json.dumps(orders, ensure_ascii=False, indent=1), "utf-8")
        new.replace(self.file)

    def add(self, equipment_id: str, task: str, reason: str, priority: str) -> dict[str, Any]:
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
        with self.lock:
            orders = self.all()
            for order in orders:
                if order["open"] and order["equipment_id"] == equipment_id and order["task"] == task:
                    raise ValueError(f"Work order {order['id']} already asks for this")
            order = {"id": max((o["id"] for o in orders), default=0) + 1, "equipment_id": equipment_id, "task": task,
                     "reason": reason, "priority": priority, "open": True, "created_at": _now(), "closed_at": None}
            self._save([*orders, order][-MOST_KEPT:])
            return order

    def close(self, number: int) -> dict[str, Any]:
        with self.lock:
            orders = self.all()
            order = next((o for o in orders if o["id"] == number), None)
            if order is None:
                raise ValueError(f"There is no work order {number}")
            if order["open"]:
                order.update(open=False, closed_at=_now())
                self._save(orders)
            return order


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
