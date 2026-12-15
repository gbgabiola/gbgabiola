"""Refresh the profile's selected public GitHub activity."""

import argparse
import html
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

START = "<!--START_SECTION:activity-->"
END = "<!--END_SECTION:activity-->"
LIMIT = 5
EMPTY = "_No matching public events in the available activity feed._"


def escape_markdown(value):
    """Keep API-provided labels on one line without interpreting markup."""
    value = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\\x60*_{}\[\]()#!|])", r"\\\1", value)


def render_event(event):
    """Return a safe Markdown entry, or None for unsupported events."""
    repository = event.get("repo", {})
    if not isinstance(repository, dict):
        return None
    repo = repository.get("name", "")
    if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return None
    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        return None
    kind = event.get("type")
    repo_link = f"[{escape_markdown(repo)}](https://github.com/{repo})"

    if kind in ("IssuesEvent", "PullRequestEvent", "IssueCommentEvent"):
        key = "pull_request" if kind == "PullRequestEvent" else "issue"
        item = payload.get(key, {})
        if not isinstance(item, dict):
            return None
        number = item.get("number")
        if type(number) is not int or number <= 0:
            return None
        is_pull_request = kind == "PullRequestEvent" or (
            kind == "IssueCommentEvent" and "pull_request" in item
        )
        resource = "pull" if is_pull_request else "issues"
        url = f"https://github.com/{repo}/{resource}/{number}"
        action = payload.get("action")
        if kind == "IssueCommentEvent":
            comment = payload.get("comment", {})
            if action not in ("created", "edited") or not isinstance(comment, dict):
                return None
            comment_id = comment.get("id")
            if type(comment_id) is int and comment_id > 0:
                url += f"#issuecomment-{comment_id}"
            verb = "Commented on"
            noun = "pull request" if is_pull_request else "issue"
        else:
            verbs = {"opened": "Opened", "reopened": "Reopened", "closed": "Closed"}
            if kind == "PullRequestEvent":
                verbs["merged"] = "Merged"  # Current events API payloads.
            verb = verbs.get(action)
            if verb is None:
                return None
            noun = "pull request" if kind == "PullRequestEvent" else "issue"
            if kind == "PullRequestEvent" and action == "closed" and item.get("merged") is True:
                verb = "Merged"
        return f"{verb} {noun} [#{number}]({url}) in {repo_link}."

    if kind == "ReleaseEvent" and payload.get("action") == "published":
        release = payload.get("release", {})
        if not isinstance(release, dict):
            return None
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not tag:
            return None
        label = escape_markdown(release.get("name") or tag)
        url = f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}"
        return f"Published release [{label}]({url}) in {repo_link}."
    return None


def fetch_activity(username, token=None):
    """Read at most 300 public events and return the five newest matches."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", username):
        raise ValueError("Invalid GitHub username")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-activity",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    matches = []
    for page in range(1, 4):
        request = Request(
            f"https://api.github.com/users/{username}/events/public?per_page=100&page={page}",
            headers=headers,
        )
        with urlopen(request, timeout=30) as response:
            events = json.load(response)
        if not isinstance(events, list) or any(not isinstance(event, dict) for event in events):
            raise ValueError("Unexpected GitHub events response")
        for event in events:
            line = render_event(event)
            if line is not None:
                created = event.get("created_at")
                matches.append((created if isinstance(created, str) else "", line))
        if len(events) < 100:
            break
    # The feed is only roughly chronological; ISO 8601 UTC timestamps sort as text.
    # The sort is stable, so ties and undated events keep the API's order.
    matches.sort(key=lambda match: match[0], reverse=True)
    return [line for _, line in matches[:LIMIT]]


def replace_activity(content, lines):
    """Replace only text between one correctly ordered pair of markers."""
    for marker in (START, END):
        if content.count(marker) != 1 or sum(line.strip() == marker for line in content.splitlines()) != 1:
            raise ValueError("README must contain exactly one standalone pair of activity markers")
    start = content.index(START) + len(START)
    end = content.index(END)
    if start >= end:
        raise ValueError("Activity markers are out of order")
    newline = "\r\n" if "\r\n" in content else "\n"
    body = newline.join(f"{index}. {line}" for index, line in enumerate(lines[:LIMIT], 1)) if lines else EMPTY
    return content[:start] + newline + body + newline + content[end:]


def update_readme(path, username, token=None):
    """Validate and fetch before atomically replacing a changed README."""
    path = Path(path)
    content = path.read_bytes().decode("utf-8")
    replace_activity(content, [])  # Validate markers before making API requests.
    updated = replace_activity(content, fetch_activity(username, token))
    if content == updated:
        return False
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(updated.encode("utf-8"))
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default="gbgabiola")
    parser.add_argument("--readme", type=Path, default=Path("README.md"))
    args = parser.parse_args(argv)
    try:
        changed = update_readme(args.readme, args.username, os.environ.get("GITHUB_TOKEN"))
    except (OSError, ValueError) as error:
        print(f"Activity update failed: {error}", file=sys.stderr)
        return 1
    print("Updated recent activity." if changed else "Recent activity is unchanged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
