#!/usr/bin/env python3
"""Pause CI in private repos when GitHub Actions minutes pass a threshold.

Levels (percent of the monthly pool used):
  ok    below soft   -> CI_PAUSED=false, CI_HARD_PAUSED=false
  soft  >= soft_pct  -> CI_PAUSED=true   (non-essential workflows skip)
  hard  >= hard_pct  -> CI_PAUSED=true, CI_HARD_PAUSED=true (deploy gate skips too)

Workflows read these repo variables in job-level `if:` conditions. Usage is
computed for the current month, so flags clear themselves on the 1st.

Exit codes: 0 ok, 1 level went up (deliberate failure => GitHub emails you), 2 API error.
"""
import datetime
import json
import os
import sys
import urllib.error
import urllib.request

DIAG = []
API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
TOKEN = os.environ.get("GH_GUARD_TOKEN", "")
DRY = os.environ.get("DRY_RUN", "false").lower() == "true"
HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "..", "config.json")))


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method)
    r.add_header("Authorization", "Bearer " + TOKEN)
    r.add_header("Accept", "application/vnd.github+json")
    r.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"message": raw.decode(errors="replace")[:200]}


def get_usage():
    """Return (used_minutes, pool_minutes, breakdown dict, source)."""
    owner = CFG["owner"]
    now = datetime.datetime.now(datetime.timezone.utc)
    counted = {r.lower() for r in CFG["private_repos"]}
    status, data = req("GET", f"/users/{owner}/settings/billing/usage?year={now.year}&month={now.month}")
    if status == 200:
        items = data.get("usageItems", []) or []
        by_sku, seen, total = {}, {}, 0.0
        for it in items:
            prod = it.get("product") or "?"
            sku = it.get("sku") or "?"
            seen[f"{prod} / {sku}"] = seen.get(f"{prod} / {sku}", 0) + 1
            if "actions" not in prod.lower() and "actions" not in sku.lower():
                continue  # not an Actions line (Packages, Copilot, ...)
            if "minute" not in str(it.get("unitType") or "minutes").lower():
                continue  # storage etc.
            repo = (it.get("repositoryName") or "").split("/")[-1].lower()
            if repo and repo not in counted:
                continue  # public or unlisted repo: free, not part of the pool
            minutes = float(it.get("quantity", 0)) * float(it.get("multiplier", 1) or 1)
            by_sku[sku] = by_sku.get(sku, 0.0) + minutes
            total += minutes
        DIAG.append(f"Usage rows returned: {len(items)}")
        DIAG.extend(f"Row type seen: `{k}` x{v}" for k, v in sorted(seen.items()))
        if items and not by_sku:
            print("::error::Billing returned usage rows but none were recognised as Actions minutes "
                  "for the listed private repos. Refusing to report 0%. See the row types above.")
            print("\n".join(DIAG))
            sys.exit(2)
        if not items:
            print("::warning::Billing returned no usage rows for this month.")
        return total, float(CFG["pool_minutes"]), by_sku, "billing/usage"
    if status in (404, 410):  # older billing platform
        s2, d2 = req("GET", f"/users/{owner}/settings/billing/actions")
        if s2 == 200:
            pool = float(d2.get("included_minutes") or CFG["pool_minutes"])
            return float(d2.get("total_minutes_used", 0)), pool, d2.get("minutes_used_breakdown", {}), "billing/actions"
        status, data = s2, d2
    print(f"::error::Could not read billing usage (HTTP {status}): {data.get('message')}. "
          "Check the token has billing access (fine-grained 'Plan: read' or classic 'user' scope).")
    sys.exit(2)


def set_var(repo, name, value):
    """Create/update a repo Actions variable. Returns 'up', 'changed', 'same' or 'error'."""
    owner = CFG["owner"]
    base = f"/repos/{owner}/{repo}/actions/variables"
    status, cur = req("GET", f"{base}/{name}")
    if status == 200:
        if cur.get("value") == value:
            return "same"
        if DRY:
            return "up" if value == "true" else "changed"
        s, d = req("PATCH", f"{base}/{name}", {"name": name, "value": value})
    elif status == 404:
        if DRY:
            return "up" if value == "true" else "changed"
        s, d = req("POST", base, {"name": name, "value": value})
    else:
        print(f"::warning::{repo}: cannot read variable {name} (HTTP {status}): {cur.get('message')}")
        return "error"
    if s not in (200, 201, 204):
        print(f"::warning::{repo}: cannot write variable {name} (HTTP {s}): {d.get('message')}")
        return "error"
    return "up" if value == "true" else "changed"


def main():
    if not TOKEN:
        print("::error::GH_GUARD_TOKEN secret is missing.")
        sys.exit(2)
    used, pool, breakdown, source = get_usage()
    pct = 100.0 * used / pool if pool else 0.0
    soft, hard = float(CFG["soft_percent"]), float(CFG["hard_percent"])
    level = "hard" if pct >= hard else "soft" if pct >= soft else "ok"
    want = {"CI_PAUSED": str(level in ("soft", "hard")).lower(),
            "CI_HARD_PAUSED": str(level == "hard").lower()}

    lines = [f"## Actions usage guard{' (DRY RUN)' if DRY else ''}",
             f"- Source: `{source}`", f"- Used: **{used:.0f}** of {pool:.0f} minutes (**{pct:.1f}%**)",
             f"- Level: **{level}** (soft {soft:.0f}%, hard {hard:.0f}%)", "", "| Repo | CI_PAUSED | CI_HARD_PAUSED |", "|---|---|---|"]
    went_up = False
    for repo in CFG["private_repos"]:
        results = {n: set_var(repo, n, v) for n, v in want.items()}
        went_up |= any(r == "up" for r in results.values())
        lines.append(f"| {repo} | {want['CI_PAUSED']} ({results['CI_PAUSED']}) | {want['CI_HARD_PAUSED']} ({results['CI_HARD_PAUSED']}) |")
    if DIAG:
        lines += [""] + [f"- {d}" for d in DIAG]
    if breakdown:
        lines += ["", "Breakdown (compare with Settings > Billing > Usage):", ""]
        lines += [f"- `{k}`: {float(v):.0f} min" for k, v in sorted(breakdown.items())]
    out = "\n".join(lines)
    print(out)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(out + "\n")
    if went_up and not DRY:
        print(f"::error::Actions usage is {pct:.1f}% of the monthly pool. Level is now '{level}': CI is being paused.")
        sys.exit(1)


if __name__ == "__main__":
    main()
