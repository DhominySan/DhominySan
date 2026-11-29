"""Generate bespoke SVG profile graphics from public and private GitHub data."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"

WEB_LANGUAGES = ("TypeScript", "CSS", "JavaScript", "HTML", "SCSS")
LANG_COLORS = {
    "TypeScript": "#38BDF8",
    "CSS": "#818CF8",
    "JavaScript": "#FBBF24",
    "HTML": "#FB7185",
    "SCSS": "#F472B6",
}

VIEWER_REPOS_QUERY = """
query($cursor: String) {
  viewer {
    id
    login
    name
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isPrivate
        isFork
        pushedAt
        primaryLanguage { name }
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name }
          }
        }
      }
    }
  }
}
"""

AUTHORED_COUNT_QUERY = """
query($emails: [String!], $cursor: String) {
  viewer {
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isPrivate
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 1, author: {emails: $emails}) {
                totalCount
              }
            }
          }
        }
      }
    }
  }
}
"""

REPO_RECENT_COMMITS_QUERY = """
query($owner: String!, $name: String!, $emails: [String!], $since: GitTimestamp!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(first: 100, author: {emails: $emails}, since: $since, after: $cursor) {
            pageInfo { hasNextPage endCursor }
            nodes {
              committedDate
            }
          }
        }
      }
    }
  }
}
"""

AUTHOR_EMAILS = ["thedhominy@gmail.com", "dhominymurillo@labbitspace.com"]


def get_token() -> str:
    """Resolve a GitHub token from environment variables or the gh CLI."""
    for env_var in ("GH_STATS_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        token = os.environ.get(env_var, "").strip()
        if token:
            return token

    res = subprocess.run(
        ["gh", "auth", "token"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def run_graphql(token: str, query: str, variables: dict | None = None) -> dict:
    """Execute a GitHub GraphQL request and return the parsed data payload."""
    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "DhominySan-Profile-Generator",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if body.get("errors"):
        raise RuntimeError(f"GraphQL error: {body['errors']}")
    return body["data"]


def fetch_all_repos(token: str) -> tuple[str, str, str, list[dict]]:
    """Fetch viewer identity and all owned repositories across pages."""
    repos: list[dict] = []
    cursor = None
    viewer_id = ""
    login = ""
    name = ""

    while True:
        data = run_graphql(token, VIEWER_REPOS_QUERY, {"cursor": cursor})["viewer"]
        viewer_id = data["id"]
        login = data["login"]
        name = data.get("name") or login
        conn = data["repositories"]
        repos.extend(conn["nodes"])
        if not conn["pageInfo"]["hasNextPage"]:
            break
        cursor = conn["pageInfo"]["endCursor"]

    return viewer_id, login, name, repos


def fetch_authored_commit_totals(token: str, emails: list[str]) -> tuple[int, int, int]:
    """Count authored commits across all owned repositories split by visibility."""
    public_commits = 0
    private_commits = 0
    cursor = None

    while True:
        data = run_graphql(
            token, AUTHORED_COUNT_QUERY, {"emails": emails, "cursor": cursor}
        )["viewer"]
        conn = data["repositories"]
        for repo in conn["nodes"]:
            ref = repo.get("defaultBranchRef")
            target = ref.get("target") if ref else None
            count = (target or {}).get("history", {}).get("totalCount", 0)
            if repo["isPrivate"]:
                private_commits += count
            else:
                public_commits += count
        if not conn["pageInfo"]["hasNextPage"]:
            break
        cursor = conn["pageInfo"]["endCursor"]

    return public_commits + private_commits, public_commits, private_commits


def fetch_recent_daily_commits(
    token: str, login: str, emails: list[str], repos: list[dict], since_iso: str
) -> Counter[str]:
    """Collect authored commit dates since `since_iso` for recently pushed repos."""
    daily: Counter[str] = Counter()
    for repo in repos:
        pushed_at = repo.get("pushedAt") or ""
        if pushed_at < since_iso:
            continue

        cursor = None
        while True:
            resp = run_graphql(
                token,
                REPO_RECENT_COMMITS_QUERY,
                {
                    "owner": login,
                    "name": repo["name"],
                    "emails": emails,
                    "since": since_iso,
                    "cursor": cursor,
                },
            )
            ref = (resp.get("repository") or {}).get("defaultBranchRef")
            if not ref or not ref.get("target"):
                break
            hist = ref["target"]["history"]
            for node in hist["nodes"]:
                daily[node["committedDate"][:10]] += 1
            if not hist["pageInfo"]["hasNextPage"]:
                break
            cursor = hist["pageInfo"]["endCursor"]

    return daily


def compute_web_languages(repos: list[dict]) -> tuple[int, list[tuple[str, int, float]]]:
    """Aggregate byte counts for web languages across web-oriented repositories."""
    web_repo_count = 0
    lang_bytes: Counter[str] = Counter()
    web_set = set(WEB_LANGUAGES)

    for repo in repos:
        primary = (repo.get("primaryLanguage") or {}).get("name")
        edges = (repo.get("languages") or {}).get("edges") or []
        repo_langs = {edge["node"]["name"] for edge in edges}
        if primary in web_set or ("TypeScript" in repo_langs and "HTML" in repo_langs):
            web_repo_count += 1
            for edge in edges:
                lname = edge["node"]["name"]
                if lname in web_set:
                    lang_bytes[lname] += edge["size"]

    total = sum(lang_bytes.values()) or 1
    breakdown = [
        (lang, size, (size / total) * 100.0)
        for lang, size in lang_bytes.most_common(5)
    ]
    return web_repo_count, breakdown


def compute_streaks(daily: Counter[str], start_date: datetime, end_date: datetime) -> tuple[int, int]:
    """Return (longest_streak, active_days) within [start_date, end_date]."""
    longest = 0
    current = 0
    active_days = 0
    cursor = start_date.date()
    end_d = end_date.date()

    while cursor <= end_d:
        count = daily.get(cursor.isoformat(), 0)
        if count > 0:
            active_days += 1
            current += 1
            longest = max(longest, current)
        else:
            current = 0
        cursor += timedelta(days=1)

    return longest, active_days


def build_monthly_series(daily: Counter[str], end_date: datetime) -> list[tuple[str, int]]:
    """Build 12 monthly commit totals ending at `end_date`'s month."""
    months: list[tuple[int, int]] = []
    year, month = end_date.year, end_date.month
    for _ in range(12):
        months.append((year, month))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    months.reverse()

    by_ym: Counter[str] = Counter()
    for day_str, count in daily.items():
        by_ym[day_str[:7]] += count

    labels = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"]
    return [(labels[m - 1], by_ym.get(f"{y:04d}-{m:02d}", 0)) for y, m in months]


def render_header_svg(name: str, total_repos: int, total_commits: int) -> str:
    """Render the custom profile header banner SVG."""
    display_name = escape(name.upper())
    return f"""<svg width="860" height="220" viewBox="0 0 860 220" fill="none" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="860" y2="220" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#090D16"/>
      <stop offset="55%" stop-color="#0D1424"/>
      <stop offset="100%" stop-color="#0A101D"/>
    </linearGradient>
    <radialGradient id="glowLeft" cx="0" cy="0" r="1" gradientUnits="userSpaceOnUse" gradientTransform="translate(120 40) rotate(35) scale(340 200)">
      <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#38BDF8" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glowRight" cx="0" cy="0" r="1" gradientUnits="userSpaceOnUse" gradientTransform="translate(760 190) rotate(-140) scale(320 200)">
      <stop offset="0%" stop-color="#818CF8" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#818CF8" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="accentLine" x1="36" y1="0" x2="540" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#38BDF8"/>
      <stop offset="50%" stop-color="#818CF8"/>
      <stop offset="100%" stop-color="#34D399"/>
    </linearGradient>
    <pattern id="dotGrid" width="20" height="20" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1" fill="#334155" fill-opacity="0.35"/>
    </pattern>
  </defs>

  <rect width="860" height="220" rx="14" fill="url(#bgGrad)"/>
  <rect width="860" height="220" rx="14" fill="url(#dotGrid)"/>
  <rect width="860" height="220" rx="14" fill="url(#glowLeft)"/>
  <rect width="860" height="220" rx="14" fill="url(#glowRight)"/>
  <rect x="0.5" y="0.5" width="859" height="219" rx="13.5" stroke="#1E293B"/>

  <!-- Top window bar -->
  <circle cx="34" cy="28" r="4.5" fill="#F43F5E" fill-opacity="0.85"/>
  <circle cx="50" cy="28" r="4.5" fill="#F59E0B" fill-opacity="0.85"/>
  <circle cx="66" cy="28" r="4.5" fill="#10B981" fill-opacity="0.85"/>
  <text x="86" y="32" fill="#64748B" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="11.5">~/DhominySan/profile.tsx</text>

  <!-- Live status badge -->
  <rect x="614" y="16" width="214" height="24" rx="12" fill="#0F172A" stroke="#1E293B"/>
  <circle cx="630" cy="28" r="4" fill="#34D399">
    <animate attributeName="opacity" values="1;0.35;1" dur="2.2s" repeatCount="indefinite"/>
  </circle>
  <text x="641" y="32" fill="#CBD5E1" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="10.5" font-weight="600" letter-spacing="0.4">BUILDING FOR THE WEB</text>

  <line x1="24" y1="48" x2="836" y2="48" stroke="#1E293B" stroke-opacity="0.8"/>

  <!-- Hero identity -->
  <text x="36" y="100" fill="#F8FAFC" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, sans-serif" font-size="36" font-weight="800" letter-spacing="-0.6">{display_name}</text>
  <text x="36" y="129" fill="url(#accentLine)" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, sans-serif" font-size="16" font-weight="700">Web Developer  ·  React 19  ·  TypeScript  ·  Tailwind CSS</text>
  <text x="36" y="156" fill="#94A3B8" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, Roboto, sans-serif" font-size="13.5">Engineering responsive web apps, interactive product UIs, and high-converting landing pages.</text>

  <!-- Bottom pills -->
  <g font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="11.5" font-weight="600">
    <rect x="36" y="174" width="165" height="28" rx="7" fill="#111827" stroke="#1E293B"/>
    <text x="50" y="192" fill="#38BDF8">{total_repos} Repositories</text>

    <rect x="211" y="174" width="196" height="28" rx="7" fill="#111827" stroke="#1E293B"/>
    <text x="225" y="192" fill="#34D399">{total_commits:,} Authored Commits</text>

    <rect x="417" y="174" width="212" height="28" rx="7" fill="#111827" stroke="#1E293B"/>
    <text x="431" y="192" fill="#A5B4FC">Maceió, Brazil · UTC-3</text>
  </g>
</svg>
"""


def render_dashboard_svg(
    total_commits: int,
    public_commits: int,
    private_commits: int,
    commits_52w: int,
    total_repos: int,
    public_repos: int,
    private_repos: int,
    active_days: int,
    best_streak: int,
    monthly: list[tuple[str, int]],
    web_repo_count: int,
    web_langs: list[tuple[str, int, float]],
) -> str:
    """Render the two-panel engineering stats & web stack dashboard SVG."""
    priv_pct = (private_commits / total_commits * 100.0) if total_commits else 0.0

    # 12-month mini bar chart geometry (left panel bottom)
    max_m = max((v for _, v in monthly), default=1) or 1
    bars_svg = []
    bar_x0 = 40
    bar_step = 30
    max_h = 46
    base_y = 285
    for idx, (lbl, val) in enumerate(monthly):
        x = bar_x0 + idx * bar_step
        h = max(4, round((val / max_m) * max_h)) if val > 0 else 3
        y = base_y - h
        fill = "#38BDF8" if val >= max_m * 0.6 else ("#0284C7" if val > 0 else "#1E293B")
        val_txt = f'<text x="{x + 9}" y="{y - 4}" text-anchor="middle" fill="#64748B" font-family="ui-monospace, monospace" font-size="8.5">{val}</text>' if val > 0 else ""
        bars_svg.append(
            f'{val_txt}'
            f'<rect x="{x}" y="{y}" width="18" height="{h}" rx="3" fill="{fill}"/>'
            f'<text x="{x + 9}" y="{base_y + 13}" text-anchor="middle" fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">{lbl}</text>'
        )

    # Stacked bar & language rows (right panel)
    stacked_svg = []
    rows_svg = []
    stack_x = 464.0
    stack_w = 356.0
    for idx, (lang, size, pct) in enumerate(web_langs):
        color = LANG_COLORS.get(lang, "#94A3B8")
        seg_w = max(2.0, stack_w * (pct / 100.0))
        if idx == len(web_langs) - 1:
            seg_w = (464.0 + stack_w) - stack_x
        stacked_svg.append(
            f'<rect x="{stack_x:.1f}" y="82" width="{seg_w:.1f}" height="10" fill="{color}"/>'
        )
        stack_x += seg_w

        row_y = 114 + idx * 31
        kb = size / 1024.0
        vol = f"{kb / 1024:.2f} MB" if kb >= 1024 else f"{kb:.0f} KB"
        bar_fill_w = max(6.0, 136.0 * (pct / 100.0))
        rows_svg.append(
            f'<circle cx="470" cy="{row_y}" r="4.5" fill="{color}"/>'
            f'<text x="483" y="{row_y + 4}" fill="#E2E8F0" font-family="-apple-system, BlinkMacSystemFont, \'Segoe UI\', sans-serif" font-size="12.5" font-weight="600">{escape(lang)}</text>'
            f'<rect x="568" y="{row_y - 4}" width="136" height="7" rx="3.5" fill="#172033"/>'
            f'<rect x="568" y="{row_y - 4}" width="{bar_fill_w:.1f}" height="7" rx="3.5" fill="{color}"/>'
            f'<text x="820" y="{row_y + 4}" text-anchor="end" fill="#94A3B8" font-family="ui-monospace, monospace" font-size="11">{pct:.1f}% · {vol}</text>'
        )

    return f"""<svg width="860" height="325" viewBox="0 0 860 325" fill="none" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <clipPath id="stackClip">
      <rect x="464" y="82" width="356" height="10" rx="5"/>
    </clipPath>
  </defs>

  <rect width="860" height="325" rx="14" fill="#090D16"/>
  <rect x="0.5" y="0.5" width="859" height="324" rx="13.5" stroke="#1E293B"/>

  <!-- Left Card: Commits & Repositories -->
  <rect x="18" y="18" width="406" height="289" rx="10" fill="#0F1623" stroke="#1E293B"/>
  <text x="36" y="42" fill="#94A3B8" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="10.5" font-weight="700" letter-spacing="0.8">COMMITS &amp; REPOS (PUBLIC + PRIVATE)</text>

  <!-- Private share pill -->
  <rect x="276" y="27" width="132" height="22" rx="11" fill="#111C2E" stroke="#1E3A5F"/>
  <text x="342" y="42" text-anchor="middle" fill="#38BDF8" font-family="ui-monospace, monospace" font-size="10" font-weight="600">{priv_pct:.0f}% Private Repos</text>

  <!-- 2x2 KPI tiles -->
  <rect x="36" y="58" width="178" height="62" rx="8" fill="#131C2E" stroke="#1E293B"/>
  <text x="48" y="77" fill="#64748B" font-family="-apple-system, sans-serif" font-size="11" font-weight="600">Authored Commits</text>
  <text x="48" y="106" fill="#F8FAFC" font-family="-apple-system, sans-serif" font-size="23" font-weight="800">{total_commits:,}</text>
  <text x="202" y="106" text-anchor="end" fill="#64748B" font-family="ui-monospace, monospace" font-size="10">{private_commits:,} priv</text>

  <rect x="228" y="58" width="178" height="62" rx="8" fill="#131C2E" stroke="#1E293B"/>
  <text x="240" y="77" fill="#64748B" font-family="-apple-system, sans-serif" font-size="11" font-weight="600">Last 52 Weeks</text>
  <text x="240" y="106" fill="#38BDF8" font-family="-apple-system, sans-serif" font-size="23" font-weight="800">{commits_52w:,}</text>
  <text x="394" y="106" text-anchor="end" fill="#64748B" font-family="ui-monospace, monospace" font-size="10">{active_days}d active</text>

  <rect x="36" y="130" width="178" height="62" rx="8" fill="#131C2E" stroke="#1E293B"/>
  <text x="48" y="149" fill="#64748B" font-family="-apple-system, sans-serif" font-size="11" font-weight="600">Repositories</text>
  <text x="48" y="178" fill="#F8FAFC" font-family="-apple-system, sans-serif" font-size="23" font-weight="800">{total_repos}</text>
  <text x="202" y="178" text-anchor="end" fill="#64748B" font-family="ui-monospace, monospace" font-size="10">{public_repos} pub · {private_repos} priv</text>

  <rect x="228" y="130" width="178" height="62" rx="8" fill="#131C2E" stroke="#1E293B"/>
  <text x="240" y="149" fill="#64748B" font-family="-apple-system, sans-serif" font-size="11" font-weight="600">Best Streak (52w)</text>
  <text x="240" y="178" fill="#34D399" font-family="-apple-system, sans-serif" font-size="23" font-weight="800">{best_streak} days</text>

  <!-- Monthly Velocity Chart -->
  <text x="36" y="216" fill="#64748B" font-family="ui-monospace, monospace" font-size="10" font-weight="600">12-MONTH COMMIT VELOCITY</text>
  {''.join(bars_svg)}

  <!-- Right Card: Web Stack Footprint -->
  <rect x="440" y="18" width="402" height="289" rx="10" fill="#0F1623" stroke="#1E293B"/>
  <text x="464" y="42" fill="#94A3B8" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="10.5" font-weight="700" letter-spacing="0.8">WEB STACK FOOTPRINT</text>
  <text x="464" y="64" fill="#64748B" font-family="-apple-system, sans-serif" font-size="11.5">Codebase distribution across {web_repo_count} Web &amp; Full-Stack repositories</text>

  <g clip-path="url(#stackClip)">
    {''.join(stacked_svg)}
  </g>

  {''.join(rows_svg)}

  <line x1="464" y1="264" x2="820" y2="264" stroke="#1E293B"/>
  <text x="464" y="286" fill="#64748B" font-family="ui-monospace, monospace" font-size="10">Also built with: C# · Unity · GameMaker · Python · Java · C</text>
</svg>
"""


def render_heatmap_svg(
    daily: Counter[str],
    start_sunday: datetime,
    end_date: datetime,
    commits_52w: int,
    active_days: int,
    updated_at: datetime,
) -> str:
    """Render a 52-week contribution heatmap SVG including private repository commits."""
    max_day = max(daily.values(), default=0)

    def cell_color(count: int) -> tuple[str, str]:
        if count <= 0:
            return "#141B29", "#1E293B"
        if count <= 2:
            return "#0E445A", "#155E75"
        if count <= 5:
            return "#0284C7", "#0EA5E9"
        if count <= 11:
            return "#38BDF8", "#7DD3FC"
        return "#34D399", "#6EE7B7"

    cells_svg = []
    month_labels_svg = []
    last_month = None
    cell_size = 11.5
    gap = 3.2
    x0 = 42.0
    y0 = 58.0

    for week in range(53):
        week_date = start_sunday + timedelta(weeks=week)
        if week_date.month != last_month and week < 51:
            last_month = week_date.month
            mx = x0 + week * (cell_size + gap)
            month_labels_svg.append(
                f'<text x="{mx:.1f}" y="47" fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">{week_date.strftime("%b")}</text>'
            )

        for dow in range(7):
            d = week_date + timedelta(days=dow)
            if d.date() > end_date.date():
                continue
            count = daily.get(d.date().isoformat(), 0)
            fill, stroke = cell_color(count)
            cx = x0 + week * (cell_size + gap)
            cy = y0 + dow * (cell_size + gap)
            cells_svg.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="{cell_size}" height="{cell_size}" rx="2.5" fill="{fill}" stroke="{stroke}" stroke-width="0.6">'
                f'<title>{d.date().isoformat()}: {count} commits</title></rect>'
            )

    legend_colors = ["#141B29", "#0E445A", "#0284C7", "#38BDF8", "#34D399"]
    legend_svg = [
        f'<rect x="{744 + i * 15}" y="169" width="11" height="11" rx="2" fill="{c}" stroke="#1E293B" stroke-width="0.6"/>'
        for i, c in enumerate(legend_colors)
    ]

    return f"""<svg width="860" height="198" viewBox="0 0 860 198" fill="none" xmlns="http://www.w3.org/2000/svg">
  <rect width="860" height="198" rx="14" fill="#090D16"/>
  <rect x="0.5" y="0.5" width="859" height="197" rx="13.5" stroke="#1E293B"/>

  <text x="24" y="28" fill="#94A3B8" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="10.5" font-weight="700" letter-spacing="0.8">52-WEEK CONTRIBUTION HEATMAP (PUBLIC + PRIVATE)</text>
  <text x="836" y="28" text-anchor="end" fill="#CBD5E1" font-family="ui-monospace, monospace" font-size="10.5">{commits_52w:,} commits  ·  {active_days} active days  ·  Peak: {max_day}/day</text>

  {''.join(month_labels_svg)}

  <g fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">
    <text x="16" y="81">Mon</text>
    <text x="16" y="110">Wed</text>
    <text x="16" y="140">Fri</text>
  </g>

  {''.join(cells_svg)}

  <text x="24" y="178" fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">Includes private repository commit history · Updated {updated_at.strftime("%Y-%m-%d %H:%M UTC")}</text>
  <text x="714" y="178" fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">Less</text>
  {''.join(legend_svg)}
  <text x="824" y="178" fill="#64748B" font-family="ui-monospace, monospace" font-size="9.5">More</text>
</svg>
"""


def main() -> None:
    """Fetch GitHub metrics and write SVG assets to disk."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    token = get_token()

    viewer_id, login, name, repos = fetch_all_repos(token)
    total_repos = len(repos)
    public_repos = sum(1 for r in repos if not r["isPrivate"])
    private_repos = total_repos - public_repos

    total_commits, public_commits, private_commits = fetch_authored_commit_totals(
        token, AUTHOR_EMAILS
    )

    now = datetime.now(timezone.utc)
    # Align heatmap start to the Sunday 52 weeks before the current week's Sunday
    days_since_sunday = (now.weekday() + 1) % 7
    current_sunday = (now - timedelta(days=days_since_sunday)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start_sunday = current_sunday - timedelta(weeks=52)
    since_iso = start_sunday.strftime("%Y-%m-%dT00:00:00Z")

    daily = fetch_recent_daily_commits(token, login, AUTHOR_EMAILS, repos, since_iso)
    commits_52w = sum(daily.values())
    best_streak, active_days = compute_streaks(daily, start_sunday, now)
    monthly = build_monthly_series(daily, now)
    web_repo_count, web_langs = compute_web_languages(repos)

    (ASSETS_DIR / "header.svg").write_text(
        render_header_svg(name, total_repos, total_commits), encoding="utf-8"
    )
    (ASSETS_DIR / "stats-dashboard.svg").write_text(
        render_dashboard_svg(
            total_commits=total_commits,
            public_commits=public_commits,
            private_commits=private_commits,
            commits_52w=commits_52w,
            total_repos=total_repos,
            public_repos=public_repos,
            private_repos=private_repos,
            active_days=active_days,
            best_streak=best_streak,
            monthly=monthly,
            web_repo_count=web_repo_count,
            web_langs=web_langs,
        ),
        encoding="utf-8",
    )
    (ASSETS_DIR / "contribution-heatmap.svg").write_text(
        render_heatmap_svg(
            daily=daily,
            start_sunday=start_sunday,
            end_date=now,
            commits_52w=commits_52w,
            active_days=active_days,
            updated_at=now,
        ),
        encoding="utf-8",
    )

    print(
        f"Generated SVGs for {login}: {total_repos} repos ({private_repos} private), "
        f"{total_commits} authored commits, {commits_52w} in last 52w."
    )


if __name__ == "__main__":
    main()
