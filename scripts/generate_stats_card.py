#!/usr/bin/env python3
"""Generate dark and light unified GitHub stats SVG cards from live GraphQL data.

Uses only the Python standard library so it runs fast in GitHub Actions without
installing third-party packages.
"""

from __future__ import annotations

import base64
import html
import json
import math
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path
from typing import Any

GRAPHQL_URL = "https://api.github.com/graphql"

QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    name
    avatarUrl(size: 220)
    followers {
      totalCount
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      totalRepositoryContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
    }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false) {
      totalCount
      nodes {
        stargazerCount
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    pullRequests(first: 1) {
      totalCount
    }
    issues(first: 1) {
      totalCount
    }
    repositoriesContributedTo(
      first: 1
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
    ) {
      totalCount
    }
  }
}
"""

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

THEMES: dict[str, dict[str, Any]] = {
    "dark": {
        "bg_start": "#0d1117",
        "bg_mid": "#131922",
        "bg_end": "#182230",
        "border": "#30363d",
        "divider": "#26303d",
        "title": "#f0f6fc",
        "text": "#c9d1d9",
        "muted": "#8b949e",
        "value": "#ffffff",
        "ring_track": "#212b38",
        "accent_start": "#00e5ff",
        "accent_end": "#7d6cff",
        "avatar_bg": "#161b22",
        "badge_bg": "#0d1117",
        "badge_stroke": "#2d3b50",
        "octocat": "url(#accent-dark)",
        "grade_text": "#ffffff",
        "flame": "#00e5ff",
        "icon_star": "#fbbf24",
        "icon_commit": "#00e5ff",
        "icon_pr": "#a78bfa",
        "icon_issue": "#fb7185",
        "icon_repo": "#34d399",
        "dots": ["#1e2633", "#164e63", "#0891b2", "#7d6cff", "#00e5ff"],
        "glow_opacity": "0.08",
    },
    "light": {
        "bg_start": "#ffffff",
        "bg_mid": "#fafcff",
        "bg_end": "#f4f7fb",
        "border": "#d0d7de",
        "divider": "#e5e9f0",
        "title": "#0f172a",
        "text": "#334155",
        "muted": "#64748b",
        "value": "#0f172a",
        "ring_track": "#e2e8f0",
        "accent_start": "#0891b2",
        "accent_end": "#6d28d9",
        "avatar_bg": "#f1f5f9",
        "badge_bg": "#ffffff",
        "badge_stroke": "#e2e8f0",
        "octocat": "url(#accent-light)",
        "grade_text": "#0f172a",
        "flame": "#0891b2",
        "icon_star": "#d97706",
        "icon_commit": "#0891b2",
        "icon_pr": "#7c3aed",
        "icon_issue": "#e11d48",
        "icon_repo": "#059669",
        "dots": ["#ebedf0", "#bae6fd", "#38bdf8", "#818cf8", "#4f46e5"],
        "glow_opacity": "0.06",
    },
}


def resolve_token() -> str:
    """Resolve a GitHub token from environment or the local gh CLI."""
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        token = os.environ.get(env_key, "").strip()
        if token:
            return token
    try:
        out = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
        if out:
            return out
    except (FileNotFoundError, subprocess.CalledProcessError):
        pass
    raise RuntimeError("No GitHub token found in GITHUB_TOKEN, GH_TOKEN, or `gh auth token`.")


def fetch_github_stats(username: str, token: str) -> dict[str, Any]:
    """Fetch profile statistics and 1-year contribution calendar via GraphQL."""
    payload = json.dumps({"query": QUERY, "variables": {"login": username}}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "ebrahim-rabie-stats-card",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if "errors" in body:
        raise RuntimeError(f"GraphQL error: {body['errors']}")
    user = body.get("data", {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub user '{username}' not found.")
    return user


def fetch_avatar_data_uri(avatar_url: str) -> str:
    """Download the avatar image and encode it as a base64 data URI."""
    if not avatar_url:
        return ""
    req = urllib.request.Request(
        avatar_url,
        headers={"User-Agent": "ebrahim-rabie-stats-card"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            content_type = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            raw = resp.read()
        encoded = base64.b64encode(raw).decode("ascii")
        return f"data:{content_type};base64,{encoded}"
    except urllib.error.URLError:
        return ""


def format_compact(n: int) -> str:
    """Format large integers compactly (e.g. 3912 -> 3.9k)."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}m"
    if n >= 1_000:
        val = n / 1_000
        return f"{val:.1f}k" if val < 100 else f"{int(round(val))}k"
    return f"{n:,}"


def compute_streaks(weeks: list[dict[str, Any]]) -> tuple[int, int]:
    """Return (current_streak, longest_streak) from contribution calendar weeks."""
    days: list[tuple[date, int]] = []
    for week in weeks:
        for d in week.get("contributionDays", []):
            days.append((date.fromisoformat(d["date"]), int(d["contributionCount"])))
    days.sort(key=lambda item: item[0])

    longest = 0
    running = 0
    prev_day: date | None = None
    for day_date, count in days:
        if count > 0:
            if prev_day is not None and (day_date - prev_day) == timedelta(days=1):
                running += 1
            else:
                running = 1
            longest = max(longest, running)
        else:
            running = 0
        prev_day = day_date

    # Current streak: allow today to be 0 if yesterday had activity
    current = 0
    if days:
        idx = len(days) - 1
        if days[idx][1] == 0 and idx > 0:
            idx -= 1
        expected = days[idx][0]
        while idx >= 0 and days[idx][1] > 0 and days[idx][0] == expected:
            current += 1
            expected -= timedelta(days=1)
            idx -= 1

    return current, longest


def compute_grade(
    commits: int,
    prs: int,
    issues: int,
    stars: int,
    contributed_to: int,
    total_contributions: int,
    followers: int,
) -> tuple[str, float]:
    """Compute a letter grade and ring fill ratio [0.20, 0.96]."""
    # Log-scaled weighted score inspired by github-readme-stats
    score = (
        math.log1p(commits) * 14.0
        + math.log1p(total_contributions) * 12.0
        + math.log1p(prs) * 10.0
        + math.log1p(contributed_to) * 8.0
        + math.log1p(stars) * 12.0
        + math.log1p(issues) * 5.0
        + math.log1p(followers) * 6.0
    )
    # Normalize to [0.28, 0.96] so active profiles earn A-/A and top profiles hit A+
    ratio = min(0.96, max(0.28, score / 215.0))

    if ratio >= 0.88:
        grade = "A+"
    elif ratio >= 0.76:
        grade = "A"
    elif ratio >= 0.64:
        grade = "A-"
    elif ratio >= 0.52:
        grade = "B+"
    elif ratio >= 0.40:
        grade = "B"
    else:
        grade = "B-"
    return grade, ratio


def render_svg(
    user: dict[str, Any],
    avatar_uri: str,
    theme_name: str,
) -> str:
    """Render the unified 900x475 GitHub stats SVG card."""
    t = THEMES[theme_name]
    login = user["login"]
    contrib = user["contributionsCollection"]
    cal = contrib["contributionCalendar"]
    weeks = cal["weeks"]

    total_contributions = int(cal["totalContributions"])
    commits = int(contrib["totalCommitContributions"]) + int(
        contrib.get("restrictedContributionsCount", 0)
    )
    prs = int(user["pullRequests"]["totalCount"])
    issues = int(user["issues"]["totalCount"])
    contributed_to = int(user["repositoriesContributedTo"]["totalCount"])
    stars = sum(int(r["stargazerCount"]) for r in user["repositories"]["nodes"])
    followers = int(user["followers"]["totalCount"])

    current_streak, longest_streak = compute_streaks(weeks)
    grade, progress = compute_grade(
        commits=commits,
        prs=prs,
        issues=issues,
        stars=stars,
        contributed_to=contributed_to,
        total_contributions=total_contributions,
        followers=followers,
    )

    # Ring circumference for r=74
    ring_r = 74
    ring_c = 2 * math.pi * ring_r
    dash_filled = ring_c * progress
    dash_gap = ring_c - dash_filled

    # Build 53-week dot matrix
    # Keep at most the most recent 53 weeks so dots always fit x=76..856
    recent_weeks = weeks[-53:]
    start_x = 78.0
    start_y = 336.0
    dx = 14.8
    dy = 15.2
    dot_r = 5.1

    dot_elements: list[str] = []
    for w_idx, week in enumerate(recent_weeks):
        cx = start_x + w_idx * dx
        for d_idx, day in enumerate(week.get("contributionDays", [])):
            if d_idx >= 7:
                break
            cy = start_y + d_idx * dy
            level = LEVEL_MAP.get(day.get("contributionLevel", "NONE"), 0)
            fill = t["dots"][level]
            dot_elements.append(
                f'    <circle cx="{cx:.1f}" cy="{cy:.1f}" r="{dot_r}" fill="{fill}"/>'
            )
    dots_svg = "\n".join(dot_elements)

    # Avatar element (fallback to stylized initials if download failed)
    if avatar_uri:
        avatar_svg = (
            f'  <image href="{avatar_uri}" x="104" y="40" width="112" height="112" '
            f'preserveAspectRatio="xMidYMid slice" clip-path="url(#avatar-clip-{theme_name})"/>'
        )
    else:
        initials = "".join(part[0].upper() for part in (user.get("name") or login).split()[:2])
        avatar_svg = (
            f'  <circle cx="160" cy="96" r="56" fill="{t["avatar_bg"]}"/>\n'
            f'  <text x="160" y="109" text-anchor="middle" font-family="Segoe UI, Helvetica, Arial, sans-serif" '
            f'font-size="36" font-weight="700" fill="{t["title"]}">{html.escape(initials)}</text>'
        )

    # Legend dots (bottom right)
    legend_dots = "\n".join(
        f'    <circle cx="{766 + i * 14}" cy="451" r="4.5" fill="{c}"/>'
        for i, c in enumerate(t["dots"])
    )

    stats_rows = [
        ("Total Stars Earned:", format_compact(stars), t["icon_star"], "star"),
        ("Total Commits (last year):", format_compact(commits), t["icon_commit"], "commit"),
        ("Total PRs:", format_compact(prs), t["icon_pr"], "pr"),
        ("Total Issues:", format_compact(issues), t["icon_issue"], "issue"),
        ("Contributed to (last year):", format_compact(contributed_to), t["icon_repo"], "repo"),
    ]

    icon_paths = {
        "star": '<path d="M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"/>',
        "commit": '<path d="M11.93 8.5a4.002 4.002 0 0 1-7.86 0H.75a.75.75 0 0 1 0-1.5h3.32a4.002 4.002 0 0 1 7.86 0h3.32a.75.75 0 0 1 0 1.5Zm-1.43-.75a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z"/>',
        "pr": '<path d="M1.5 3.25a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 0V5.372A2.25 2.25 0 0 1 1.5 3.25Zm5.677-.177L9.573.677A.25.25 0 0 1 10 .854V2.5h1A2.5 2.5 0 0 1 13.5 5v5.628a2.251 2.251 0 1 1-1.5 0V5a1 1 0 0 0-1-1h-1v1.646a.25.25 0 0 1-.427.177L7.177 3.427a.25.25 0 0 1 0-.354ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm0 9.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm8.25.75a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Z"/>',
        "issue": '<path d="M8 9.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z"/><path d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13 0Z"/>',
        "repo": '<path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8Z"/>',
    }

    rows_svg_parts: list[str] = []
    base_y = 92
    row_step = 38
    for idx, (label, val, color, icon_key) in enumerate(stats_rows):
        y = base_y + idx * row_step
        rows_svg_parts.append(
            f'  <g transform="translate(324, {y - 12}) scale(0.95)" fill="{color}">{icon_paths[icon_key]}</g>\n'
            f'  <text x="348" y="{y}" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" '
            f'font-size="13.5" font-weight="500" fill="{t["text"]}">{html.escape(label)}</text>\n'
            f'  <text x="612" y="{y}" text-anchor="end" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" '
            f'font-size="14" font-weight="700" fill="{t["value"]}">{html.escape(val)}</text>'
        )
    rows_svg = "\n".join(rows_svg_parts)

    grade_font_size = "25" if len(grade) > 1 else "28"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 475" width="900" height="475" role="img" aria-label="{html.escape(login)}'s GitHub Stats Card">
  <defs>
    <linearGradient id="card-bg-{theme_name}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{t['bg_start']}"/>
      <stop offset="0.55" stop-color="{t['bg_mid']}"/>
      <stop offset="1" stop-color="{t['bg_end']}"/>
    </linearGradient>
    <linearGradient id="accent-{theme_name}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{t['accent_start']}"/>
      <stop offset="1" stop-color="{t['accent_end']}"/>
    </linearGradient>
    <clipPath id="avatar-clip-{theme_name}">
      <circle cx="160" cy="96" r="56"/>
    </clipPath>
  </defs>

  <!-- Outer Card -->
  <rect x="0.5" y="0.5" width="899" height="474" rx="16" fill="url(#card-bg-{theme_name})" stroke="{t['border']}"/>

  <!-- Subtle corner ambient glow -->
  <circle cx="810" cy="70" r="110" fill="url(#accent-{theme_name})" opacity="{t['glow_opacity']}"/>

  <!-- Left Column: Avatar + Streak -->
  <circle cx="160" cy="96" r="59.5" fill="none" stroke="url(#accent-{theme_name})" stroke-width="2.5" stroke-opacity="0.85"/>
{avatar_svg}

  <!-- Streak dividers -->
  <line x1="114" y1="184" x2="114" y2="254" stroke="{t['divider']}" stroke-width="1"/>
  <line x1="206" y1="184" x2="206" y2="254" stroke="{t['divider']}" stroke-width="1"/>

  <!-- Total Contributions -->
  <text x="72" y="220" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="22" font-weight="700" fill="{t['value']}">{html.escape(format_compact(total_contributions))}</text>
  <text x="72" y="248" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="11.5" font-weight="500" fill="{t['muted']}">Total</text>

  <!-- Current Streak Ring -->
  <circle cx="160" cy="212" r="24" fill="none" stroke="{t['ring_track']}" stroke-width="3.2"/>
  <circle cx="160" cy="212" r="24" fill="none" stroke="url(#accent-{theme_name})" stroke-width="3.2" stroke-dasharray="122 30" stroke-linecap="round" transform="rotate(-65 160 212)"/>
  <!-- Small Flame Badge at top of streak ring -->
  <circle cx="160" cy="188" r="8" fill="{t['bg_start']}"/>
  <path d="M160 180.5c.8 2.4 3.4 3.7 3.4 6.7a3.4 3.4 0 1 1-6.8 0c0-1.6.7-2.9 1.6-4.1.1 1 .7 1.6 1.3 1.8-.3-1.4-.1-3.1.5-4.4Z" fill="{t['flame']}"/>
  <text x="160" y="219" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="20" font-weight="700" fill="{t['value']}">{current_streak}</text>
  <text x="160" y="248" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="11.5" font-weight="600" fill="{t['accent_start']}">Current</text>

  <!-- Longest Streak -->
  <text x="248" y="220" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="22" font-weight="700" fill="{t['value']}">{longest_streak}</text>
  <text x="248" y="248" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="11.5" font-weight="500" fill="{t['muted']}">Longest</text>

  <!-- Center Column: GitHub Stats -->
  <text x="324" y="54" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="17" font-weight="700" fill="{t['title']}">{html.escape(login)}'s GitHub Stats</text>
{rows_svg}

  <!-- Right Column: Rank / Grade Ring + Octocat -->
  <circle cx="755" cy="148" r="{ring_r}" fill="none" stroke="{t['ring_track']}" stroke-width="10"/>
  <circle cx="755" cy="148" r="{ring_r}" fill="none" stroke="url(#accent-{theme_name})" stroke-width="10" stroke-linecap="round" stroke-dasharray="{dash_filled:.2f} {dash_gap:.2f}" transform="rotate(-90 755 148)"/>
  <circle cx="755" cy="148" r="52" fill="{t['badge_bg']}" stroke="{t['badge_stroke']}" stroke-width="1.5"/>
  <!-- Octocat silhouette centered inside badge -->
  <g transform="translate(715, 108) scale(5)" fill="{t['octocat']}" opacity="0.92">
    <path d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/>
  </g>
  <text x="755" y="155" text-anchor="middle" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="{grade_font_size}" font-weight="800" fill="{t['grade_text']}">{html.escape(grade)}</text>

  <!-- Divider before Contribution Heatmap -->
  <line x1="40" y1="280" x2="860" y2="280" stroke="{t['divider']}" stroke-width="1"/>

  <!-- Bottom Section: 53-Week Dot Contribution Heatmap -->
  <text x="42" y="312" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="15.5" font-weight="700" fill="{t['title']}">{total_contributions:,} contributions in the last year</text>

  <!-- Weekday labels (Mon, Wed, Fri) -->
  <text x="42" y="355" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="10.5" fill="{t['muted']}">Mon</text>
  <text x="42" y="385.5" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="10.5" fill="{t['muted']}">Wed</text>
  <text x="42" y="416" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="10.5" fill="{t['muted']}">Fri</text>

  <!-- Dot-matrix grid -->
  <g>
{dots_svg}
  </g>

  <!-- Legend -->
  <text x="754" y="455" text-anchor="end" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="10.5" fill="{t['muted']}">Less</text>
  <g>
{legend_dots}
  </g>
  <text x="833" y="455" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="10.5" fill="{t['muted']}">More</text>
</svg>
"""


EXCLUDED_LANGUAGES = {"Jupyter Notebook"}

LANG_COLOR_OVERRIDES = {
    "Python": "#00e5ff",
    "TypeScript": "#7d6cff",
    "Dart": "#38bdf8",
    "HTML": "#fb7185",
    "JavaScript": "#fbbf24",
    "C++": "#f472b6",
    "Kotlin": "#a78bfa",
    "PLpgSQL": "#34d399",
    "CSS": "#818cf8",
}

LANG_COLOR_OVERRIDES_LIGHT = {
    "Python": "#0891b2",
    "TypeScript": "#6d28d9",
    "Dart": "#0284c7",
    "HTML": "#e11d48",
    "JavaScript": "#d97706",
    "C++": "#db2777",
    "Kotlin": "#7c3aed",
    "PLpgSQL": "#059669",
    "CSS": "#4f46e5",
}

ENGINEERING_FOCUS = [
    ("AI Agents, RAG & Evaluation", 0.94),
    ("Computer Vision & On-Device ML", 0.88),
    ("Full-Stack Web & Mobile Apps", 0.84),
    ("Search, Ranking & Data Pipelines", 0.80),
]


def compute_top_languages(user: dict[str, Any], max_items: int = 5) -> list[tuple[str, float, str]]:
    """Aggregate source code bytes across non-fork repos and return top languages."""
    totals: dict[str, int] = {}
    colors: dict[str, str] = {}
    for repo in user.get("repositories", {}).get("nodes", []):
        for edge in repo.get("languages", {}).get("edges", []):
            name = edge["node"]["name"]
            if name in EXCLUDED_LANGUAGES:
                continue
            size = int(edge["size"])
            if size <= 0:
                continue
            totals[name] = totals.get(name, 0) + size
            if name not in colors:
                colors[name] = edge["node"].get("color") or "#64748b"

    grand_total = sum(totals.values())
    if grand_total <= 0:
        return [("Python", 100.0, "#00e5ff")]

    sorted_langs = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    top = sorted_langs[:max_items]
    other_bytes = sum(size for _, size in sorted_langs[max_items:])

    result: list[tuple[str, float, str]] = [
        (name, (size / grand_total) * 100.0, colors[name]) for name, size in top
    ]
    if other_bytes > 0:
        other_pct = (other_bytes / grand_total) * 100.0
        result.append(("SQL · C++ · Kotlin+", other_pct, "#34d399"))
    return result


def render_langs_svg(user: dict[str, Any], theme_name: str) -> str:
    """Render the companion 900x210 Top Languages & Engineering Focus SVG card."""
    t = THEMES[theme_name]
    color_map = LANG_COLOR_OVERRIDES if theme_name == "dark" else LANG_COLOR_OVERRIDES_LIGHT
    other_color = "#34d399" if theme_name == "dark" else "#059669"
    pill_bg = "#16202e" if theme_name == "dark" else "#eef2ff"
    pill_text = "#7dd3fc" if theme_name == "dark" else "#4338ca"

    langs = compute_top_languages(user, max_items=5)
    styled_langs = [
        (name, pct, other_color if "·" in name else color_map.get(name, fallback))
        for name, pct, fallback in langs
    ]

    # Segmented horizontal bar at x=40, y=68, width=430, height=11
    bar_x = 40.0
    bar_w = 430.0
    cursor = bar_x
    bar_segments: list[str] = []
    for idx, (_, pct, color) in enumerate(styled_langs):
        seg_w = (bar_w - (cursor - bar_x)) if idx == len(styled_langs) - 1 else (bar_w * pct / 100.0)
        bar_segments.append(
            f'    <rect x="{cursor:.2f}" y="68" width="{max(seg_w, 2.0):.2f}" height="11" fill="{color}"/>'
        )
        cursor += seg_w
    bar_svg = "\n".join(bar_segments)

    # 2-column x 3-row legend
    legend_parts: list[str] = []
    for idx, (name, pct, color) in enumerate(styled_langs[:6]):
        col = idx % 2
        row = idx // 2
        lx = 40 + col * 224
        ly = 110 + row * 30
        legend_parts.append(
            f'  <circle cx="{lx + 5}" cy="{ly - 4}" r="4.5" fill="{color}"/>\n'
            f'  <text x="{lx + 18}" y="{ly}" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" '
            f'font-size="13" font-weight="500" fill="{t["text"]}">{html.escape(name)}</text>\n'
            f'  <text x="{lx + 206}" y="{ly}" text-anchor="end" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" '
            f'font-size="12.5" font-weight="700" fill="{t["value"]}">{pct:.1f}%</text>'
        )
    legend_svg = "\n".join(legend_parts)

    # Right column: Core Engineering Focus bars
    focus_parts: list[str] = []
    track_x = 532
    track_w = 328
    for idx, (label, ratio) in enumerate(ENGINEERING_FOCUS):
        fy = 76 + idx * 34
        fill_w = track_w * ratio
        focus_parts.append(
            f'  <text x="{track_x}" y="{fy}" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" '
            f'font-size="12.5" font-weight="600" fill="{t["text"]}">{html.escape(label)}</text>\n'
            f'  <rect x="{track_x}" y="{fy + 8}" width="{track_w}" height="6" rx="3" fill="{t["ring_track"]}"/>\n'
            f'  <rect x="{track_x}" y="{fy + 8}" width="{fill_w:.1f}" height="6" rx="3" fill="url(#langs-accent-{theme_name})"/>'
        )
    focus_svg = "\n".join(focus_parts)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 210" width="900" height="210" role="img" aria-label="Most Used Languages and Engineering Focus">
  <defs>
    <linearGradient id="langs-bg-{theme_name}" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{t['bg_start']}"/>
      <stop offset="0.55" stop-color="{t['bg_mid']}"/>
      <stop offset="1" stop-color="{t['bg_end']}"/>
    </linearGradient>
    <linearGradient id="langs-accent-{theme_name}" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{t['accent_start']}"/>
      <stop offset="1" stop-color="{t['accent_end']}"/>
    </linearGradient>
    <clipPath id="lang-bar-clip-{theme_name}">
      <rect x="40" y="68" width="430" height="11" rx="5.5"/>
    </clipPath>
  </defs>

  <!-- Outer Card -->
  <rect x="0.5" y="0.5" width="899" height="209" rx="16" fill="url(#langs-bg-{theme_name})" stroke="{t['border']}"/>

  <!-- Left Column: Most Used Languages -->
  <text x="40" y="46" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="16" font-weight="700" fill="{t['title']}">Most Used Languages</text>
  <rect x="374" y="30" width="96" height="20" rx="10" fill="{pill_bg}"/>
  <text x="422" y="43.5" text-anchor="middle" font-family="Consolas, ui-monospace, SFMono-Regular, Menlo, monospace" font-size="10.5" font-weight="600" fill="{pill_text}">live · code</text>

  <g clip-path="url(#lang-bar-clip-{theme_name})">
{bar_svg}
  </g>

{legend_svg}

  <!-- Vertical Divider -->
  <line x1="502" y1="30" x2="502" y2="180" stroke="{t['divider']}" stroke-width="1"/>

  <!-- Right Column: Engineering Focus -->
  <text x="532" y="46" font-family="Segoe UI, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif" font-size="16" font-weight="700" fill="{t['title']}">Engineering Focus</text>
{focus_svg}
</svg>
"""


def main() -> int:
    username = os.environ.get("GITHUB_USERNAME", "ebrahim-rabie").strip()
    token = resolve_token()

    repo_root = Path(__file__).resolve().parent.parent
    assets_dir = repo_root / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    user = fetch_github_stats(username, token)
    avatar_uri = fetch_avatar_data_uri(user.get("avatarUrl", ""))

    for theme_name in ("dark", "light"):
        stats_svg = render_svg(user, avatar_uri, theme_name)
        stats_path = assets_dir / f"stats-{theme_name}.svg"
        stats_path.write_text(stats_svg, encoding="utf-8")
        print(f"Wrote {stats_path} ({len(stats_svg):,} bytes)")

        langs_svg = render_langs_svg(user, theme_name)
        langs_path = assets_dir / f"langs-{theme_name}.svg"
        langs_path.write_text(langs_svg, encoding="utf-8")
        print(f"Wrote {langs_path} ({len(langs_svg):,} bytes)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
