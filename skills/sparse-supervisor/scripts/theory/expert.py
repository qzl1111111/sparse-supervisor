"""Offline, deterministic evidence checks and retrieval. No model or network calls."""
import argparse
import json
import math
from pathlib import Path
import re
import sys
import unicodedata

# A boolean field is an explicit attestation by the caller. Never infer one.
SCHEMAS = {
    "relax": ("ediffg_eV_A max_free_force_eV_A",
              "fixed_cell_ionic final_scf_converged normal_ionic_stop constraints_checked"),
    "bader": ("zval_e basin_e", "valence_density same_atom_mapping charge_sum_checked"),
    "workfunction": ("vacuum_eV fermi_eV", "same_unshifted_reference flat_vacuum side_identified"),
    "adsorption": ("combined_eV surface_eV molecule_eV count", "same_method consistent_reference"),
    "increment": ("next_eV previous_eV molecule_eV", "same_method consistent_reference one_added"),
    "surface": ("slab_eV bulk_per_unit_eV units area_A2", "stoichiometric identical_faces same_method"),
    "barrier": ("initial_eV saddle_eV final_eV", "same_method single_relevant_unstable_mode endpoints_verified"),
    "oxygen": ("oer_steps_eV", "four_single_electron_steps same_reverse_path zero_V_RHE standard_1_23_V"),
}


def schema(name):
    numbers, flags = SCHEMAS[name]
    return dict(values=numbers.split(), require_true=flags.split())


def check(name, data):
    """Return conditional arithmetic only. Reject unknown keys, malformed units and weak evidence."""
    spec = schema(name)
    fields = spec["values"] + spec["require_true"]
    if not isinstance(data, dict):
        return dict(status="invalid", reason="expected an object")
    unknown = sorted(set(data) - set(fields))
    if unknown:
        return dict(status="invalid", unknown=unknown)
    missing = [k for k in fields if data.get(k) is None]
    if missing:
        return dict(status="missing", missing=missing)
    bad = [k for k in spec["require_true"] if data[k] is not True]
    if bad:
        return dict(status="blocked", unmet=bad)

    def number(x):
        return type(x) in (int, float) and -1e30 < x < 1e30

    v = [data[k] for k in spec["values"]]
    if name == "oxygen":
        steps = v[0]
        if not isinstance(steps, list) or len(steps) != 4 or not all(map(number, steps)):
            return dict(status="invalid", reason="need four finite OER increments in eV")
        if abs(math.fsum(steps) - 4.92) > 0.020000001:
            return dict(status="blocked", reason="cycle does not close within 0.02 eV", sum_eV=math.fsum(steps))
        hi, lo = max(steps), min(steps)
        result = dict(OER_UL_V=hi, ORR_UL_V=lo, OER_eta_V=hi-1.23, ORR_eta_V=1.23-lo,
                      OER_limiting_steps=[i+1 for i, v in enumerate(steps) if v == hi],
                      ORR_limiting_steps=[i+1 for i, v in enumerate(reversed(steps)) if v == lo],
                      ORR_steps_eV=[-s for s in reversed(steps)], sum_eV=math.fsum(steps))
    elif not all(map(number, v)):
        return dict(status="invalid", reason="numeric values required, check field units")
    elif name == "relax":
        threshold, force = v
        if threshold >= 0 or force < 0:
            return dict(status="invalid", reason="negative force criterion and nonnegative norm required")
        if force >= -threshold:
            return dict(status="blocked", reason="force and claimed stop disagree")
        result = dict(force_below_threshold=True, margin_eV_A=-threshold-force)
    elif name == "bader":
        z, n = v
        if z <= 0 or n < 0:
            return dict(status="invalid", reason="check electron counts")
        result = dict(net_charge_e=z-n, electron_gain_e=n-z)
    elif name == "workfunction":
        result = dict(workfunction_eV=v[0]-v[1])
    elif name == "adsorption":
        total, surface, ref, n = v
        if type(n) is not int or n <= 0:
            return dict(status="invalid", reason="positive integer count required")
        result = dict(mean_adsorption_eV=(total-surface-n*ref)/n)
    elif name == "increment":
        result = dict(incremental_adsorption_eV=v[0]-v[1]-v[2])
    elif name == "surface":
        slab, bulk, n, area = v
        if type(n) is not int or n <= 0 or area <= 0:
            return dict(status="invalid", reason="positive integer units and area required")
        gamma = (slab-n*bulk)/(2*area)
        if not math.isfinite(gamma*16.02176634):
            return dict(status="invalid", reason="area out of numerical range")
        result = dict(gamma_eV_A2=gamma, gamma_J_m2=gamma*16.02176634)
    elif name == "barrier":
        initial, saddle, final = v
        if saddle < max(initial, final):
            return dict(status="blocked", reason="saddle below an endpoint, check references and path")
        result = dict(forward_eV=saddle-initial, reverse_eV=saddle-final, reaction_eV=final-initial)
    return dict(status="conditional", task=name, result={k:round(x, 10) if type(x) is float else x
                for k, x in result.items()}, assumptions=spec["require_true"])


def norm(text):
    return re.sub(r"[\s_·‐‑–—-]+", "", unicodedata.normalize("NFKC", text).casefold())


def routes_for(question, routes):
    raw = unicodedata.normalize("NFKC", question).strip()
    query = norm(raw)
    if not query or re.fullmatch(r"(?i)(?:NELM|NSW|NBANDS)\s*=\s*\d+|7\s+1\s+8", raw):
        return []
    scored = []
    for task in routes:
        if raw.casefold() == task["id"].casefold() or query == norm(task["question"]):
            return [task]
        words = task.get("signals", []) + task.get("aliases", []) + task.get("extra", [])
        hits = {norm(k) for k in words if norm(k) and norm(k) in query}
        hits = [k for k in hits if not any(k != j and k in j for j in hits)]
        score = sum(3 + min(len(k), 7) for k in hits)
        # A specific diagnostic or observable is more informative than its tool name.
        priority = [norm(k) for k in task.get("priority", []) if norm(k)]
        if any(k in query for k in priority):
            score += 24
        if task.get("extra"):
            # Disambiguate quantities by unit, scale and surrounding evidence.
            if task["id"] == "V02" and re.search(r"(?<![\d.])\d{3,4}\s*ev\b", raw, re.I) and re.search(r"势|截断|基组|cutoff|收敛",raw,re.I):
                score += 25
            if task["id"] == "D-NSW" and re.search(r"(?:NSW\s*=?\s*|设置了?|上限|最多)\s*(\d+)\s*步?.{0,32}(?:停|跑|最后|用完|结束).{0,10}(?<!\d)\1(?!\d)",raw,re.I):
                score += 28
        if task["id"] == "D-ZHEGV-718" and re.search(r"(?i)(ZHEGV|EDDD?AV).*?(?<!\d)7\s+1\s+8(?!\d)",raw):
            score += 60
        if score:
            scored.append((-score, task["id"], task))
    return [row[-1] for row in sorted(scored)[:3]]


def guide(question, routes):
    selected = routes_for(question, routes)
    if not selected:
        return dict(status="unknown", next="Ask for the observable, method and available evidence.")
    t = selected[0]
    out = {k:t[k] for k in ("id","title","answer","avoid","evidence","cards","source") if k in t}
    out.update(status="guidance_only", alternatives=[x["id"] for x in selected[1:]])
    if t.get("check"):
        out.update(check=t["check"], schema=schema(t["check"]))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(required=True, dest="command")
    ask = cmd.add_parser("ask")
    ask.add_argument("question")
    ask.add_argument("--routes", type=Path, default=Path(__file__).with_name("routes.json"))
    cmd.add_parser("schema").add_argument("task", choices=SCHEMAS)
    calc = cmd.add_parser("check")
    calc.add_argument("task", choices=SCHEMAS)
    calc.add_argument("input", help="JSON evidence file or - for stdin")
    args = parser.parse_args()
    if args.command == "ask":
        result = guide(args.question, json.loads(args.routes.read_text("utf-8-sig"))["routes"])
    elif args.command == "schema":
        result = schema(args.task)
    else:
        text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text("utf-8-sig")
        result = check(args.task, json.loads(text))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result.get("status") in (None, "conditional", "guidance_only") else 2


if __name__ == "__main__":
    sys.exit(main())
