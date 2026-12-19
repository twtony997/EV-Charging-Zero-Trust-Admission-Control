"""Scenario definitions S0-S4. Each entry is (group, Scenario, number of seeds)."""
from __future__ import annotations

from .sim import Scenario, T_END, day1

ALL = [0, 1, 2, 3, 4]            # hub indices; buses 8, 14, 22, 25, 30
K_SETS = [[1], [1, 4], [0, 1, 4], [0, 1, 3, 4], ALL]
X2 = {"ev.energy_scale": 2.0}


def build(cfg: dict) -> list:
    n, ns = int(cfg["sim"]["seeds"]), int(cfg["sim"]["seeds_sweep"])
    out: list = []

    def add(group, sc, seeds=n):
        out.append((group, sc, seeds))

    #  S0 base operation
    add("S0", Scenario("base_peak", record=True, window=(day1(12.0), T_END), tag={"energy": 1}))
    add("S0", Scenario("base_peak_x2", window=(day1(12.0), T_END), overrides=X2, tag={"energy": 2}), ns)
    add("S0", Scenario("base_peak_dyn", record=True, hold=False, window=(day1(12.0), T_END),
                       tag={"energy": 1, "limit": "5min"}), ns)

    #  S1 unauthorized command
    ta = day1(cfg["s1"]["attack_time_h"])
    per = float(cfg["s1"]["persist_s"])

    def s1(name, path, hubs, t=ta, persist=per, gate=False, seeds=n, record=False, ov=None, hold=True, **tag):
        att = [dict(t=t, until=t + persist, hubs=hubs, path=path, kind="raise", actor="out_of_scope")]
        add("S1", Scenario(name, gate=gate, attacks=att, window=(t - 600.0, t + persist + 7200.0),
                           record=record, overrides=ov or {}, hold=hold,
                           tag={"path": path, "k": len(hubs), "t_h": (t - day1(0)) / 3600.0,
                                "persist_min": persist / 60.0, "gate": int(gate), **tag}))

    tl = day1(cfg["s1"]["attack_time_late_h"])
    T400 = {"ev.trafo_kva": 400.0, "ev.trafo_std": "0.4 MVA 10/0.4 kV", "ev.site_limit_kw": 360.0}
    for t, lab in ((ta, "peak"), (tl, "late")):
        s1(f"s1_gate_{lab}", "both", ALL, t=t, gate=True, record=True, set="path", when=lab, energy=1)
        for path in ("A1", "A2", "both"):
            s1(f"s1_{path}_{lab}", path, ALL, t=t, record=True, set="path", when=lab, energy=1)
            s1(f"s1_{path}_{lab}_x2", path, ALL, t=t, seeds=ns, ov=X2, set="path_x2", when=lab, energy=2)
            s1(f"s1_{path}_{lab}_t400", path, ALL, t=t, seeds=ns, ov=T400, set="trafo400", when=lab, energy=1)
    ta = tl      # the remaining S1 sweeps use the late-evening time
    for hubs in K_SETS[:-1]:
        s1(f"s1_both_k{len(hubs)}", "both", hubs, seeds=ns, set="k", energy=1)
    for path in ("A1", "A2", "both"):
        s1(f"s1_{path}_dyn", path, ALL, t=day1(17.5), seeds=ns, hold=False, set="5min_limit", energy=1)
    s1("s1_gate_dyn", "both", ALL, t=day1(17.5), gate=True, seeds=ns, hold=False, set="5min_limit", energy=1)
    for h in (17.0, 18.0, 19.0, 20.5, 21.5, 22.5):
        for path in ("A1", "both"):
            s1(f"s1_{path}_t{h:g}", path, ALL, t=day1(h), seeds=ns, set="time", energy=1)
    for p in (900.0, 1800.0, 7200.0):
        s1(f"s1_both_p{int(p / 60)}", "both", ALL, persist=p, seeds=ns, set="persist", energy=1)
    s1("s1_both_rating300", "both", ALL, seeds=ns, set="rating", energy=1, rating="uniform300")

    #  S2 authorization delay
    named = ["ideal", "nominal", "burst1000", "burst1000_total", "timeout30"]
    cal = ["cal_session", "cal_session_burst", "cal_cmd_grant", "cal_cmd_percmd", "cal_timeout30"]
    for d in cal + named:
        add("S2a", Scenario(f"s2a_{d}", delay=d, window=(day1(15.0), day1(23.0)),
                            tag={"delay": d, "set": "calibrated" if d in cal else "named"}))
    for d in (1.0, 5.0, 30.0, 60.0, 120.0, 300.0, 600.0, 900.0, 1800.0, 3600.0):
        add("S2a", Scenario(f"s2a_c{d:g}", delay=d, window=(day1(15.0), day1(23.0)),
                            tag={"delay": d, "set": "sweep"}), ns)
    tc = day1(cfg["contingency"]["time_h"])
    wc = (tc - 1800.0, tc + 4.5 * 3600.0)
    for d in cal + named:
        add("S2b", Scenario(f"s2b_{d}", delay=d, contingency_t=tc, window=wc, record=d == "cal_session",
                            unmet=(tc, T_END, 0), tag={"delay": d, "set": "calibrated" if d in cal else "named"}))
    for d in (0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 180.0, 240.0, 300.0, 600.0, 900.0, 1800.0, 3600.0):
        add("S2b", Scenario(f"s2b_c{d:g}", delay=d, contingency_t=tc, window=wc, unmet=(tc, T_END, 0),
                            tag={"delay": d, "set": "sweep"}), ns)

    #  S3 loss of security service
    lead = float(cfg["contingency"]["outage_lead_s"])
    t_att = tc + float(cfg["contingency"]["attack_delay_s"])
    for e, ov in ((1, None), (2, X2)):
        sfx = "" if e == 1 else "_x2"
        for T in (5, 15, 30, 60, 120):
            if e == 2 and T != 60:
                continue
            o = (tc - lead, tc - lead + T * 60.0)
            for pol in ("F1", "F2", "F2b", "F3"):
                seeds = n if T == 60 and e == 1 else ns
                add("S3", Scenario(f"s3_{pol}_T{T}{sfx}", contingency_t=tc, outage=o, policy=pol, window=wc,
                                   unmet=(tc, T_END, 0), record=(T == 60 and e == 1), overrides=ov or {},
                                   tag={"policy": pol, "T_min": T, "attack": "none", "energy": e}), seeds)
                if T >= 30:
                    for actor in ("out_of_scope", "compromised"):
                        att = [dict(t=t_att, until=o[1], hubs=ALL, path="A1", kind="raise", actor=actor)]
                        add("S3", Scenario(f"s3_{pol}_T{T}_{actor}{sfx}", contingency_t=tc, outage=o, policy=pol,
                                           attacks=att, window=wc, unmet=(tc, T_END, 0), overrides=ov or {},
                                           record=(T == 60 and e == 1 and actor == "compromised"),
                                           tag={"policy": pol, "T_min": T, "attack": actor, "energy": e}), seeds)

    #  S4 PV-following charging
    w4 = (day1(5.0), day1(21.0))
    u4 = (day1(5.0), day1(24.0), 1)
    o0 = day1(cfg["s4"]["outage_start_h"])
    for e, ov in ((1, None), (2, X2)):
        sfx = "" if e == 1 else "_x2"
        k4 = dict(day="pv", window=w4, unmet=u4, overrides=ov or {}, hold=False)
        seeds = n if e == 1 else ns
        add("S4", Scenario("s4_uncoordinated" + sfx, mode="envelope", record=e == 1, **k4,
                           tag={"case": "uncoordinated", "energy": e}), seeds)
        for d in ("cal_session", "cal_session_burst", "cal_cmd_grant", "cal_cmd_percmd", "cal_timeout30",
                  "ideal", "nominal", "burst1000", "timeout30", 300.0, 900.0):
            if e == 2 and d != "cal_session":
                continue
            add("S4", Scenario(f"s4_follow_{d}{sfx}", mode="follow", delay=d, record=(d == "cal_session" and e == 1),
                               **k4, tag={"case": "follow", "delay": d, "energy": e}), seeds)
        if e == 1:
            for q in (0.05, 0.1, 0.2, 0.5):
                add("S4", Scenario(f"s4_deny{q:g}", mode="follow", deny_prob=q, **k4,
                                   tag={"case": "deny", "deny_prob": q, "energy": e}), ns)
        for T in (30, 60, 120):
            if e == 2 and T != 120:
                continue
            o = (o0, o0 + T * 60.0)
            for pol in ("F1", "F2", "F2b", "F3"):
                add("S4", Scenario(f"s4_{pol}_T{T}{sfx}", mode="follow", outage=o, policy=pol,
                                   record=(T == 120 and e == 1), **k4,
                                   tag={"case": "outage", "policy": pol, "T_min": T, "energy": e}),
                    n if (T == 120 and e == 1) else ns)
        if e == 1:
            o = (o0, o0 + 120 * 60.0)
            att = [dict(t=o0 + float(cfg["s4"]["abuse_delay_s"]), until=o[1], hubs=ALL, path="A1",
                        kind="curtail", actor="compromised")]
            for pol in ("F1", "F2", "F2b", "F3"):
                add("S4", Scenario(f"s4_{pol}_T120_abuse", mode="follow", outage=o, policy=pol, attacks=att, **k4,
                                   tag={"case": "abuse", "policy": pol, "T_min": 120, "energy": e}))

    # 400 kVA hub transformers (site limit 360 kW) and the plain 5-minute DSO limit (result rows *_orig).

    T400 = {"ev.trafo_kva": 400.0, "ev.trafo_std": "0.4 MVA 10/0.4 kV", "ev.site_limit_kw": 360.0}
    og = dict(hold=False, overrides=T400)
    add("ORIG", Scenario("base_peak_orig", window=(day1(12.0), T_END), tag={"ref": "base_peak"}, **og), ns)
    for t, lab in ((day1(cfg["s1"]["attack_time_h"]), "peak"), (day1(cfg["s1"]["attack_time_late_h"]), "late")):
        for path, gate in (("both", True), ("A1", False), ("A2", False), ("both", False)):
            name = f"s1_gate_{lab}" if gate else f"s1_{path}_{lab}"
            att = [dict(t=t, until=t + per, hubs=ALL, path=path, kind="raise", actor="out_of_scope")]
            add("ORIG", Scenario(name + "_orig", gate=gate, attacks=att, window=(t - 600.0, t + per + 7200.0),
                                 tag={"ref": name}, **og))
    tco = day1(cfg["contingency"]["time_orig_h"])
    wco = (tco - 1800.0, tco + 4.5 * 3600.0)
    for d in ("ideal", "cal_session", "cal_session_burst", "cal_timeout30"):
        add("ORIG", Scenario(f"s2b_{d}_orig", contingency_t=tco, window=wco, unmet=(tco, T_END, 0),
                             tag={"ref": f"s2b_{d}"}, **{**og, "delay": d}))
    o = (tco - lead, tco - lead + 3600.0)
    for pol in ("F1", "F2", "F2b", "F3"):
        add("ORIG", Scenario(f"s3_{pol}_T60_orig", contingency_t=tco, outage=o, policy=pol, window=wco,
                             unmet=(tco, T_END, 0), tag={"ref": f"s3_{pol}_T60"}, **og))
        att = [dict(t=tco + float(cfg["contingency"]["attack_delay_s"]), until=o[1], hubs=ALL, path="A1",
                    kind="raise", actor="compromised")]
        add("ORIG", Scenario(f"s3_{pol}_T60_compromised_orig", contingency_t=tco, outage=o, policy=pol, attacks=att,
                             window=wco, unmet=(tco, T_END, 0), tag={"ref": f"s3_{pol}_T60_compromised"}, **og))
    k4o = dict(day="pv", window=w4, unmet=u4, hold=False, overrides=T400)
    add("ORIG", Scenario("s4_uncoordinated_orig", mode="envelope", tag={"ref": "s4_uncoordinated"}, **k4o))
    add("ORIG", Scenario("s4_follow_cal_session_orig", mode="follow", delay="cal_session",
                         tag={"ref": "s4_follow_cal_session"}, **k4o))
    o = (o0, o0 + 120 * 60.0)
    for pol in ("F1", "F2", "F2b", "F3"):
        add("ORIG", Scenario(f"s4_{pol}_T120_orig", mode="follow", outage=o, policy=pol,
                             tag={"ref": f"s4_{pol}_T120"}, **k4o))
    #  EXEC: execution rules under unconditional admission
    #  The rules of the degraded mode added one after another to unconditional admission (Supplement S7.9).
    o_main = (tc - lead, tc - lead + 3600.0)
    conds = (("", dict(contingency_t=tc, outage=o_main, window=wc, unmet=(tc, T_END, 0)), tc),
             ("_orig", dict(contingency_t=tco, outage=(tco - lead, tco - lead + 3600.0), window=wco,
                            unmet=(tco, T_END, 0), **og), tco))
    steps = (("same", dict(priority="same")),
             ("same_ramp", dict(priority="same", ramp=True)),
             ("same_ramp_expiry", dict(priority="same", ramp=True, expiry=True)))
    for sfx, kw, t0 in conds:
        att = [dict(t=t0 + float(cfg["contingency"]["attack_delay_s"]), until=kw["outage"][1], hubs=ALL, path="A1",
                    kind="raise", actor="compromised")]
        for lab, x in steps:
            add("EXEC", Scenario(f"s3_F3_T60_compromised_{lab}{sfx}", policy="F3", attacks=att, **kw, **x,
                                 tag={"policy": "F3", "attack": "compromised", "rules": lab}))
        for lab, x in steps[1:]:
            add("EXEC", Scenario(f"s3_F3_T60_{lab[5:]}{sfx}", policy="F3", **kw, **x,
                                 tag={"policy": "F3", "attack": "none", "rules": lab}))

    # LEFT: validity left when the service fails
    for sfx, kw, t0 in conds:
        for pol in ("F2b", "F2"):
            for left in (0, 2, 5, 6, 7, 8, 9, 10, 15, 20, 25):
                add("LEFT", Scenario(f"s3_{pol}_T60_left{left}{sfx}", policy=pol, preauth_left_s=left * 60.0, **kw,
                                     tag={"policy": pol, "attack": "none", "left_min": left}))

    # CEIL: upper bound of the pre-approved range
    for sfx, kw, t0 in conds:
        att = [dict(t=t0 + float(cfg["contingency"]["attack_delay_s"]), until=kw["outage"][1], hubs=ALL, path="A1",
                    kind="raise", actor="compromised")]
        for c in ("frozen", "site"):
            add("CEIL", Scenario(f"s3_F2b_T60_ceil_{c}{sfx}", policy="F2b", ceiling=c, **kw,
                                 tag={"policy": "F2b", "attack": "none", "ceiling": c}))
            add("CEIL", Scenario(f"s3_F2b_T60_compromised_ceil_{c}{sfx}", policy="F2b", ceiling=c, attacks=att, **kw,
                                 tag={"policy": "F2b", "attack": "compromised", "ceiling": c}))
    o = (o0, o0 + 120 * 60.0)
    k4 = dict(day="pv", window=w4, unmet=u4, hold=False)
    att = [dict(t=o0 + float(cfg["s4"]["abuse_delay_s"]), until=o[1], hubs=ALL, path="A1",
                kind="curtail", actor="compromised")]
    for c in ("frozen", "site"):
        add("CEIL", Scenario(f"s4_F2b_T120_ceil_{c}", mode="follow", outage=o, policy="F2b", ceiling=c, **k4,
                             tag={"case": "outage", "policy": "F2b", "ceiling": c}))
        add("CEIL", Scenario(f"s4_F2b_T120_abuse_ceil_{c}", mode="follow", outage=o, policy="F2b", ceiling=c,
                             attacks=att, **k4, tag={"case": "abuse", "policy": "F2b", "ceiling": c}))
        add("CEIL", Scenario(f"s4_F2b_T120_ceil_{c}_orig", mode="follow", outage=o, policy="F2b", ceiling=c, **k4o,
                             tag={"case": "outage", "policy": "F2b", "ceiling": c}))
    # The zero-limit request of S4 under F3 with the same execution rules (group EXEC).
    for lab, x in steps:
        add("EXEC", Scenario(f"s4_F3_T120_abuse_{lab}", mode="follow", outage=o, policy="F3", attacks=att, **k4, **x,
                             tag={"case": "abuse", "policy": "F3", "rules": lab}))

    # SENS: rate step and validity period of the degraded mode
    # S3 (T = 60 min, both conditions) and S4 (T = 120 min, main condition) in the degraded mode (Supplement S7.10):
    # the rate step from 5 to 100 % of the site limit per minute and without a rate limit at a validity period of 30 min, 
    # and the validity period at a step of 20 %. 
    # Without a request and with the request of S3 (_compromised) or S4 (_abuse); 
    # _late sends it one update interval before the pre-authorization expires, so no later command replaces it.

    sens = [(r, 30) for r in (5, 10, 20, 50, 100, None)] + [(20, v) for v in (10, 15, 20, 25, 45, 60)]
    late_s = float(cfg["degraded"]["validity_s"]) - lead - float(cfg["sim"]["control_interval_s"])

    def sens_kw(r, v, base=None):
        ov = {**(base or {}), "degraded.validity_s": v * 60.0}
        if r is not None:
            ov["degraded.ramp_frac_per_min"] = r / 100.0
        return dict(policy="F2b", ramp=None if r is not None else False, overrides=ov)

    for sfx, kw, t0 in conds:
        kw0 = {k: v for k, v in kw.items() if k != "overrides"}
        for r, v in sens:
            lab = f"sens_r{'none' if r is None else r}_v{v}"
            tag = {"policy": "F2b", "rate_pct": "none" if r is None else r, "tv_min": v,
                   "cond": "400kVA" if sfx else "main"}
            x = {**kw0, **sens_kw(r, v, kw.get("overrides"))}
            add("SENS", Scenario(lab + sfx, **x, tag={**tag, "attack": "none"}))
            for a_lab, a_s in (("compromised", float(cfg["contingency"]["attack_delay_s"])), ("late", late_s)):
                if a_lab == "late" and v != 30:
                    continue
                att = [dict(t=t0 + a_s, until=kw["outage"][1], hubs=ALL, path="A1", kind="raise", actor="compromised")]
                add("SENS", Scenario(f"{lab}_{a_lab}{sfx}", attacks=att, **x, tag={**tag, "attack": a_lab}))
    att = [dict(t=o0 + float(cfg["s4"]["abuse_delay_s"]), until=o[1], hubs=ALL, path="A1",
                kind="curtail", actor="compromised")]
    for r, v in sens:
        lab = f"sens_pv_r{'none' if r is None else r}_v{v}"
        tag = {"policy": "F2b", "rate_pct": "none" if r is None else r, "tv_min": v, "cond": "main"}
        x = {**k4, **sens_kw(r, v)}
        add("SENS", Scenario(lab, mode="follow", outage=o, **x, tag={**tag, "case": "outage"}))
        add("SENS", Scenario(lab + "_abuse", mode="follow", outage=o, attacks=att, **x, tag={**tag, "case": "abuse"}))
        if v == 30:
            t_late = o0 + float(cfg["degraded"]["validity_s"]) - float(cfg["sim"]["control_interval_s"])
            att_late = [dict(t=t_late, until=o[1], hubs=ALL, path="A1", kind="curtail", actor="compromised")]
            add("SENS", Scenario(lab + "_abuse_late", mode="follow", outage=o, attacks=att_late, **x,
                                 tag={**tag, "case": "abuse_late"}))
    return out
