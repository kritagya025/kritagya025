#!/usr/bin/env python3
"""
Scrape real daily contribution counts from GitHub's public, unauthenticated
contributions endpoint (the same fragment the profile page itself uses) and
write data/contributions.json with the raw days plus derived stats
(current streak, longest streak, best day, monthly totals).

No token, no auth, no GraphQL -- just the public HTML GitHub already serves.
Uses standard library urllib.request + regex for zero-dependency execution.
Run daily by .github/workflows/update-profile-art.yml.
"""
import datetime
import json
import os
import re
import sys
import urllib.request

USERNAME = os.environ.get("GH_PROFILE_USER", "kritagya025")
URL = f"https://github.com/users/{USERNAME}/contributions"
OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "contributions.json")


def fetch_days():
    req = urllib.request.Request(
        URL,
        headers={
            "User-Agent": "profile-readme-bot/1.0",
            "Accept": "text/html",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        html = resp.read().decode("utf-8", "replace")

    cells = re.findall(
        r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*id="(contribution-day-component-\d+-\d+)"'
        r'[^>]*data-level="(\d)"',
        html,
    )
    tips = dict(
        re.findall(
            r'for="(contribution-day-component-\d+-\d+)"[^>]*>([^<]*)</tool-tip>',
            html,
        )
    )

    if not cells:
        print("no calendar cells found -- github markup may have changed", file=sys.stderr)
        # Check if alternative markup exists
        cells_alt = re.findall(
            r'<td[^>]*data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="(\d)"[^>]*>',
            html,
        )
        if not cells_alt:
            sys.exit(1)
        days = [{"date": d, "count": 1 if int(lvl) > 0 else 0, "level": int(lvl)} for d, lvl in cells_alt]
    else:
        days = []
        for date, cid, level in cells:
            tip_text = tips.get(cid, "")
            if "no contributions" in tip_text.lower():
                count = 0
            else:
                m = re.match(r"(\d+)", tip_text)
                count = int(m.group(1)) if m else (1 if int(level) > 0 else 0)
            days.append({"date": date, "count": count, "level": int(level)})

    days.sort(key=lambda d: d["date"])
    return days


def compute_current_streak(days):
    if not days:
        return 0, None, None
    idx = len(days) - 1
    if days[idx]["count"] == 0:
        idx -= 1  # today isn't over yet -- don't break the streak on it
    streak = 0
    end_idx = idx
    while idx >= 0 and days[idx]["count"] > 0:
        streak += 1
        idx -= 1
    start_idx = idx + 1
    if streak == 0:
        return 0, None, None
    return streak, days[start_idx]["date"], days[end_idx]["date"]


def compute_longest_streak(days):
    longest = run = 0
    longest_start = longest_end = None
    run_start_idx = None
    for i, d in enumerate(days):
        if d["count"] > 0:
            if run == 0:
                run_start_idx = i
            run += 1
            if run > longest:
                longest = run
                longest_start = days[run_start_idx]["date"]
                longest_end = days[i]["date"]
        else:
            run = 0
    return longest, longest_start, longest_end


def _gh_headers(token=None):
    headers = {
        "User-Agent": "profile-readme-bot/1.0",
        "Accept": "application/vnd.github+json",
    }
    tok = token or os.environ.get("PROFILE_STATS_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def fetch_repo_counts(fallback_public=None, fallback_total=None):
    """Fetch public (and total owned when a PAT is provided) repository counts."""
    public_repos = fallback_public
    total_repos = fallback_total

    try:
        req = urllib.request.Request(f"https://api.github.com/users/{USERNAME}", headers=_gh_headers())
        with urllib.request.urlopen(req, timeout=15) as resp:
            user_data = json.loads(resp.read().decode("utf-8"))
            if "public_repos" in user_data:
                public_repos = int(user_data["public_repos"])
    except Exception as exc:
        print(f"warning: failed to fetch public_repos ({exc}); keeping fallback", file=sys.stderr)

    pat = os.environ.get("PROFILE_STATS_TOKEN") or os.environ.get("GH_TOKEN")
    if pat:
        try:
            count, page = 0, 1
            while True:
                url = f"https://api.github.com/user/repos?per_page=100&affiliation=owner&page={page}"
                req = urllib.request.Request(url, headers=_gh_headers(pat))
                with urllib.request.urlopen(req, timeout=15) as resp:
                    batch = json.loads(resp.read().decode("utf-8"))
                count += len(batch)
                if len(batch) < 100:
                    break
                page += 1
            total_repos = count
        except Exception as exc:
            print(f"warning: failed to fetch total owned repos ({exc}); keeping fallback", file=sys.stderr)
    elif total_repos is not None and public_repos is not None:
        total_repos = max(total_repos, public_repos)

    return public_repos, total_repos


def build_data(days, public_repos=None, total_repos=None):
    total = sum(d["count"] for d in days)
    active_days = sum(1 for d in days if d["count"] > 0)
    best = max(days, key=lambda d: d["count"]) if days else {"date": "", "count": 0}
    cur_len, cur_start, cur_end = compute_current_streak(days)
    long_len, long_start, long_end = compute_longest_streak(days)

    monthly = {}
    for d in days:
        key = d["date"][:7]
        monthly[key] = monthly.get(key, 0) + d["count"]
    monthly_list = [{"month": k, "total": v} for k, v in sorted(monthly.items())]

    payload = {
        "username": USERNAME,
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "range": {"start": days[0]["date"], "end": days[-1]["date"]} if days else {"start": "", "end": ""},
        "total_contributions": total,
        "active_days": active_days,
        "avg_per_active_day": round(total / active_days, 1) if active_days else 0,
        "current_streak": {"length": cur_len, "start": cur_start, "end": cur_end},
        "longest_streak": {"length": long_len, "start": long_start, "end": long_end},
        "best_day": {"date": best["date"], "count": best["count"]},
        "monthly": monthly_list,
        "days": days,
    }
    if public_repos is not None:
        payload["public_repos"] = public_repos
    if total_repos is not None:
        payload["total_repos"] = total_repos
    return payload


def _content_key(payload):
    return {k: v for k, v in payload.items() if k != "generated_at"}


if __name__ == "__main__":
    existing = None
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = None

    days = fetch_days()
    prev_public = existing.get("public_repos") if existing else None
    prev_total = existing.get("total_repos") if existing else None
    public_repos, total_repos = fetch_repo_counts(fallback_public=prev_public, fallback_total=prev_total)
    data = build_data(days, public_repos=public_repos, total_repos=total_repos)

    if existing and _content_key(existing) == _content_key(data):
        # Avoid noisy commits when no stats or daily counts changed
        data["generated_at"] = existing.get("generated_at", data["generated_at"])

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2)
    print(f"wrote {OUT_PATH}: {data['total_contributions']} contributions, "
          f"current streak {data['current_streak']['length']}, "
          f"longest streak {data['longest_streak']['length']}, "
          f"public repos {data.get('public_repos')}, "
          f"total repos {data.get('total_repos')}")
