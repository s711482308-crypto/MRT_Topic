"""Verify/read the project's private skills source without a local checkout."""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ReadError(Exception):
    pass


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--path", help="Read a single file at the verified cloud commit")
    selection.add_argument("--list", action="store_true", help="List file paths and blob IDs at the verified commit")
    args = parser.parse_args()
    codex_directory = Path(__file__).resolve().parent.parent
    config = json.loads((codex_directory / "remote-skills.json").read_text(encoding="utf-8"))
    repository = config["repository"]
    expected_login = config["expected_login"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ReadError("Invalid configured repository")
    if (config.get("transport") != "https://api.github.com"
            or config.get("require_private") is not True
            or config.get("read_only") is not True
            or config.get("local_source_cache") is not False):
        raise ReadError("The private, read-only, no-cache configuration is required")

    environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")
    try:
        credential_result = subprocess.run(
            ["git", "-c", "credential.interactive=false", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True, text=True, timeout=20,
            cwd=codex_directory, env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ReadError("Existing GitHub credentials could not be read") from None
    credentials = dict(line.split("=", 1) for line in credential_result.stdout.splitlines() if "=" in line)
    token = credentials.get("password")
    if credential_result.returncode or not token:
        raise ReadError("No usable existing GitHub credential; no login was attempted")
    opener = build_opener(NoRedirects())

    def get_json(api_path):
        request = Request(
            "https://api.github.com" + api_path,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "private-skills-reader",
            },
            method="GET",
        )
        try:
            with opener.open(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as error:
            raise ReadError(f"GitHub read failed (HTTP {error.code}); redirects are disabled") from None
        except (URLError, TimeoutError):
            raise ReadError("GitHub could not be reached") from None

    login = get_json("/user")["login"]
    if login.lower() != expected_login.lower():
        raise ReadError(f"Account mismatch: expected {expected_login}, received {login}")
    repo = get_json("/repos/" + repository)
    if repo["full_name"].lower() != repository.lower() or repo.get("private") is not True:
        raise ReadError("The repository identity or private status does not match")
    commit = get_json("/repos/" + repository + "/commits/" + quote(repo["default_branch"], safe=""))["sha"]

    def read_file(path):
        if not path or "\\" in path or any(part in ("", ".", "..") for part in path.split("/")):
            raise ReadError("Use a relative file path inside the cloud repository")
        result = get_json("/repos/" + repository + "/contents/" + quote(path, safe="/") + "?ref=" + commit)
        if not isinstance(result, dict) or result.get("type") != "file" or result.get("encoding") != "base64":
            raise ReadError("The requested path is not a readable file")
        content = base64.b64decode(result["content"])
        return content, {"path": path, "bytes": len(content), "blob_sha": result["sha"]}

    if args.path:
        content, _ = read_file(args.path)
        sys.stdout.buffer.write(content)
    elif args.list:
        tree = get_json("/repos/" + repository + "/git/trees/" + commit + "?recursive=1")
        if tree.get("truncated") is not False:
            raise ReadError("GitHub did not return the complete file tree")
        print(json.dumps({
            "repository": repo["full_name"],
            "default_branch": repo["default_branch"],
            "commit": commit,
            "files": [
                {"path": item["path"], "blob_sha": item["sha"]} for item in tree["tree"]
                if item["type"] == "blob"
            ],
        }, ensure_ascii=False, indent=2))
    else:
        files = [read_file(path)[1] for path in ("README.md", "install.ps1")]
        print(json.dumps({
            "authenticated_login": login,
            "repository": repo["full_name"],
            "private": repo["private"],
            "default_branch": repo["default_branch"],
            "commit": commit,
            "transport": "https://api.github.com",
            "http_method": "GET",
            "local_source_cache": False,
            "readable_files": files,
        }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ReadError, KeyError, ValueError, OSError) as error:
        message = str(error) if isinstance(error, ReadError) else "Local configuration or response could not be read"
        print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
