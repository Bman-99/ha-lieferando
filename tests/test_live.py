"""Tests für den Live-Modus (Lieferando-API, simuliert)."""

from datetime import timedelta
import re

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.lieferando.api import TOKEN_URL, courier_location, order_from_api
from custom_components.lieferando.const import DOMAIN

API = "https://rest.api.eu-central-1.production.jet-external.com"


def iso(delta_min: float) -> str:
    return (dt_util.utcnow() + timedelta(minutes=delta_min)).isoformat().replace("+00:00", "Z")


def api_order(oid: str, friendly: str, *, active: bool, value: str, created: float,
              finished: float | None = None) -> dict:
    return {
        "id": oid,
        "friendlyId": friendly,
        "tenant": "de",
        "timestamp": iso(0),
        "information": {"createdAt": iso(created), "serviceType": "Delivery", "isForDelivery": True},
        "restaurant": {
            "displayName": "Testa Pizzeria",
            "contactNumber": "+4971100000",
            "seoName": "testa-pizzeria",
            "postalAddress": {"addressLines": ["Musterweg 1"], "postalCode": "70329", "city": "Stuttgart"},
            "images": {"thumbnail": {"uri": "https://static.example/logo.png"}},
        },
        "basket": {
            "total": 20.9,
            "summary": {"items": [
                {"name": "Pizza Salami", "quantity": 1, "price": 12.0},
                {"name": "Pizzabrot", "quantity": 1, "price": 8.9},
            ]},
        },
        "payment": {
            "totals": {"subtotal": 20.9, "fees": 0.99, "vouchers": 6.0, "totalPaid": 15.89},
            "payments": [{"displayName": "Apple Pay", "paymentMethod": "ApplePay"}],
        },
        "status": {
            "value": value,
            "isActive": active,
            "isDelayed": False,
            "currentDueDate": iso(25),
            "estimatedCompletion": {"start": iso(20), "end": iso(40)},
            "history": [{"value": "AwaitingPayment", "timestamp": iso(-3)}, {"value": value, "timestamp": iso(-1)}],
            "finishedAt": iso(finished) if finished is not None else None,
        },
    }


def tracking(primary: str, sub: str, status: str, active: bool, eta_min: float) -> dict:
    return {
        "annotations": {
            "primaryStatus": {"displayText": primary},
            "subStatus": {"displayText": sub},
            "eta": {"displayText": "18:45 – 18:55"},
            "progressStep": {"currentStep": 2, "numberOfSteps": 3},
        },
        "fulfillment": {"courier": {"isTrackable": True}, "type": "delivery"},
        "tracking": {"etaUtc": iso(eta_min), "isActive": active, "status": status},
    }


def mock_token(aioclient_mock: AiohttpClientMocker, rt: str = "rt-2") -> None:
    aioclient_mock.post(TOKEN_URL, json={
        "access_token": "at", "expires_in": 3600, "refresh_token": rt, "token_type": "Bearer"})


def test_mapping() -> None:
    order = order_from_api(
        api_order("tok1", "4F68XX", active=True, value="Accepted", created=-5),
        tracking("Wird zubereitet", "Das Restaurant bereitet dein Essen zu", "Preparing", True, 30),
    )
    assert order.order_number == "4F68XX"
    assert order.tracking_url.endswith("/foodtracker/tok1")
    assert order.restaurant == "Testa Pizzeria"
    assert order.restaurant_url == "https://www.lieferando.de/de/menu/testa-pizzeria"
    assert order.total == 15.89
    assert order.charges["Gutscheine"] == -6.0
    assert order.items_summary() == "1× Pizza Salami, 1× Pizzabrot"
    assert order.status_text == "Wird zubereitet" and order.status_raw == "Preparing"
    assert order.is_active and order.eta is not None
    assert order.payment_method == "Apple Pay"
    assert order.eta_start < order.eta_end
    assert (order.progress_step, order.progress_steps) == (2, 3)
    assert [h["status"] for h in order.status_history] == ["AwaitingPayment", "Accepted"]


def test_courier_location() -> None:
    route = {"restaurant": {"location": {"latitude": 1.0, "longitude": 2.0}},
             "courier": {"location": {"latitude": 48.77, "longitude": 9.18}}}
    assert courier_location(route) == (48.77, 9.18)
    assert courier_location({"restaurant": {"latitude": 1, "longitude": 2}}) is None
    assert courier_location(None) is None


async def test_live_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    mock_token(aioclient_mock, rt="rotated")
    aioclient_mock.get(re.compile(f"{API}/consumer/me/orders/de.*"), json={"consumerId": "c42", "orders": []})
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": "live"})
    assert flow["step_id"] == "live"
    res = await hass.config_entries.flow.async_configure(flow["flow_id"], {"refresh_token": "rt-1"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert res["data"] == {"mode": "live", "refresh_token": "rotated"}
    assert res["result"].unique_id == "live_c42"


async def test_live_flow_invalid_token(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(TOKEN_URL, status=400, json={"error": "invalid_grant"})
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": "live"})
    res = await hass.config_entries.flow.async_configure(flow["flow_id"], {"refresh_token": "bad"})
    assert res["errors"] == {"base": "invalid_token"}


async def test_live_lifecycle(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"mode": "live", "refresh_token": "rt-1"})
    entry.add_to_hass(hass)
    placed = async_capture_events(hass, "lieferando_order_placed")
    changed = async_capture_events(hass, "lieferando_status_changed")
    delivered = async_capture_events(hass, "lieferando_order_delivered")
    old = api_order("old1", "AAA111", active=False, value="Completed", created=-3000, finished=-2950)

    def set_api(list_orders, details=None, tracks=None, route=None):
        aioclient_mock.clear_requests()
        mock_token(aioclient_mock)
        for oid, body in (details or {}).items():
            aioclient_mock.get(f"{API}/consumer/me/orders/de/{oid}/tracking", json=tracks[oid])
            aioclient_mock.get(f"{API}/consumer/me/orders/de/{oid}", json=body)
            aioclient_mock.get(f"{API}/consumer/me/orders/{oid}/route",
                               json=route, status=200 if route else 404)
        aioclient_mock.get(f"{API}/consumer/me/orders/de", json={"consumerId": "c42", "orders": list_orders})

    # Start: nur alte Bestellung
    set_api([old])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "idle"
    assert hass.states.get("sensor.lieferando_order_number").state == "AAA111"
    assert entry.data["refresh_token"] == "rt-2"  # rotierter Token gespeichert
    assert entry.state is config_entries.ConfigEntryState.LOADED  # kein Reload-Loop

    # neue Bestellung, wird zubereitet
    new = api_order("new1", "4F68XX", active=True, value="Accepted", created=-2)
    set_api([new, old], {"new1": new},
            {"new1": tracking("Wird zubereitet", "Restaurant kocht", "Preparing", True, 30)})
    freezer.tick(timedelta(seconds=301))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    st = hass.states.get("sensor.lieferando_status")
    assert st.state == "ordered"
    assert st.attributes["status_text"] == "Wird zubereitet"
    assert hass.states.get("sensor.lieferando_live_status").state == "Wird zubereitet"
    assert hass.states.get("sensor.lieferando_arrival").state not in ("unknown", "unavailable")
    assert hass.states.get("binary_sensor.lieferando_order_on_its_way").state == "on"
    assert len(placed) == 1 and placed[0].data["order_number"] == "4F68XX"

    # Fahrer unterwegs, mit Position -> status_changed, Tracker
    route = {"courier": {"location": {"latitude": 48.77, "longitude": 9.18}}}
    set_api([new, old], {"new1": new},
            {"new1": tracking("Unterwegs", "Dein Essen ist auf dem Weg", "OnItsWay", True, 10)}, route)
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_live_status").state == "Unterwegs"
    assert len(changed) == 1 and changed[0].data["status_text"] == "Unterwegs"
    tracker = hass.states.get("device_tracker.lieferando_courier")
    assert tracker.attributes["latitude"] == 48.77

    # geliefert
    done = api_order("new1", "4F68XX", active=False, value="Completed", created=-2, finished=0)
    set_api([done, old], {"new1": done},
            {"new1": tracking("Bestellung geliefert", "Danke", "Completed", False, 0)})
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert hass.states.get("binary_sensor.lieferando_order_on_its_way").state == "off"
    assert len(delivered) == 1
    assert len(placed) == 1


async def test_live_auth_failure(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.post(TOKEN_URL, status=400, json={"error": "invalid_grant"})
    entry = MockConfigEntry(domain=DOMAIN, data={"mode": "live", "refresh_token": "dead"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" and f["step_id"] == "reauth_live" for f in flows)


async def test_prepare_reorder(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={"mode": "live", "refresh_token": "rt-1"})
    entry.add_to_hass(hass)
    old = api_order("old1", "AAA111", active=False, value="Completed", created=-3000, finished=-2950)
    mock_token(aioclient_mock)
    aioclient_mock.get(f"{API}/consumer/me/orders/de", json={"consumerId": "c42", "orders": [old]})
    aioclient_mock.post(f"{API}/consumer/me/orders/de/old1/newbasket", status=201, json={
        "basketId": "b" * 25, "menuId": "m", "restaurantId": "r", "restaurantSeoName": "testa-pizzeria",
        "serviceType": "Delivery", "tenant": "de", "basketState": "full", "unavailableProductIds": []})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    prepared = async_capture_events(hass, "lieferando_reorder_prepared")
    resp = await hass.services.async_call(DOMAIN, "prepare_reorder", {}, blocking=True, return_response=True)
    assert resp["basket_state"] == "full"
    assert resp["menu_url"] == "https://www.lieferando.de/speisekarte/testa-pizzeria"
    assert resp["reorder_url"].endswith("/foodtracker/old1")
    assert resp["basket_url"] == "https://www.lieferando.de/speisekarte/testa-pizzeria?basket=" + "b" * 25 + "#cart"
    assert resp["source_order_number"] == "AAA111"
    assert len(prepared) == 1
    post = [c for c in aioclient_mock.mock_calls if c[0] == "POST" and "newbasket" in str(c[1])][0]
    assert post[3]["Accept-Tenant"] == "de"


async def test_manual_delivered_live(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, freezer) -> None:
    """Restaurant-Fahrer: App bleibt auf OnItsWay -> manuell geliefert, Event genau einmal."""
    entry = MockConfigEntry(domain=DOMAIN, data={"mode": "live", "refresh_token": "rt-1"})
    entry.add_to_hass(hass)
    delivered = async_capture_events(hass, "lieferando_order_delivered")

    def set_api(order, track):
        aioclient_mock.clear_requests()
        mock_token(aioclient_mock)
        aioclient_mock.get(f"{API}/consumer/me/orders/de/o1/tracking", json=track)
        aioclient_mock.get(f"{API}/consumer/me/orders/de/o1", json=order)
        aioclient_mock.get(f"{API}/consumer/me/orders/o1/route", status=404, json={})
        aioclient_mock.get(f"{API}/consumer/me/orders/de", json={"consumerId": "c", "orders": [order]})

    way = api_order("o1", "HDJ3KT", active=True, value="OnItsWay", created=-30)
    set_api(way, tracking("Bestellung wird geliefert", "Fahrer unterwegs", "OnItsWay", True, 5))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "ordered"

    await hass.services.async_call(DOMAIN, "mark_delivered", {}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert len(delivered) == 1

    # bleibt aktiv in der API -> Status bleibt "geliefert", kein neues Event
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"

    # später meldet Lieferando Completed -> kein zweites Event
    done = api_order("o1", "HDJ3KT", active=False, value="Completed", created=-30, finished=0)
    set_api(done, tracking("Bestellung geliefert", "Danke", "Completed", False, 0))
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.lieferando_status").state == "delivered"
    assert len(delivered) == 1
