#!/usr/bin/env python3
"""
Automatically fetch PRs submitted to other repositories via GitHub GraphQL Search API,
filter out awesome-list / curation submissions, sort by repository stars (high-impact first),
and update README.md & README_zh.md with curated open-source contributions.
"""

import json
import os
import re
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

# Configuration
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
GITHUB_USERNAME = os.environ.get("GITHUB_USERNAME", "urzeye")
README_TARGETS = [
    ("README.md", "en"),
    ("README_zh.md", "zh"),
]
MIN_STARS = 50          # Minimum repository stars to be considered notable
MAX_NOTABLE_REPOS = 4   # Maximum repositories shown before folding the rest

# GraphQL API endpoint
GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

SEARCH_QUERY = """
query($searchQuery: String!, $cursor: String) {
  search(query: $searchQuery, type: ISSUE, first: 100, after: $cursor) {
    issueCount
    nodes {
      ... on PullRequest {
        title
        url
        state
        createdAt
        changedFiles
        repository {
          nameWithOwner
          stargazerCount
          description
          primaryLanguage {
            name
          }
          owner {
            login
          }
        }
      }
    }
    pageInfo {
      hasNextPage
      endCursor
    }
  }
}
"""


def fetch_external_merged_prs() -> list[dict]:
    """Fetch all merged PRs submitted to external repositories."""
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Content-Type": "application/json",
    }

    search_str = f"type:pr author:{GITHUB_USERNAME} -user:{GITHUB_USERNAME} is:merged"
    all_prs = []
    cursor = None

    while True:
        variables = {"searchQuery": search_str, "cursor": cursor}
        payload = json.dumps({"query": SEARCH_QUERY, "variables": variables}).encode("utf-8")
        req = Request(GITHUB_GRAPHQL_URL, data=payload, headers=headers, method="POST")
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if "errors" in data:
            raise Exception(f"GraphQL errors: {data['errors']}")

        search_data = data["data"]["search"]
        nodes = search_data.get("nodes", [])

        for node in nodes:
            if node and node.get("repository"):
                if node["repository"]["owner"]["login"].lower() != GITHUB_USERNAME.lower():
                    all_prs.append(node)

        if not search_data["pageInfo"]["hasNextPage"]:
            break
        cursor = search_data["pageInfo"]["endCursor"]

    return all_prs


def is_curation_or_awesome_pr(pr: dict) -> bool:
    """Filter out awesome-lists, bookmark curations, and trivial index submissions."""
    repo = pr.get("repository", {})
    repo_name = repo.get("nameWithOwner", "").lower()
    repo_desc = (repo.get("description") or "").lower()
    title = pr.get("title", "").strip().lower()
    primary_lang = repo.get("primaryLanguage")

    curation_repo_keywords = [
        "awesome",
        "curated",
        "collection",
        "plugin-list",
        "awesome-plugins",
        "resource",
        "directory",
        "showcase",
        "bookmarks",
        "site-pack",
        "site-packs",
    ]
    if any(kw in repo_name for kw in curation_repo_keywords):
        return True

    curation_desc_keywords = [
        "curated list",
        "a curated",
        "collection of",
        "list of awesome",
        "awesome list",
        "useful resources",
    ]
    if any(kw in repo_desc for kw in curation_desc_keywords):
        return True

    curation_title_pattern = (
        r"^(add|curate:|docs:\s*add|feat:\s*add)\s+.*"
        r"(\bto\b|outline|plugin|list|readme|enhancement|table|collection)"
    )
    if re.search(curation_title_pattern, title, re.I):
        return True

    if (primary_lang is None or primary_lang.get("name") in ["Markdown", "HTML", "Text"]) and (
        "plugin" in repo_name or "harness" in repo_name or "list" in repo_name
    ):
        return True

    return False


def format_stars(star_count: int) -> str:
    """Format star counts nicely (e.g., 85.9k, 1.3k, 591)."""
    if star_count >= 1000:
        return f"⭐ {star_count / 1000:.1f}k"
    return f"⭐ {star_count}"


def truncate_title(title: str, max_len: int = 58) -> str:
    """Truncate a PR title cleanly on word boundaries when possible."""
    title = title.strip()
    if len(title) <= max_len:
        return title
    limit = max_len - 3
    cut = title[:limit]
    if title[limit:limit + 1] not in ("", " "):
        last_space = cut.rfind(" ")
        if last_space >= limit // 2:
            cut = cut[:last_space]
    return cut.rstrip(" ,;:-/(") + "..."


def render_table_rows(repos: list[dict], lang: str) -> list[str]:
    """Render Markdown table rows for a list of repository groups."""
    rows = []
    for repo_info in repos:
        repo_name = repo_info["name"]
        stars_str = format_stars(repo_info["stars"])
        prs = repo_info["prs"]
        latest_pr = prs[0]
        title = truncate_title(latest_pr["title"])
        url = latest_pr["url"]

        pr_count = len(prs)
        if pr_count > 1:
            extra_note = (
                f" *(+{pr_count - 1} more)*"
                if lang == "en"
                else f" *（另有 {pr_count - 1} 个 PR）*"
            )
        else:
            extra_note = ""

        rows.append(
            f"| [**{repo_name}**](https://github.com/{repo_name}) | {stars_str} | [{title}]({url}){extra_note} |"
        )
    return rows


def generate_markdown(all_external_prs: list[dict], lang: str = "en") -> str:
    """
    Generate a high-impact, concise Markdown section grouped by repository
    and sorted by repository stars (largest projects first).
    Only counts real code/docs PRs (excluding awesome-list curations).
    """
    meaningful_prs = [pr for pr in all_external_prs if not is_curation_or_awesome_pr(pr)]
    meaningful_pr_count = len(meaningful_prs)
    meaningful_repo_count = len(
        set(pr["repository"]["nameWithOwner"] for pr in meaningful_prs if pr.get("repository"))
    )

    repo_groups: dict[str, dict] = {}
    for pr in meaningful_prs:
        repo = pr.get("repository", {})
        repo_name = repo.get("nameWithOwner")
        if not repo_name:
            continue

        stars = repo.get("stargazerCount", 0)
        if stars < MIN_STARS:
            continue

        if repo_name not in repo_groups:
            repo_groups[repo_name] = {
                "name": repo_name,
                "stars": stars,
                "prs": [],
            }
        repo_groups[repo_name]["prs"].append(pr)

    sorted_repos = sorted(
        repo_groups.values(),
        key=lambda r: r["stars"],
        reverse=True,
    )

    lines = []
    if lang == "zh":
        lines.append(
            f"> 📊 累计向 **{meaningful_repo_count} 个外部开源项目** 贡献了 **{meaningful_pr_count} 个已合并 PR**。"
        )
    else:
        lines.append(
            f"> 📊 Contributed **{meaningful_pr_count} merged pull requests** across **{meaningful_repo_count} open-source repositories**."
        )
    lines.append("")

    if not sorted_repos:
        lines.append("暂无精选外部贡献。\n" if lang == "zh" else "No featured high-impact contributions yet.\n")
        return "\n".join(lines)

    header = (
        "| 项目 | Stars | 代表贡献 |"
        if lang == "zh"
        else "| Organization / Project | Stars | Key Contribution |"
    )
    divider = "|:---|:---:|:---|"

    featured = sorted_repos[:MAX_NOTABLE_REPOS]
    overflow = sorted_repos[MAX_NOTABLE_REPOS:]

    lines.append(header)
    lines.append(divider)
    lines.extend(render_table_rows(featured, lang))

    if overflow:
        summary_text = (
            f"查看更多外部贡献（+{len(overflow)} 个项目）"
            if lang == "zh"
            else f"More open-source contributions (+{len(overflow)} more)"
        )
        lines.append("")
        lines.append("<details>")
        lines.append(f"<summary>{summary_text}</summary>")
        lines.append("")
        lines.append(header)
        lines.append(divider)
        lines.extend(render_table_rows(overflow, lang))
        lines.append("")
        lines.append("</details>")

    search_query = quote_plus(f"type:pr author:{GITHUB_USERNAME} -user:{GITHUB_USERNAME} is:merged")
    all_prs_url = f"https://github.com/search?q={search_query}&type=pullrequests"
    link_text = (
        "在 GitHub 查看全部外部已合并 PR →"
        if lang == "zh"
        else "View all merged external PRs on GitHub →"
    )
    lines.append("")
    lines.append(f'<sub><a href="{all_prs_url}">{link_text}</a></sub>')
    lines.append("")
    return "\n".join(lines)


def update_readme(readme_path: str, markdown_content: str) -> bool:
    """Update the PR section in a target README file."""
    if not os.path.exists(readme_path):
        print(f"Skipping {readme_path} (file not found).")
        return False

    with open(readme_path, "r", encoding="utf-8") as f:
        readme = f.read()

    pattern = r"(<!-- PR_START -->).*?(<!-- PR_END -->)"
    replacement = f"\\1\n{markdown_content}\\2"

    new_readme, count = re.subn(pattern, replacement, readme, flags=re.DOTALL)

    if count == 0:
        print(f"Warning: PR placeholder region not found in {readme_path}")
        return False

    if new_readme == readme:
        print(f"{readme_path} unchanged, skipping update.")
        return False

    with open(readme_path, "w", encoding="utf-8") as f:
        f.write(new_readme)

    print(f"{readme_path} successfully updated.")
    return True


def main():
    if not GITHUB_TOKEN:
        raise Exception("GITHUB_TOKEN environment variable is not set")

    print(f"Fetching external PRs for {GITHUB_USERNAME} via GraphQL Search...")
    all_prs = fetch_external_merged_prs()
    print(f"Total external merged PRs fetched: {len(all_prs)}")

    for readme_path, lang in README_TARGETS:
        markdown = generate_markdown(all_prs, lang=lang)
        update_readme(readme_path, markdown)


if __name__ == "__main__":
    main()
