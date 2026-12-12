"""Picks up new GitHub issues (new stories may arrive during the run)."""
from __future__ import annotations

import json
import os
import urllib.request


def open_issues(slug: str, token: str | None = None) -> list[dict]:
    if not slug:
        return []
    token = token or os.environ.get("GITHUB_TOKEN", "")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}/issues?state=open&per_page=50&sort=created&direction=asc",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "loomline-factory",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            items = json.loads(r.read())
    except Exception:  # noqa: BLE001 - try again next poll
        return []
    return [{"number": i["number"], "title": i["title"], "body": i.get("body") or ""}
            for i in items if "pull_request" not in i]


def comment(slug: str, number: int, body: str, token: str | None = None) -> None:
    token = token or os.environ.get("GITHUB_TOKEN", "")
    if not (slug and token):
        return
    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}/issues/{number}/comments",
        data=json.dumps({"body": body}).encode(), method="POST",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "loomline-factory",
                 "Authorization": f"Bearer {token}"})
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except Exception:  # noqa: BLE001
        pass
