"""
test_client.py — DevOps MCP Hub demo client.

Simulates an AI assistant debugging a failing deployment by calling all 3
tool categories in sequence: Prometheus triage → Kubernetes logs → GitHub PR.

Usage:
    # Terminal 1 — start the server in HTTP mode
    python server.py --http

    # Terminal 2 — run this client
    python test_client.py
"""

import asyncio
import json
import os
import sys
from config import load_config as _load_config
# ── MCP client imports ────────────────────────────────────────────────────────
try:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
except ImportError:
    print("❌  MCP SDK not found. Run:  pip install mcp")
    sys.exit(1)


SERVER_URL = "http://127.0.0.1:8000/mcp"

# ── Helpers ───────────────────────────────────────────────────────────────────

def section(title: str) -> None:
    print()
    print("─" * 60)
    print(f"  {title}")
    print("─" * 60)


def pretty(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


# ── Demo workflow ─────────────────────────────────────────────────────────────

async def debug_failing_deployment() -> None:
    print()
    print("╔══════════════════════════════════════════════════════════╗")
    print("║       🤖  DevOps MCP Hub — Deployment Debug Demo        ║")
    print("╚══════════════════════════════════════════════════════════╝")
    print(f"  Connecting to server at {SERVER_URL} ...")

    async with streamablehttp_client(SERVER_URL) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # ── List available tools ──────────────────────────────────
            tools_resp = await session.list_tools()
            tool_names = [t.name for t in tools_resp.tools]
            section(f"📋  Available tools ({len(tool_names)})")
            for name in tool_names:
                print(f"    ✓  {name}")

            # ─────────────────────────────────────────────────────────
            # STEP 1: Prometheus — system health snapshot
            # ─────────────────────────────────────────────────────────
            section("📊  STEP 1 — Prometheus: CPU & Error Rate")
            print("  Query: rate(http_requests_total{status='500'}[5m])")

            result = await session.call_tool(
                "prometheus_query_metrics",
                {"query": "rate(http_requests_total{status='500'}[5m])"},
            )
            data = json.loads(result.content[0].text) if result.content else {}
            pretty(data)

            print()
            print("  Query: node_cpu_seconds_total")
            result2 = await session.call_tool(
                "prometheus_query_metrics",
                {"query": "node_cpu_seconds_total"},
            )
            data2 = json.loads(result2.content[0].text) if result2.content else {}
            pretty(data2)

            # ─────────────────────────────────────────────────────────
            # STEP 2: Kubernetes — inspect the crashing pod
            # ─────────────────────────────────────────────────────────
            section("🪵  STEP 2 — Kubernetes: Pod Logs")
            pod_name = "api-server-7d9f8b-xk2pl"
            print(f"  Fetching logs for pod: {pod_name}  (namespace: default)")

            result3 = await session.call_tool(
                "k8s_get_pod_logs",
                {"pod_name": pod_name, "namespace": "default"},
            )
            pod_data = json.loads(result3.content[0].text) if result3.content else {}

            print(f"\n  Status         : {pod_data.get('status')}")
            print(f"  Restarts       : {pod_data.get('container_restarts')}")
            print(f"  Assessment     : {pod_data.get('summary')}")
            print("\n  Recent logs:")
            for line in pod_data.get("log_lines", [])[-6:]:
                print(f"    {line}")

            # ─────────────────────────────────────────────────────────
            # STEP 3a: GitHub — fetch the related bug issue
            # ─────────────────────────────────────────────────────────
            github_token = _load_config().github.token

            section("🐙  STEP 3a — GitHub: Fetch Related Issue")
            if not github_token:
                print("  ⚠️   GITHUB_TOKEN not set — skipping live GitHub calls.")
                print("       Set it with:  export GITHUB_TOKEN=ghp_xxxx")
                print("       Then re-run this script.")
            else:
                repo = os.environ.get("TEST_REPO", "")
                if not repo:
                    print("  ℹ️   Set TEST_REPO=owner/repo to test github_fetch_issue.")
                    print("       e.g. export TEST_REPO=octocat/Hello-World")
                else:
                    issue_num = int(os.environ.get("TEST_ISSUE", "1"))
                    print(f"  Fetching {repo}#{issue_num} ...")
                    try:
                        result4 = await session.call_tool(
                            "github_fetch_issue",
                            {"repo": repo, "issue_number": issue_num},
                        )
                        issue_data = json.loads(result4.content[0].text) if result4.content else {}
                        print(f"\n  #{issue_data.get('number')}  {issue_data.get('title')}")
                        print(f"  State    : {issue_data.get('state')}")
                        print(f"  Author   : {issue_data.get('author')}")
                        print(f"  Labels   : {issue_data.get('labels')}")
                        print(f"  URL      : {issue_data.get('url')}")
                    except Exception as e:
                        print(f"  ❌  Error fetching issue: {e}")

            # ─────────────────────────────────────────────────────────
            # STEP 3b: GitHub — open a draft fix PR
            # ─────────────────────────────────────────────────────────
            section("🔀  STEP 3b — GitHub: Create Draft Fix PR")
            if not github_token:
                print("  ⚠️   GITHUB_TOKEN not set — skipping live GitHub calls.")
            else:
                repo = os.environ.get("TEST_REPO", "")
                head_branch = os.environ.get("TEST_HEAD_BRANCH", "")
                if not repo or not head_branch:
                    print("  ℹ️   Set TEST_REPO and TEST_HEAD_BRANCH to test github_create_draft_pr.")
                    print("       e.g. export TEST_REPO=myorg/myrepo")
                    print("            export TEST_HEAD_BRANCH=fix/db-connection-retry")
                else:
                    print(f"  Creating draft PR on {repo}: {head_branch} → main ...")
                    try:
                        result5 = await session.call_tool(
                            "github_create_draft_pr",
                            {
                                "repo": repo,
                                "title": "fix: increase DB connection retry timeout",
                                "body": (
                                    "## Problem\n"
                                    f"Pod `{pod_name}` is CrashLoopBackOffing due to DB connection failures.\n\n"
                                    "## Solution\n"
                                    "- Increase retry attempts from 5 → 15\n"
                                    "- Add exponential back-off between retries\n"
                                    "- Add a startup probe to delay traffic until DB is ready\n\n"
                                    "## Testing\n"
                                    "- [ ] Verified fix locally with postgres down/up cycle\n"
                                    "- [ ] Load tested retry logic"
                                ),
                                "head": head_branch,
                                "base": "main",
                            },
                        )
                        pr_data = json.loads(result5.content[0].text) if result5.content else {}
                        print(f"\n  PR #{pr_data.get('number')}  created ✅")
                        print(f"  Title    : {pr_data.get('title')}")
                        print(f"  Draft    : {pr_data.get('draft')}")
                        print(f"  URL      : {pr_data.get('url')}")
                    except Exception as e:
                        print(f"  ❌  Error creating PR: {e}")

            # ─────────────────────────────────────────────────────────
            # Summary
            # ─────────────────────────────────────────────────────────
            section("✅  Debug Session Complete")
            print("  The AI assistant has:")
            print("    1. Detected elevated 5xx error rates via Prometheus")
            print("    2. Identified CrashLoopBackOff root cause in pod logs")
            print("    3. Fetched the related GitHub issue for context")
            print("    4. Opened a draft PR with a targeted fix")
            print()
            print("  All via standardized MCP — no per-model custom integration code! 🚀")
            print()


if __name__ == "__main__":
    asyncio.run(debug_failing_deployment())