"""TLS-terminating relay between an originator and a grid-facing input.

Models an aggregation platform, API gateway or field gateway on the path DSO -> CSMS or EMS -> station. 
It terminates the originator's TLS session and opens its own towards the upstream, so the upstream authenticates the relay, not the originator. 
Two listeners:

    relay_dso   identity gw-1    forwards to the CSMS ingress
    relay_ems   identity fgw-1   forwards to a station's EMS intake (port in the path)

Fault injection (header X-Relay-Fault, test use only):

    tamper_limit       change limit_kw after the originator signed the request
    spoof_originator   replace the originator name in the payload
    strip_signature    remove the security block

Run with:  python -m zt.relay --work <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging

import aiohttp
from aiohttp import web

from .common import HOST, Layout, client_ssl_context, server_ssl_context

LOG = logging.getLogger("zt.relay")


def apply_fault(body: bytes, fault: str | None, argument: str | None) -> bytes:
    if not fault:
        return body
    try:
        envelope = json.loads(body)
    except ValueError:
        return body
    payload = envelope.get("payload") or {}
    if fault == "tamper_limit":
        payload["limit_kw"] = float(argument) if argument else float(payload.get("limit_kw", 0)) * 0.5
    elif fault == "spoof_originator":
        payload["originator"] = argument or "dso-a"
    elif fault == "strip_signature":
        envelope.pop("security", None)
    return json.dumps(envelope).encode("utf-8")


class Relay:
    def __init__(self, layout: Layout, identity: str):
        self.layout = layout
        self.identity = identity
        self.ports = layout.ports()
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None:
            ctx = client_ssl_context(self.layout, self.identity)
            self._session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx, limit=64,
                                                                                keepalive_timeout=60))
        return self._session

    async def _forward(self, request: web.Request, url: str) -> web.Response:
        body = apply_fault(await request.read(), request.headers.get("X-Relay-Fault"),
                           request.headers.get("X-Relay-Fault-Arg"))
        headers = {"Content-Type": "application/json"}
        if "X-ZT-Fault" in request.headers:
            headers["X-ZT-Fault"] = request.headers["X-ZT-Fault"]
        session = await self.session()
        try:
            async with session.post(url, data=body, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=30)) as r:
                return web.Response(body=await r.read(), status=r.status, content_type="application/json")
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            return web.json_response({"error": f"upstream unreachable: {type(exc).__name__}"}, status=502)

    async def to_csms(self, request: web.Request) -> web.Response:
        tail = request.match_info["tail"]
        return await self._forward(request, f"https://{HOST}:{self.ports['csms_ingress']}/{tail}")

    async def to_station(self, request: web.Request) -> web.Response:
        port, tail = int(request.match_info["port"]), request.match_info["tail"]
        if port not in self.ports["ems_intake"].values():
            return web.json_response({"error": "not an EMS intake port"}, status=404)
        return await self._forward(request, f"https://{HOST}:{port}/{tail}")


async def amain(args) -> None:
    layout = Layout(args.work)
    ports = layout.ports()

    dso_relay = Relay(layout, "gw-1")
    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_post("/{tail:.*}", dso_relay.to_csms)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, HOST, ports["relay_dso"], ssl_context=server_ssl_context(layout, "gw-1")).start()

    ems_relay = Relay(layout, "fgw-1")
    app2 = web.Application(client_max_size=4 * 1024 * 1024)
    app2.router.add_post("/station/{port}/{tail:.*}", ems_relay.to_station)
    runner2 = web.AppRunner(app2, access_log=None)
    await runner2.setup()
    await web.TCPSite(runner2, HOST, ports["relay_ems"], ssl_context=server_ssl_context(layout, "fgw-1")).start()

    LOG.info("relay up: DSO side %s, EMS side %s", ports["relay_dso"], ports["relay_ems"])
    await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="TLS-terminating relay with fault injection")
    parser.add_argument("--work", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
