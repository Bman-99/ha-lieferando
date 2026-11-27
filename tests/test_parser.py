"""Tests für den Mail-Parser (laufen ohne Home Assistant)."""

from datetime import datetime, timezone
from email.message import EmailMessage
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "lieferando_parser", ROOT / "custom_components" / "lieferando" / "parser.py"
)
parser = importlib.util.module_from_spec(_spec)
sys.modules["lieferando_parser"] = parser
_spec.loader.exec_module(parser)

HTML = (ROOT / "tests" / "fixtures" / "order_confirmation.html").read_text("utf-8")
RECEIVED = datetime(2026, 11, 22, 15, 1, 5, tzinfo=timezone.utc)


def _order():
    return parser.parse_order_html(
        HTML, message_id="<m1@x>", received=RECEIVED, subject="Leon, Bestellung erhalten"
    )


def test_core_fields():
    order = _order()
    assert order is not None
    assert order.order_number == "4F68XX"
    assert order.tracking_token == "abc123def456ghi789jkl0"
    assert order.tracking_url == "https://www.lieferando.de/foodtracker/abc123def456ghi789jkl0"
    assert order.restaurant == "Testa Pizzeria & Burger's"
    assert order.restaurant_address == "Amselweg, Esslingen am Neckar, 73730"
    assert order.restaurant_phone == "+4917600000000"
    assert order.restaurant_url == "https://www.lieferando.de/de/menu/testa-pizzeria"
    assert order.restaurant_logo.endswith("logo_465x320.png")


def test_items_and_amounts():
    order = _order()
    assert [(i.quantity, i.name, i.price) for i in order.items] == [
        (1, "Pizza Salami", 12.00),
        (2, "Pizzabrot mit Mozzarella - klein 26cm", 17.80),
    ]
    assert order.charges == {"Zwischensumme": 29.80, "Gutschein": -6.00, "Servicegebühr": 0.99}
    assert order.total == 24.79
    assert order.items_summary() == "1× Pizza Salami, 2× Pizzabrot mit Mozzarella - klein 26cm"


def test_roundtrip():
    order = _order()
    again = parser.LieferandoOrder.from_dict(order.to_dict())
    assert again == order
    assert again.uid == "abc123def456ghi789jkl0"


def test_full_email():
    msg = EmailMessage()
    msg["From"] = "Lieferando <no-reply@lieferando.de>"
    msg["Subject"] = "Leon, Bestellung erhalten"
    msg["Date"] = "Sun, 22 Nov 2026 15:01:05 +0000"
    msg["Message-ID"] = "<abc@lieferando.de>"
    msg.set_content("Plaintext-Fallback")
    msg.add_alternative(HTML, subtype="html")
    order = parser.parse_order_email(msg.as_bytes())
    assert order.order_number == "4F68XX"
    assert order.received == RECEIVED
    assert order.message_id == "<abc@lieferando.de>"


def test_newsletter_is_ignored():
    assert (
        parser.parse_order_html(
            "<html><body><td class='x'>6 € Rabatt</td></body></html>",
            message_id="n",
            received=RECEIVED,
            subject="Rabatt",
        )
        is None
    )


def test_amounts():
    assert parser.parse_amount("€12.00") == 12.0
    assert parser.parse_amount("-€6.00") == -6.0
    assert parser.parse_amount("12,50 €") == 12.5
    assert parser.parse_amount("1.234,50 €") == 1234.5
    assert parser.parse_amount("") is None
