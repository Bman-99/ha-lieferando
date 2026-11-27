"""Integrationstests mit simuliertem Postfach."""

from datetime import timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.lieferando.const import CONF_FOLDER, CONF_SENDER, DOMAIN
from custom_components.lieferando.imap_client import FetchResult, ImapAuthError

HTML = (Path(__file__).parent / "fixtures" / "order_confirmation.html").read_text("utf-8")
DATA = {
    CONF_USERNAME: "leon@example.com",
    CONF_PASSWORD: "app-pass",
    CONF_HOST: "imap.gmail.com",
    CONF_PORT: 993,
    CONF_FOLDER: "INBOX",
    CONF_SENDER: "no-reply@lieferando.de",
}
FETCH = "custom_components.lieferando.coordinator.fetch_messages"


def mail(minutes_ago: int, token: str, number: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Lieferando <no-reply@lieferando.de>"
    msg["Subject"] = "Leon, Bestellung erhalten"
    msg["Date"] = format_datetime(dt_util.utcnow() - timedelta(minutes=minutes_ago))
    msg["Message-ID"] = f"<{token}@lieferando.de>"
    html = HTML.replace("abc123def456ghi789jkl0", token).replace("4F68XX", number)
    msg.set_content("x")
    msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


def result(*msgs: tuple[str, bytes]) -> FetchResult:
    return FetchResult(uidvalidity="1", messages=list(msgs), all_uids=[m[0] for m in msgs])


async def test_config_flow(hass: HomeAssistant) -> None:
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.MENU
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": "email"})
    assert flow["type"] is FlowResultType.FORM
    with patch("custom_components.lieferando.config_flow.verify_login",
               side_effect=ImapAuthError("nope")):
        bad = await hass.config_entries.flow.async_configure(flow["flow_id"], DATA)
    assert bad["errors"] == {"base": "invalid_auth"}
    with patch("custom_components.lieferando.config_flow.verify_login"), \
         patch(FETCH, return_value=result()):
        ok = await hass.config_entries.flow.async_configure(flow["flow_id"], DATA)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert ok["type"] is FlowResultType.CREATE_ENTRY
    assert ok["data"] == {"mode": "email", **DATA}


async def test_order_lifecycle(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, unique_id="leon@example.com")
    entry.add_to_hass(hass)
    placed = async_capture_events(hass, "lieferando_order_placed")
    delivered = async_capture_events(hass, "lieferando_order_delivered")

    # Erstimport: eine alte Bestellung (gestern) -> kein Event, Status geliefert/idle
    with patch(FETCH, return_value=result(("10", mail(60 * 26, "oldtoken", "AAA111")))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "idle"
    assert hass.states.get("binary_sensor.lieferando_order_on_its_way").state == "off"
    assert hass.states.get("sensor.lieferando_order_number").state == "AAA111"
    assert not placed

    # neue Bestellung kommt rein
    with patch(FETCH, return_value=result(("11", mail(3, "newtoken", "4F68XX")))) as f:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert f.call_args.args[7] == {"10"} or "10" in f.call_args.args[7]
    status = hass.states.get("sensor.lieferando_status")
    assert status.state == "ordered"
    assert status.attributes["tracking_url"].endswith("/newtoken")
    assert status.attributes["total"] == 24.79
    assert hass.states.get("binary_sensor.lieferando_order_on_its_way").state == "on"
    assert hass.states.get("sensor.lieferando_restaurant").state == "Testa Pizzeria & Burger's"
    assert hass.states.get("sensor.lieferando_total").state == "24.79"
    assert len(placed) == 1 and placed[0].data["order_number"] == "4F68XX"
    ev = hass.states.get("event.lieferando_order")
    assert ev.attributes["event_type"] == "order_placed"
    assert hass.states.get("sensor.lieferando_orders_this_month").state in ("1", "2")

    # geliefert per Dienst
    with patch(FETCH, return_value=result()):
        await hass.services.async_call(DOMAIN, "mark_delivered", blocking=True)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert hass.states.get("binary_sensor.lieferando_order_on_its_way").state == "off"
    assert len(delivered) == 1
    assert hass.states.get("event.lieferando_order").attributes["event_type"] == "order_delivered"

    # Neustart: Zustand bleibt erhalten, kein doppeltes Event
    with patch(FETCH, return_value=result()):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert len(placed) == 1 and len(delivered) == 1


async def test_auto_delivered(hass: HomeAssistant, freezer) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA, options={"active_minutes": 30})
    entry.add_to_hass(hass)
    delivered = async_capture_events(hass, "lieferando_order_delivered")
    with patch(FETCH, return_value=result()):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    with patch(FETCH, return_value=result(("5", mail(1, "tok", "N1")))):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "ordered"
    freezer.tick(timedelta(minutes=31))
    with patch(FETCH, return_value=result()):
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert len(delivered) == 1


async def test_auth_failure_starts_reauth(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=DATA)
    entry.add_to_hass(hass)
    with patch(FETCH, side_effect=ImapAuthError("bad")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)
