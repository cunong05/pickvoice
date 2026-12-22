"""PickVoice core: hands-free warehouse dispatcher logic.

Pure standard library so the dialog and inventory rules can be tested
locally with a ConversationRelay simulator before any phone number,
tunnel, or paid minute is used. Every stock number spoken by the agent
comes from Inventory; the parser never invents quantities or locations.
Writes (reserve, pick task, count, damage) only happen after the caller
confirms the spoken summary, per the project rules.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30,
}


@dataclass
class Item:
    sku: str
    name: str
    size: str
    color: str
    bin: str
    stock: int
    reserved: int = 0

    @property
    def available(self) -> int:
        return self.stock - self.reserved


SEED = [
    Item("PNT-BLK-32", "pants", "32", "black", "B3", 14),
    Item("PNT-BLK-30", "pants", "30", "black", "B3", 9),
    Item("PNT-NVY-32", "pants", "32", "navy", "B4", 3),
    Item("SHT-WHT-M", "shirt", "M", "white", "A1", 22),
    Item("SHT-BLU-L", "shirt", "L", "blue", "A2", 6),
    Item("JKT-GRY-L", "jacket", "L", "grey", "C1", 2),
    Item("DRS-PNK-S", "dress", "S", "pink", "C2", 8),
    Item("SKT-BLK-M", "skirt", "M", "black", "C3", 11),
]


@dataclass
class Inventory:
    items: list[Item] = field(default_factory=lambda: [Item(**vars(i)) for i in SEED])
    tasks: list[dict] = field(default_factory=list)
    reports: list[dict] = field(default_factory=list)
    log: list[str] = field(default_factory=list)

    def find(self, text: str) -> Item | None:
        t = text.lower()
        best, score = None, 0
        for item in self.items:
            s = 0
            if item.name in t:
                s += 2
            if item.color in t:
                s += 2
            if re.search(rf"\b{re.escape(item.size.lower())}\b", t):
                s += 2
            if item.sku.lower() in t:
                s += 6
            if s > score:
                best, score = item, s
        return best if score >= 4 else None

    def by_bin(self, bin_id: str) -> list[Item]:
        return [i for i in self.items if i.bin.lower() == bin_id.lower()]


def parse_number(text: str) -> int | None:
    t = text.lower()
    m = re.search(r"\b(\d{1,3})\b", t)
    if m:
        return int(m.group(1))
    for word, value in WORDS.items():
        if re.search(rf"\b{word}\b", t):
            return value
    return None


@dataclass
class Session:
    inv: Inventory = field(default_factory=Inventory)
    pending: dict | None = None
    actions: list[str] = field(default_factory=list)
    interrupted: bool = False

    # -- ConversationRelay message handling -------------------------------
    def handle(self, msg: dict) -> list[dict]:
        kind = msg.get("type", "")
        if kind in ("setup", "connected"):
            return [self._say(
                "PickVoice here. Say check stock, reserve, count a bin, "
                "or report damage. What do you need?")]
        if kind == "interrupt":
            self.interrupted = True
            return []
        if kind == "dtmf":
            digit = str(msg.get("digit", ""))
            if digit == "1":
                return self._confirm()
            if digit == "2":
                self.pending = None
                return [self._say("Cancelled. Nothing was written.")]
            return []
        if kind == "prompt":
            return [self._say(self.respond(str(msg.get("voicePrompt", ""))))]
        return []

    @staticmethod
    def _say(text: str) -> dict:
        return {"type": "text", "token": text, "last": True}

    def _confirm(self) -> list[dict]:
        return [self._say(self.respond("yes"))]

    # -- Dialog ------------------------------------------------------------
    def respond(self, text: str) -> str:
        t = " ".join(text.lower().split())
        if not t:
            return "I did not catch that. Please say it again."
        if self.pending:
            if re.search(r"\b(yes|yeah|confirm|correct|ok|okay)\b", t):
                return self._apply_pending()
            if re.search(r"\b(no|cancel|stop|wrong)\b", t):
                self.pending = None
                return "Cancelled. Nothing was written. What next?"
            return "Please say yes to confirm, or no to cancel."
        if re.search(r"\b(summary|done|finish|goodbye|bye)\b", t):
            return self._summary()
        if "damage" in t or "damaged" in t or "broken" in t:
            return self._stage_damage(t)
        if "count" in t:
            return self._stage_count(t)
        if "reserve" in t or "pick" in t:
            return self._stage_reserve(t)
        if "low" in t and "stock" in t:
            low = [i for i in self.inv.items if i.available <= 3]
            if not low:
                return "No low stock alerts right now."
            parts = [f"{i.color} {i.name} size {i.size}, {i.available} left in bin {i.bin}"
                     for i in low]
            return "Low stock: " + "; ".join(parts) + "."
        if "check" in t or "stock" in t or "where" in t or "how many" in t:
            item = self.inv.find(t)
            if not item:
                return ("I could not match that item. Say the item, color, "
                        "and size, for example black pants size 32.")
            return (f"{item.color.capitalize()} {item.name} size {item.size}: "
                    f"{item.available} available in bin {item.bin}, "
                    f"{item.reserved} reserved.")
        return ("I can check stock, reserve items, count a bin, or report "
                "damage. Which one?")

    def _stage_reserve(self, t: str) -> str:
        item = self.inv.find(t)
        if not item:
            return ("Which item? Say the item, color, and size, "
                    "for example reserve two black pants size 32.")
        qty = parse_number(re.sub(rf"\b{item.size.lower()}\b", "", t)) or 1
        order_m = re.search(r"order\s+([a-z0-9]+)", t)
        order = order_m.group(1).upper() if order_m else "walk-in"
        if qty > item.available:
            return (f"Only {item.available} available in bin {item.bin}, "
                    f"so I cannot reserve {qty}.")
        self.pending = {"kind": "reserve", "sku": item.sku, "qty": qty,
                        "order": order}
        return (f"Reserve {qty} {item.color} {item.name} size {item.size} "
                f"from bin {item.bin} for order {order}, and create a "
                f"picking task. Say yes to confirm, or no to cancel.")

    def _stage_count(self, t: str) -> str:
        bin_m = re.search(r"bin\s+([a-z]\d)", t)
        qty = parse_number(re.sub(r"bin\s+[a-z]\d", "", t))
        if not bin_m or qty is None:
            return "Say it like this: bin B3 count is eleven."
        items = self.inv.by_bin(bin_m.group(1).upper())
        if not items:
            return f"Bin {bin_m.group(1).upper()} is not in the system."
        item = items[0]
        self.pending = {"kind": "count", "sku": item.sku, "qty": qty}
        return (f"Set {item.color} {item.name} size {item.size} in bin "
                f"{item.bin} to {qty}. System shows {item.stock}. "
                f"Say yes to confirm, or no to cancel.")

    def _stage_damage(self, t: str) -> str:
        item = self.inv.find(t)
        qty = parse_number(re.sub(rf"\b{item.size.lower()}\b", "", t)) if item else None
        if not item:
            return "Which item is damaged? Say the item, color, and size."
        qty = qty or 1
        self.pending = {"kind": "damage", "sku": item.sku, "qty": qty}
        return (f"Report {qty} damaged {item.color} {item.name} "
                f"size {item.size} in bin {item.bin}. "
                f"Say yes to confirm, or no to cancel.")

    def _apply_pending(self) -> str:
        p, self.pending = self.pending, None
        item = next(i for i in self.inv.items if i.sku == p["sku"])
        if p["kind"] == "reserve":
            if p["qty"] > item.available:
                return "Stock changed, so that reservation was not written."
            item.reserved += p["qty"]
            task = {"order": p["order"], "sku": item.sku, "qty": p["qty"],
                    "bin": item.bin, "status": "open"}
            self.inv.tasks.append(task)
            msg = (f"Done. Reserved {p['qty']} from bin {item.bin} for "
                   f"order {p['order']}. Picking task created.")
        elif p["kind"] == "count":
            old, item.stock = item.stock, p["qty"]
            item.reserved = min(item.reserved, item.stock)
            msg = (f"Done. Bin {item.bin} count updated from {old} "
                   f"to {item.stock}.")
        else:
            item.stock = max(0, item.stock - p["qty"])
            item.reserved = min(item.reserved, item.stock)
            self.inv.reports.append({"sku": item.sku, "qty": p["qty"],
                                     "bin": item.bin})
            msg = (f"Done. Damage report saved. {item.stock} left "
                   f"in bin {item.bin}.")
        self.actions.append(msg)
        self.inv.log.append(msg)
        return msg + " What next?"

    def _summary(self) -> str:
        if not self.actions:
            return "No actions this call. Goodbye."
        return (f"This call: {len(self.actions)} action"
                f"{'s' if len(self.actions) != 1 else ''} completed. "
                + " ".join(self.actions) + " Goodbye.")


def twiml(ws_url: str) -> str:
    """TwiML that routes an inbound call into ConversationRelay."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response><Connect>"
        f'<ConversationRelay url="{ws_url}" '
        'welcomeGreeting="PickVoice here. What do you need?" '
        'language="en-US" interruptible="true" dtmfDetection="true" '
        'hints="pants,shirt,jacket,dress,skirt,bin,reserve,picking" />'
        "</Connect></Response>"
    )
