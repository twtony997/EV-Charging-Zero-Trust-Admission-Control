"""Policy Engine and Policy Administrator.

PolicyEngine evaluates the versioned A1 policy and, on a permit, has the PA issue a signed grant. 
It runs behind an mTLS HTTP service (this process) or embedded in the CSMS process; both use the same code.

Run with:  python -m zt.pe_service --work <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections import deque
from typing import Optional

from aiohttp import web

from .common import HOST, JsonlWriter, Layout, perf_ns, read_json, server_ssl_context, transport_peer_cn
from .contract import DENY, Decision, decide, fail
from .grant import RULE_RANGE, RULE_REDUCE_ONLY, issue_grant, issue_preauth
from .pki import load_key
from . import policy_a1

LOG = logging.getLogger("zt.pe")


class PolicyEngine:
    def __init__(self, layout: Layout, policy: Optional[dict] = None, grant_log: str = "pa_grants.jsonl"):
        self.layout = layout
        self.policy = policy if policy is not None else read_json(layout.config / "policy.json")
        self.pa_key = load_key(layout.key("pa"))
        self.timings = deque(maxlen=200_000)
        self.count = 0
        # The PA keeps a record of every grant it issues (used by the fan-out verifier).
        self.grants = JsonlWriter(layout.logs / grant_log)

    def load_policy(self, policy: dict) -> None:
        self.policy = policy

    def decide_a1(self, attrs: dict) -> dict:
        """Evaluate allow_1(x) and issue a grant on permit. Returns {"decision", "grant"}."""
        t0 = perf_ns()
        now = time.time()
        policy = self.policy
        if not policy or "a1" not in policy:
            # Bindings for this pattern are not established.
            term = fail("design", "contract", "DESIGN:not_established", "no A1 policy binding loaded")
            decision = Decision("A1", DENY, [term], None, None)
            grant = None
        else:
            terms, subject = policy_a1.evaluate(policy, attrs, now)
            decision = decide("A1", terms, policy["policy_version"], subject)
            grant = None
            if decision.permitted:
                grant = issue_grant(
                    self.pa_key, decision_id=decision.decision_id, policy_version=policy["policy_version"],
                    subject=subject, request=attrs["request"], membership=attrs["context"]["membership"],
                    now=now, ttl_s=float(policy["a1"]["grant"]["ttl_s"]))
                self.grants.write(grant["body"])
        decision.eval_ns = perf_ns() - t0
        self.timings.append(decision.eval_ns)
        self.count += 1
        return {"decision": decision.as_dict(), "grant": grant}

    def preauths(self, memberships: dict) -> dict:
        """Pre-authorizations for degraded mode: for every (subject, group) with limit-setting
        rights, one per rule (reduce-only for F2, pre-approved range for F2b)."""
        policy = self.policy
        now = time.time()
        degraded = policy["a1"].get("degraded") or {}
        out = []
        for subject, grants in policy["a1"]["subjects"].items():
            for group_id, actions in grants.items():
                membership = memberships.get(group_id)
                if membership and "set_capacity_limit" in actions:
                    # The floor of the range is the floor of the operating envelope, per operating state.
                    states = policy_a1.envelope_states(policy, group_id, "set_capacity_limit")
                    floors = {state: float(env["min_frac"]) for state, env in states.items() if "min_frac" in env}
                    for rule in (RULE_REDUCE_ONLY, RULE_RANGE):
                        out.append(issue_preauth(
                            self.pa_key, policy_version=policy["policy_version"], subject=subject,
                            membership=membership, floor_frac=floors.get("normal", max(floors.values(), default=0.0)),
                            floor_frac_by_state=floors,
                            max_duration_s=float(degraded.get("max_duration_s", 14400)),
                            now=now, ttl_s=float(degraded.get("preauth_ttl_s", 30)), rule=rule,
                            ceiling_frac=float(degraded.get("ceiling_frac", 1.0)),
                            ramp_frac_per_min=degraded.get("ramp_frac_per_min"),
                            ramp_interval_s=float(degraded.get("ramp_interval_s", 60.0))))
        return {
            "policy_version": policy["policy_version"],
            "preauths": out,
            "forwarders": policy["a1"].get("forwarders") or {},
            "freshness": policy["a1"]["freshness"],
        }


# ----------------------------------------------------------------------------- service

class Service:
    def __init__(self, layout: Layout):
        self.engine = PolicyEngine(layout)

    def _peer_ok(self, request: web.Request) -> bool:
        return transport_peer_cn(request.transport) == "csms"

    async def decide(self, request: web.Request) -> web.Response:
        if not self._peer_ok(request):
            return web.json_response({"error": "peer is not an authorized enforcement point"}, status=403)
        attrs = await request.json()
        return web.json_response(self.engine.decide_a1(attrs))

    async def preauth(self, request: web.Request) -> web.Response:
        if not self._peer_ok(request):
            return web.json_response({"error": "peer is not an authorized enforcement point"}, status=403)
        data = await request.json()
        return web.json_response(self.engine.preauths(data.get("memberships") or {}))

    async def admin_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "pe", "count": self.engine.count,
                                  "policy_version": (self.engine.policy or {}).get("policy_version"),
                                  "t_wall": time.time()})

    async def admin_policy(self, request: web.Request) -> web.Response:
        self.engine.load_policy(await request.json())
        return web.json_response({"policy_version": (self.engine.policy or {}).get("policy_version")})

    async def admin_timings(self, request: web.Request) -> web.Response:
        data = list(self.engine.timings)
        if request.query.get("reset") == "1":
            self.engine.timings.clear()
        return web.json_response({"eval_ns": data})


async def amain(args) -> None:
    layout = Layout(args.work)
    ports = layout.ports()
    service = Service(layout)

    app = web.Application(client_max_size=8 * 1024 * 1024)
    app.router.add_post("/v1/decide", service.decide)
    app.router.add_post("/v1/preauth", service.preauth)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, HOST, ports["pe"], ssl_context=server_ssl_context(layout, "pe")).start()

    admin = web.Application(client_max_size=8 * 1024 * 1024)
    admin.router.add_get("/admin/health", service.admin_health)
    admin.router.add_post("/admin/policy", service.admin_policy)
    admin.router.add_get("/admin/timings", service.admin_timings)
    admin_runner = web.AppRunner(admin, access_log=None)
    await admin_runner.setup()
    await web.TCPSite(admin_runner, HOST, ports["pe_admin"]).start()

    LOG.info("PE/PA listening on %s:%s (admin %s)", HOST, ports["pe"], ports["pe_admin"])
    await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Policy Engine / Policy Administrator")
    parser.add_argument("--work", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
