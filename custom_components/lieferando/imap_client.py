"""Schlanker, synchroner IMAP-Abruf (läuft im Executor).

Liest nur (SELECT ... READONLY, BODY.PEEK) – Mails bleiben ungelesen.
"""

from __future__ import annotations

import imaplib
import ssl
from dataclasses import dataclass
from datetime import date

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class ImapAuthError(Exception):
    """Login abgelehnt."""


class ImapConnectError(Exception):
    """Server nicht erreichbar oder Protokollfehler."""


class ImapFolderError(Exception):
    """Ordner existiert nicht."""


@dataclass
class FetchResult:
    """Ergebnis eines Abrufs."""

    uidvalidity: str
    messages: list[tuple[str, bytes]]  # (uid, rohe Mail)
    all_uids: list[str]


def _imap_date(day: date) -> str:
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _connect(host: str, port: int, username: str, password: str) -> imaplib.IMAP4_SSL:
    try:
        client = imaplib.IMAP4_SSL(
            host, port, ssl_context=ssl.create_default_context(), timeout=30
        )
    except (OSError, imaplib.IMAP4.error) as err:
        raise ImapConnectError(str(err)) from err
    try:
        client.login(username, password)
    except imaplib.IMAP4.error as err:
        try:
            client.logout()
        except Exception:  # noqa: BLE001
            pass
        raise ImapAuthError(str(err)) from err
    return client


def _select(client: imaplib.IMAP4_SSL, folder: str) -> str:
    typ, _ = client.select(_quote(folder), readonly=True)
    if typ != "OK":
        raise ImapFolderError(folder)
    uidvalidity = "0"
    typ, data = client.response("UIDVALIDITY")
    if typ == "UIDVALIDITY" and data and data[0]:
        uidvalidity = data[0].decode() if isinstance(data[0], bytes) else str(data[0])
    return uidvalidity


def verify_login(host: str, port: int, username: str, password: str, folder: str) -> None:
    """Zugangsdaten und Ordner prüfen (für den Config Flow)."""
    client = _connect(host, port, username, password)
    try:
        _select(client, folder)
    finally:
        try:
            client.logout()
        except Exception:  # noqa: BLE001
            pass


def fetch_messages(
    host: str,
    port: int,
    username: str,
    password: str,
    folder: str,
    sender: str,
    since: date,
    skip_uids: set[str],
    uidvalidity_known: str | None,
) -> FetchResult:
    """Mails von sender seit since holen, bereits bekannte UIDs überspringen."""
    client = _connect(host, port, username, password)
    try:
        uidvalidity = _select(client, folder)
        if uidvalidity_known and uidvalidity != uidvalidity_known:
            skip_uids = set()  # Postfach wurde neu nummeriert
        try:
            typ, data = client.uid(
                "SEARCH", None, "FROM", _quote(sender), "SINCE", _imap_date(since)
            )
        except imaplib.IMAP4.error as err:
            raise ImapConnectError(str(err)) from err
        if typ != "OK":
            raise ImapConnectError(f"SEARCH fehlgeschlagen: {typ}")
        uids = data[0].decode().split() if data and data[0] else []
        messages: list[tuple[str, bytes]] = []
        for uid in uids:
            if uid in skip_uids:
                continue
            typ, fetched = client.uid("FETCH", uid, "(BODY.PEEK[])")
            if typ != "OK" or not fetched:
                continue
            for part in fetched:
                if isinstance(part, tuple) and len(part) == 2:
                    messages.append((uid, part[1]))
                    break
        return FetchResult(uidvalidity=uidvalidity, messages=messages, all_uids=uids)
    except (OSError, imaplib.IMAP4.abort) as err:
        raise ImapConnectError(str(err)) from err
    finally:
        try:
            client.logout()
        except Exception:  # noqa: BLE001
            pass
