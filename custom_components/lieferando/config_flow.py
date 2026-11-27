"""Einrichtungsdialog für Lieferando (Live-Konto oder E-Mail)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import LieferandoApi, LieferandoApiError, LieferandoAuthError
from .const import (
    CONF_ACTIVE_MINUTES,
    CONF_FOLDER,
    CONF_IDLE_INTERVAL,
    CONF_LIVE_INTERVAL,
    CONF_LOOKBACK_DAYS,
    CONF_MODE,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL,
    CONF_SENDER,
    DEFAULT_ACTIVE_MINUTES,
    DEFAULT_FOLDER,
    DEFAULT_HOST,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_LIVE_INTERVAL,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SENDER,
    DOMAIN,
    MIN_SCAN_INTERVAL,
    MODE_EMAIL,
    MODE_LIVE,
)
from .imap_client import ImapAuthError, ImapConnectError, ImapFolderError, verify_login

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
TOKEN_SNIPPET = (
    "copy(JSON.parse(localStorage.getItem("
    "'oidc.user:https://auth.lieferando.de:consumer_web_je')).refresh_token)"
)


def _email_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_USERNAME, default=defaults.get(CONF_USERNAME, "")): TextSelector(
                TextSelectorConfig(type=TextSelectorType.EMAIL)
            ),
            vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, DEFAULT_HOST)): str,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): vol.Coerce(int),
            vol.Required(CONF_FOLDER, default=defaults.get(CONF_FOLDER, DEFAULT_FOLDER)): str,
            vol.Required(CONF_SENDER, default=defaults.get(CONF_SENDER, DEFAULT_SENDER)): str,
        }
    )


TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_REFRESH_TOKEN): PASSWORD_SELECTOR})


class LieferandoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config Flow."""

    VERSION = 1

    # ------------------------------------------------------------------ Prüfen
    async def _validate_email(self, data: Mapping[str, Any]) -> str | None:
        try:
            await self.hass.async_add_executor_job(
                verify_login,
                data[CONF_HOST],
                data[CONF_PORT],
                data[CONF_USERNAME],
                data[CONF_PASSWORD],
                data[CONF_FOLDER],
            )
        except ImapAuthError:
            return "invalid_auth"
        except ImapFolderError:
            return "folder_not_found"
        except ImapConnectError:
            return "cannot_connect"
        return None

    async def _validate_token(self, token: str) -> tuple[str | None, LieferandoApi | None]:
        api = LieferandoApi(async_get_clientsession(self.hass), token)
        try:
            await api.async_refresh()
            await api.async_list_orders(1)
        except LieferandoAuthError:
            return "invalid_token", None
        except LieferandoApiError:
            return "cannot_connect", None
        return None, api

    # ------------------------------------------------------------------ Schritte
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Modus wählen."""
        return self.async_show_menu(step_id="user", menu_options=[MODE_LIVE, MODE_EMAIL])

    async def async_step_live(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Lieferando-Konto (Refresh-Token)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            error, api = await self._validate_token(user_input[CONF_REFRESH_TOKEN])
            if error is None and api is not None:
                await self.async_set_unique_id(f"live_{api.consumer_id or 'default'}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Lieferando (Konto)",
                    data={
                        CONF_MODE: MODE_LIVE,
                        # evtl. schon rotiert -> den aktuellen speichern
                        CONF_REFRESH_TOKEN: api.tokens.refresh_token,
                    },
                )
            errors["base"] = error or "unknown"
        return self.async_show_form(
            step_id="live",
            data_schema=TOKEN_SCHEMA,
            description_placeholders={"snippet": TOKEN_SNIPPET},
            errors=errors,
        )

    async def async_step_email(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """E-Mail-Zugang (IMAP)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME].strip().lower())
            self._abort_if_unique_id_configured()
            if (error := await self._validate_email(user_input)) is None:
                return self.async_create_entry(
                    title=f"Lieferando ({user_input[CONF_USERNAME]})",
                    data={CONF_MODE: MODE_EMAIL, **user_input},
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="email",
            data_schema=_email_schema(user_input or {}),
            errors=errors,
        )

    # ------------------------------------------------------------------ Reauth
    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Zugang ungültig geworden."""
        if entry_data.get(CONF_MODE) == MODE_LIVE:
            return await self.async_step_reauth_live()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_live(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Neuen Refresh-Token abfragen."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error, api = await self._validate_token(user_input[CONF_REFRESH_TOKEN])
            if error is None and api is not None:
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, CONF_REFRESH_TOKEN: api.tokens.refresh_token}
                )
            errors["base"] = error or "unknown"
        return self.async_show_form(
            step_id="reauth_live",
            data_schema=TOKEN_SCHEMA,
            description_placeholders={"snippet": TOKEN_SNIPPET},
            errors=errors,
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Neues (App-)Passwort abfragen."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            if (error := await self._validate_email(data)) is None:
                return self.async_update_reload_and_abort(entry, data=data)
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"username": entry.data.get(CONF_USERNAME, "")},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        """Optionen."""
        return LieferandoOptionsFlow()


def _num(minimum: int, maximum: int, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum, max=maximum, step=1, mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


class LieferandoOptionsFlow(OptionsFlow):
    """Abfrageintervalle, Lieferdauer, Erstimport."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optionen anzeigen."""
        if user_input is not None:
            return self.async_create_entry(data={k: int(v) for k, v in user_input.items()})
        opts = self.config_entry.options
        if self.config_entry.data.get(CONF_MODE) == MODE_LIVE:
            schema = {
                vol.Required(
                    CONF_LIVE_INTERVAL, default=opts.get(CONF_LIVE_INTERVAL, DEFAULT_LIVE_INTERVAL)
                ): _num(15, 600, "s"),
                vol.Required(
                    CONF_IDLE_INTERVAL, default=opts.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL)
                ): _num(60, 3600, "s"),
            }
        else:
            schema = {
                vol.Required(
                    CONF_SCAN_INTERVAL, default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                ): _num(MIN_SCAN_INTERVAL, 3600, "s"),
                vol.Required(
                    CONF_ACTIVE_MINUTES,
                    default=opts.get(CONF_ACTIVE_MINUTES, DEFAULT_ACTIVE_MINUTES),
                ): _num(10, 240, "min"),
                vol.Required(
                    CONF_LOOKBACK_DAYS, default=opts.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS)
                ): _num(1, 365, "d"),
            }
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
