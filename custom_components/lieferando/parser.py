"""Parser für Lieferando-Bestellbestätigungen (E-Mail).

Bewusst ohne Home-Assistant-Abhängigkeiten, damit er eigenständig testbar ist.
Lieferando (Just Eat Takeaway) verschickt pro Bestellung eine HTML-Mail
("Bestellung erhalten" / "Bestellung bestätigt") mit Restaurant, Artikeln,
Beträgen, Bestellnummer und einem Foodtracker-Link.
"""

from __future__ import annotations

import html as htmllib
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

TRACKER_RE = re.compile(r"lieferando\.[a-z]+/foodtracker/([A-Za-z0-9]+)")
TD_OPEN_RE = re.compile(r"<td\b([^>]*)>", re.IGNORECASE)
CLASS_RE = re.compile(r'class\s*=\s*"([^"]*)"', re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
TEL_RE = re.compile(r'href\s*=\s*"tel:([+0-9 ()/\-]+)"', re.IGNORECASE)
IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
SRC_RE = re.compile(r'src\s*=\s*"([^"]+)"', re.IGNORECASE)
ALT_RE = re.compile(r'alt\s*=\s*"([^"]*)"', re.IGNORECASE)
MENU_RE = re.compile(r'href\s*=\s*"(https://www\.lieferando\.[a-z]+/[a-z]{2}/menu/[a-z0-9\-]+)', re.IGNORECASE)
PREHEADER_RE = re.compile(r"Die Bestellung von (.+?) ist bald da", re.IGNORECASE)
AMOUNT_RE = re.compile(r"-?\s*€?\s*-?\d[\d.,]*")


@dataclass
class OrderItem:
    """Eine Bestellposition."""

    quantity: int
    name: str
    price: float | None


@dataclass
class LieferandoOrder:
    """Aus einer Mail gelesene Bestellung."""

    message_id: str
    received: datetime
    subject: str
    order_number: str | None = None
    tracking_token: str | None = None
    restaurant: str | None = None
    restaurant_address: str | None = None
    restaurant_phone: str | None = None
    restaurant_logo: str | None = None
    restaurant_url: str | None = None
    items: list[OrderItem] = field(default_factory=list)
    charges: dict[str, float] = field(default_factory=dict)
    total: float | None = None
    # Live-Felder (nur im API-Modus gefüllt)
    is_active: bool | None = None
    status_raw: str | None = None
    status_text: str | None = None
    sub_status_text: str | None = None
    eta: datetime | None = None
    eta_text: str | None = None
    finished_at: datetime | None = None
    is_delayed: bool | None = None
    courier_trackable: bool | None = None
    service_type: str | None = None
    payment_method: str | None = None
    eta_start: datetime | None = None
    eta_end: datetime | None = None
    progress_step: int | None = None
    progress_steps: int | None = None
    status_history: list[dict] = field(default_factory=list)
    driver_tracking: bool | None = None

    @property
    def tracking_url(self) -> str | None:
        """Link zum Foodtracker."""
        if not self.tracking_token:
            return None
        return f"https://www.lieferando.de/foodtracker/{self.tracking_token}"

    @property
    def uid(self) -> str:
        """Stabile ID der Bestellung (eine Bestellung kann mehrere Mails haben)."""
        return self.tracking_token or self.order_number or self.message_id

    def items_summary(self) -> str:
        """Kurzfassung der Artikel, z. B. '1× Pizza Salami, 2× Cola'."""
        return ", ".join(f"{i.quantity}× {i.name}" for i in self.items)

    def to_dict(self) -> dict:
        """Serialisierbare Form für den Speicher."""
        data = asdict(self)
        for key in _DATETIME_FIELDS:
            if data.get(key) is not None:
                data[key] = data[key].isoformat()
        return data

    @classmethod
    def from_dict(cls, data: dict) -> LieferandoOrder:
        """Gegenstück zu to_dict (unbekannte Felder werden ignoriert)."""
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in data.items() if k in known}
        for key in _DATETIME_FIELDS:
            if data.get(key):
                data[key] = datetime.fromisoformat(data[key])
        data["items"] = [OrderItem(**i) for i in data.get("items", [])]
        return cls(**data)


_DATETIME_FIELDS = ("received", "eta", "finished_at", "eta_start", "eta_end")


def parse_amount(text: str) -> float | None:
    """'€12.00', '-€6.00', '12,00 €', '1.234,50 €' -> float."""
    if not text:
        return None
    match = AMOUNT_RE.search(text.replace("\xa0", " "))
    if not match:
        return None
    raw = match.group(0)
    negative = "-" in raw
    digits = re.sub(r"[^\d.,]", "", raw)
    if "," in digits and "." in digits:
        # das zuletzt stehende Zeichen ist das Dezimaltrennzeichen
        if digits.rfind(",") > digits.rfind("."):
            digits = digits.replace(".", "").replace(",", ".")
        else:
            digits = digits.replace(",", "")
    elif "," in digits:
        digits = digits.replace(",", ".")
    try:
        value = float(digits)
    except ValueError:
        return None
    return -value if negative else value


def _clean(fragment: str) -> str:
    text = TAG_RE.sub(" ", fragment)
    text = htmllib.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _cells(html: str, css_class: str) -> list[tuple[str, str]]:
    """Alle <td> mit der CSS-Klasse css_class: Liste (roher Inhalt, Klassen).

    Es wird nur bis zum nächsten </td> gelesen; die relevanten Zellen der
    Lieferando-Mail enthalten keine verschachtelten Tabellen.
    """
    result = []
    for match in TD_OPEN_RE.finditer(html):
        class_match = CLASS_RE.search(match.group(1))
        if not class_match:
            continue
        classes = class_match.group(1).split()
        if css_class not in classes:
            continue
        end = html.find("</td>", match.end())
        if end == -1:
            continue
        result.append((html[match.end() : end], " ".join(classes)))
    return result


def _html_part(msg: EmailMessage) -> str | None:
    part = msg.get_body(preferencelist=("html",))
    if part is None:
        return None
    try:
        return part.get_content()
    except (LookupError, UnicodeDecodeError):
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


def parse_order_html(
    html: str, *, message_id: str, received: datetime, subject: str
) -> LieferandoOrder | None:
    """HTML einer Bestellbestätigung auswerten. None, wenn es keine ist."""
    tracker = TRACKER_RE.search(html)
    number_cells = _cells(html, "orderdata-ordernumber")
    if not tracker and not number_cells:
        return None

    order = LieferandoOrder(message_id=message_id, received=received, subject=subject)
    order.tracking_token = tracker.group(1) if tracker else None
    if number_cells:
        order.order_number = _clean(number_cells[0][0]) or None

    # Restaurant: eine "restname"-Zelle mit Link (Adresse) und eine ohne (Name)
    for content, _ in _cells(html, "orderdata-restname"):
        text = _clean(content)
        if not text:
            continue
        if "<a" in content.lower():
            order.restaurant_address = order.restaurant_address or text
        else:
            order.restaurant = order.restaurant or text

    for img in IMG_RE.findall(html):
        if "orderdata-restlogo-img" not in img:
            continue
        if src := SRC_RE.search(img):
            order.restaurant_logo = htmllib.unescape(src.group(1))
        if not order.restaurant and (alt := ALT_RE.search(img)):
            order.restaurant = htmllib.unescape(alt.group(1)).strip() or None
        break

    if not order.restaurant and (pre := PREHEADER_RE.search(_clean(html))):
        order.restaurant = pre.group(1).strip()

    if tel := TEL_RE.search(html):
        order.restaurant_phone = re.sub(r"[^\d+]", "", tel.group(1))
    if menu := MENU_RE.search(html):
        order.restaurant_url = menu.group(1)

    # Artikel: Zellen "orderdata-item" kommen als Menge, Name, Preis
    item_cells = [
        (_clean(c), classes) for c, classes in _cells(html, "orderdata-item")
    ]
    idx = 0
    while idx < len(item_cells):
        text, classes = item_cells[idx]
        if "orderdata-item-width" in classes and text.isdigit():
            name = item_cells[idx + 1][0] if idx + 1 < len(item_cells) else ""
            price = None
            step = 2
            if idx + 2 < len(item_cells):
                candidate = item_cells[idx + 2][0]
                if "€" in candidate or re.fullmatch(r"-?[\d.,]+", candidate):
                    price = parse_amount(candidate)
                    step = 3
            if name:
                order.items.append(OrderItem(int(text), name, price))
            idx += step
        else:
            idx += 1

    # Zwischensumme, Gebühren, Gutscheine: Paare aus Label und Betrag
    subtotal = [_clean(c) for c, _ in _cells(html, "orderdata-subtotal")]
    for label, value in zip(subtotal[0::2], subtotal[1::2], strict=False):
        amount = parse_amount(value)
        if label and amount is not None:
            order.charges[label.rstrip(": ").strip()] = amount

    total = [_clean(c) for c, _ in _cells(html, "orderdata-total")]
    if len(total) >= 2:
        order.total = parse_amount(total[1])

    return order


def parse_order_email(raw: bytes) -> LieferandoOrder | None:
    """Komplette RFC822-Mail auswerten."""
    msg = message_from_bytes(raw, policy=policy.default)
    html = _html_part(msg)  # type: ignore[arg-type]
    if not html:
        return None
    try:
        received = parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        received = datetime.now(timezone.utc)
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    message_id = str(msg.get("Message-ID") or "").strip() or f"no-id-{received.timestamp()}"
    return parse_order_html(
        html,
        message_id=message_id,
        received=received,
        subject=str(msg.get("Subject") or ""),
    )
