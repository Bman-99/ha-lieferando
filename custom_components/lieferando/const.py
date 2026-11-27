"""Konstanten der Lieferando-Integration."""

from __future__ import annotations

DOMAIN = "lieferando"

CONF_FOLDER = "folder"
CONF_SENDER = "sender"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ACTIVE_MINUTES = "active_minutes"
CONF_LOOKBACK_DAYS = "lookback_days"

DEFAULT_HOST = "imap.gmail.com"
DEFAULT_PORT = 993
DEFAULT_FOLDER = "INBOX"
DEFAULT_SENDER = "no-reply@lieferando.de"
DEFAULT_SCAN_INTERVAL = 60  # Sekunden
DEFAULT_ACTIVE_MINUTES = 75  # so lange gilt eine Bestellung als "unterwegs"
DEFAULT_LOOKBACK_DAYS = 31  # Erstimport für Verlauf und Monatsstatistik

MIN_SCAN_INTERVAL = 30
POLL_LOOKBACK_DAYS = 2  # bei normalen Abfragen nur die letzten Tage durchsuchen
MAX_STORED_ORDERS = 200
MAX_SEEN_UIDS = 1000
DELIVERED_DISPLAY_HOURS = 12  # so lange zeigt der Status nach Lieferung "geliefert"

STORAGE_VERSION = 1

STATUS_IDLE = "idle"
STATUS_ORDERED = "ordered"
STATUS_DELIVERED = "delivered"
STATUSES = [STATUS_IDLE, STATUS_ORDERED, STATUS_DELIVERED, "cancelled"]

EVENT_ORDER_PLACED = "order_placed"
EVENT_ORDER_DELIVERED = "order_delivered"
BUS_EVENT_PREFIX = "lieferando_"

SERVICE_MARK_DELIVERED = "mark_delivered"

TRACKER_URL = "https://www.lieferando.de/foodtracker/{token}"

# Live-Modus (Lieferando-Konto)
CONF_MODE = "mode"
MODE_EMAIL = "email"
MODE_LIVE = "live"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_LIVE_INTERVAL = "live_interval"
CONF_IDLE_INTERVAL = "idle_interval"
DEFAULT_LIVE_INTERVAL = 30  # Sekunden, während eine Bestellung läuft
DEFAULT_IDLE_INTERVAL = 300  # Sekunden, ohne aktive Bestellung
LIST_REFRESH_MINUTES = 5

STATUS_CANCELLED = "cancelled"
EVENT_STATUS_CHANGED = "status_changed"
EVENT_ORDER_CANCELLED = "order_cancelled"

SERVICE_PREPARE_REORDER = "prepare_reorder"
EVENT_REORDER_PREPARED = "reorder_prepared"
MENU_URL = "https://www.lieferando.de/speisekarte/{seo}"
