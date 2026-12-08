"""nina_proactive.announce and nina_proactive.ask_question: let Home Assistant speak through a Nina Live endpoint.

configuration.yaml:
    nina_proactive:
      url: https://nina-host:8443
      token: !secret nina_proactive_token     # Nina's ~/.config/nina/proactive_token: may only use /api/proactive/
      cert_sha256: "<hex>"                    # pins Nina's self-signed certificate; or verify_ssl: false
      notify: [mobile_app_example_phone]      # optional phone fallback, see fallback.py; a call may pass its own list

Remove the block and this folder to back out. Safety automations must not depend on these actions succeeding.
"""
from __future__ import annotations

import aiohttp
import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import NinaClient
from .fallback import PhoneFallback

DOMAIN = "nina_proactive"
CONFIG_SCHEMA = vol.Schema({DOMAIN: vol.Schema({
    vol.Required("url"): cv.url,
    vol.Required("token"): cv.string,
    vol.Optional("cert_sha256"): vol.Match(r"^[0-9a-fA-F:]{64,95}$"),
    vol.Optional("verify_ssl", default=True): cv.boolean,
    vol.Optional("notify", default=list): vol.All(cv.ensure_list, [cv.string]),
})}, extra=vol.ALLOW_EXTRA)

COMMON = {vol.Optional("id"): cv.string, vol.Optional("test", default=False): cv.boolean,
          vol.Optional("notify"): vol.All(cv.ensure_list, [cv.string])}
ANNOUNCE_SCHEMA = vol.Schema({
    **COMMON,
    vol.Required("message"): cv.string,
    vol.Optional("target", default="all"): cv.string,
    vol.Optional("priority", default="routine"): vol.In(["informational", "routine", "high", "critical"]),
    vol.Optional("expires_s", default=300): vol.All(vol.Coerce(float), vol.Range(min=1, max=3600)),
})
ASK_SCHEMA = vol.Schema({
    **COMMON,
    vol.Required("question"): cv.string,
    vol.Required("answers"): vol.All([vol.Schema({
        vol.Required("id"): vol.Any(bool, str),               # unquoted yes/no arrive as booleans
        vol.Required("sentences"): [vol.Any(bool, str)],
        vol.Optional("reply"): cv.string,
    })], vol.Length(min=1, max=10)),
    vol.Optional("target", default="any"): cv.string,
    vol.Optional("timeout", default=15): vol.All(vol.Coerce(float), vol.Range(min=1, max=60)),
    vol.Optional("priority", default="routine"): vol.In(["routine", "high", "critical"]),
})


async def async_setup(hass: HomeAssistant, config) -> bool:
    conf = config.get(DOMAIN)
    if not conf:
        return True
    if conf.get("cert_sha256"):
        ssl = aiohttp.Fingerprint(bytes.fromhex(conf["cert_sha256"].replace(":", "")))
    else:
        ssl = conf["verify_ssl"]
    client = NinaClient(async_get_clientsession(hass), conf["url"], conf["token"], ssl)

    async def push(service, message):
        await hass.services.async_call("notify", service, message, blocking=True)

    phones = PhoneFallback(push, conf["notify"])

    async def announce(call: ServiceCall):
        reply = await phones.deliver("announce", call.data, client.announce)
        return reply if call.return_response else None

    async def ask_question(call: ServiceCall):
        reply = await phones.deliver("ask", call.data, client.ask)
        return reply if call.return_response else None

    hass.services.async_register(DOMAIN, "announce", announce, schema=ANNOUNCE_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "ask_question", ask_question, schema=ASK_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    return True
