#!/usr/bin/env python3
"""Verify outbound-only GitMCP reads against an explicitly named public repo.

Uses only Python's standard library. Does not inspect a checkout, environment,
Git remotes, credentials or MCP roots; prints a bounded JSON evidence transcript.
"""

import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

ENDPOINT = "https://gitmcp.io/docs"
PROTOCOL_VERSION = "2025-03-26"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("Unexpected endpoint redirect; no redirected request sent")


class Probe:
    def __init__(self):
        # Do not inherit a proxy URL or proxy credentials from the environment.
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )
        self.session_id = None
        self.protocol_version = None
        self.next_id = 1
        self.requests = []

    def send(self, method, params=None, notification=False):
        payload = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self.next_id
            self.next_id += 1
        if params is not None:
            payload["params"] = params
        headers = {
            "User-Agent": "codex/1.0",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["MCP-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        entry = {"url": ENDPOINT, "json": payload, "header_names": sorted(headers)}
        self.requests.append(entry)
        request = urllib.request.Request(
            ENDPOINT,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                entry["http_status"] = response.status
                entry["content_type"] = response.headers.get("Content-Type", "")
                if response.headers.get("MCP-Session-Id"):
                    self.session_id = response.headers["MCP-Session-Id"]
                if notification:
                    return None
                if "text/event-stream" in entry["content_type"]:
                    message = self.read_sse(response, payload["id"])
                else:
                    message = json.load(response)
        except urllib.error.HTTPError as error:
            entry["http_status"] = error.code
            raise RuntimeError(f"{method}: HTTP {error.code}") from error
        if message.get("id") != payload["id"]:
            raise RuntimeError(f"{method}: response ID did not match the request")
        if "error" in message:
            entry["rpc_error"] = message["error"]
            raise RuntimeError(f"{method}: JSON-RPC error {message['error']}")
        return message["result"]

    @staticmethod
    def read_sse(response, request_id):
        data = []
        for raw_line in response:
            line = raw_line.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif not line and data:
                message = json.loads("\n".join(data))
                data = []
                if message.get("id") == request_id:
                    return message
        if data:
            message = json.loads("\n".join(data))
            if message.get("id") == request_id:
                return message
        raise RuntimeError("SSE stream ended without a matching JSON-RPC response")

    def call(self, name, arguments):
        result = self.send("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(
            item.get("text", "")
            for item in result.get("content", [])
            if item.get("type") == "text"
        )
        return result, text


def evidence(result, text, markers):
    missing = [marker for marker in markers if marker.casefold() not in text.casefold()]
    first_match = next(
        (text.casefold().find(marker.casefold()) for marker in markers if marker.casefold() in text.casefold()),
        0,
    )
    return {
        "verified": not result.get("isError", False) and not missing and len(text) > 80,
        "tool_is_error": bool(result.get("isError", False)),
        "text_characters": len(text),
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "required_markers": markers,
        "missing_markers": missing,
        "excerpt": text[max(0, first_match - 20):first_match + 100].strip(),
    }


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="External public owner/repo")
    parser.add_argument("--query", required=True, help="Public technical code-search query")
    parser.add_argument("--doc-marker", action="append", required=True)
    parser.add_argument("--ref", required=True, help="External repo branch, tag or commit")
    parser.add_argument("--doc-path", default="README.md", help="Public repo-relative documentation path")
    parser.add_argument("--code-path", required=True, help="Public repo-relative source path")
    parser.add_argument("--code-marker", action="append", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+", args.repository):
        parser.error("repository must be a public owner/repo identifier")
    for label, value in (("ref", args.ref), ("doc-path", args.doc_path), ("code-path", args.code_path)):
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", value) or any(
            part in ("", ".", "..") for part in value.split("/")
        ):
            parser.error(f"{label} must be a relative public GitHub path without traversal")
    return args


def main():
    args = parse_arguments()
    owner, repo = args.repository.split("/")
    source_url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/{args.ref}/{args.code_path}"
    )
    documentation_url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/{args.ref}/{args.doc_path}"
    )
    probe = Probe()
    report = {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "endpoint": ENDPOINT,
        "repository": args.repository,
        "source_url": source_url,
        "outbound_policy": {
            "authentication_headers": False,
            "roots_capability": False,
            "reads_local_repository": False,
            "starts_listener_or_deployment": False,
            "request_content": "Explicit public identifiers, query, URL and protocol metadata only",
        },
        "requests": probe.requests,
    }
    try:
        initialized = probe.send("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "gitmcp-verification", "version": "1.0"},
        })
        probe.protocol_version = initialized["protocolVersion"]
        report["server"] = {
            "protocol_version": probe.protocol_version,
            "info": initialized.get("serverInfo"),
            "session_id_present": bool(probe.session_id),
        }
        probe.send("notifications/initialized", notification=True)
        tools = probe.send("tools/list", {})
        tool_names = [tool["name"] for tool in tools.get("tools", [])]
        report["tool_names"] = tool_names
        for required in ("fetch_generic_documentation", "fetch_generic_url_content"):
            if required not in tool_names:
                raise RuntimeError(f"Required tool is unavailable: {required}")
        index, index_text = probe.call(
            "fetch_generic_documentation", {"owner": owner, "repo": repo}
        )
        report["documentation_index"] = evidence(index, index_text, [args.repository])
        document, document_text = probe.call(
            "fetch_generic_url_content", {"url": documentation_url}
        )
        report["documentation"] = evidence(document, document_text, args.doc_marker)
        report["documentation"]["source"] = documentation_url
        if "search_generic_code" in tool_names:
            try:
                search, search_text = probe.call("search_generic_code", {
                    "owner": owner, "repo": repo, "query": args.query, "page": 1,
                })
                search_summary = evidence(search, search_text, [f"github.com/{owner}/{repo}/"])
                report["code_search"] = search_summary
                # A message containing the repo name alone does not prove a match.
                search_summary["verified"] = search_summary["verified"] and bool(
                    re.search(rf"https://github\.com/{re.escape(owner)}/{re.escape(repo)}/(?:blob|tree)/", search_text)
                )
            except (KeyError, ValueError, RuntimeError, OSError) as error:
                report["code_search"] = {"verified": False, "reason": str(error)}
        else:
            report["code_search"] = {"verified": False, "reason": "Tool not listed"}
        source, source_text = probe.call("fetch_generic_url_content", {"url": source_url})
        report["source_read"] = evidence(source, source_text, args.code_marker)
        report["source_read"]["source"] = source_url
        passed = report["documentation"]["verified"] and report["source_read"]["verified"]
        report["status"] = "passed" if passed else "failed_content_verification"
        if passed and not report["code_search"]["verified"]:
            report["status"] = "passed_with_code_search_unavailable_or_unconfirmed"
    except (KeyError, ValueError, RuntimeError, OSError) as error:
        report["status"] = "failed"
        report["error"] = str(error)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"].startswith("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
