"""
DevOps MCP Hub (v2) — Intermediate-grade MCP server.

New in v2:
  • Groq AI tool: ai_analyze_incident() — LLM-powered root cause analysis
  • SQLite audit log: every tool call recorded with args, result, duration
  • Exponential backoff retries on GitHub rate limits and Groq API errors
  • Pydantic-validated config (config.yaml + env vars)
  • Audit tools: audit_get_recent_calls(), audit_get_stats()
"""

import os
import sys
import random
import logging
import datetime

from mcp.server.fastmcp import FastMCP

from config import load_config
from database import AuditDB, audit
from retry import with_retry

# ─────────────────────────────────────────────
#  Bootstrap: config → logging → DB → server
# ─────────────────────────────────────────────

cfg = load_config()

logging.basicConfig(
    level=getattr(logging, cfg.server.log_level),
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("devops_mcp_hub")

db = AuditDB(cfg.database.path) if cfg.database.enabled else None

mcp = FastMCP(
    name="DevOps MCP Hub",
    instructions=(
        "You are an AI-powered DevOps assistant with access to GitHub, "
        "Kubernetes logs, Prometheus metrics, and an LLM-powered incident "
        "analyzer. Use these tools together to triage, diagnose, and fix "
        "failing deployments. Every tool call is audit-logged."
    ),
)


# ─────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────

def _audit(fn):
    """Apply the DB audit decorator only when the DB is enabled."""
    return audit(db)(fn) if db else fn


def _github_client():
    """Return an authenticated PyGithub client, raising clearly if not configured."""
    token = cfg.github.token
    if not token:
        raise EnvironmentError(
            "GitHub token is not configured. Set GITHUB_TOKEN env var "
            "or add 'github.token' to config.yaml."
        )
    try:
        from github import Github
        return Github(token)
    except ImportError:
        raise ImportError("PyGithub not installed. Run: pip install PyGithub")


# ─────────────────────────────────────────────
#  TOOL 1 — GitHub: Fetch Issue
# ─────────────────────────────────────────────

@mcp.tool()
@_audit
def github_fetch_issue(repo: str, issue_number: int) -> dict:
    """
    Fetch a GitHub issue by repository and issue number.

    Uses PyGithub with exponential backoff retry on rate limits (HTTP 429)
    and transient server errors (HTTP 500/503). Requires GITHUB_TOKEN.

    Args:
        repo: Full repository name, e.g. 'octocat/Hello-World'.
        issue_number: Integer issue number, e.g. 42.

    Returns:
        number, title, state, author, created_at, labels, assignees,
        comments, url, body.

    Raises:
        EnvironmentError: GITHUB_TOKEN not configured.
        ValueError: Repo not found or issue does not exist.
    """
    from github import GithubException

    g = _github_client()

    def _fetch():
        try:
            repo_obj = g.get_repo(repo)
            return repo_obj.get_issue(number=issue_number)
        except GithubException as e:
            raise ValueError(
                f"GitHub API error {e.status}: {e.data.get('message', str(e))}"
            )

    issue = with_retry(
        _fetch,
        max_attempts=cfg.github.max_retries,
        base_delay=cfg.github.retry_base_delay,
        max_delay=cfg.github.retry_max_delay,
    )

    return {
        "number": issue.number,
        "title": issue.title,
        "state": issue.state,
        "author": issue.user.login,
        "created_at": issue.created_at.isoformat(),
        "labels": [label.name for label in issue.labels],
        "assignees": [a.login for a in issue.assignees],
        "comments": issue.comments,
        "url": issue.html_url,
        "body": issue.body or "(no body)",
    }


# ─────────────────────────────────────────────
#  TOOL 2 — GitHub: Create Draft PR
# ─────────────────────────────────────────────

@mcp.tool()
@_audit
def github_create_draft_pr(
    repo: str,
    title: str,
    body: str,
    head: str,
    base: str = "main",
) -> dict:
    """
    Create a Draft Pull Request on GitHub with retry on transient errors.

    Requires GITHUB_TOKEN with 'repo' scope.

    Args:
        repo:  Owner/repo, e.g. 'myorg/backend'.
        title: PR title.
        body:  Markdown PR description.
        head:  Source branch (must exist in the repo).
        base:  Target branch. Defaults to 'main'.

    Returns:
        number, title, state, draft, url, head, base, created_at.
    """
    from github import GithubException

    g = _github_client()

    def _create():
        try:
            r = g.get_repo(repo)
            return r.create_pull(
                title=title, body=body, head=head, base=base, draft=True
            )
        except GithubException as e:
            raise ValueError(
                f"GitHub API error {e.status}: {e.data.get('message', str(e))}"
            )

    pr = with_retry(
        _create,
        max_attempts=cfg.github.max_retries,
        base_delay=cfg.github.retry_base_delay,
        max_delay=cfg.github.retry_max_delay,
    )

    return {
        "number": pr.number,
        "title": pr.title,
        "state": pr.state,
        "draft": pr.draft,
        "url": pr.html_url,
        "head": pr.head.ref,
        "base": pr.base.ref,
        "created_at": pr.created_at.isoformat(),
    }


# ─────────────────────────────────────────────
#  TOOL 3 — Kubernetes: Pod Logs (mock)
# ─────────────────────────────────────────────

@mcp.tool()
@_audit
def k8s_get_pod_logs(pod_name: str, namespace: str = "default") -> dict:
    """
    Retrieve recent log lines from a Kubernetes pod (simulated).

    Realistic scenarios: CrashLoopBackOff (DB refused), OOMKilled (heap
    overflow), Running-with-throttle (CPU pressure). No cluster required.

    Args:
        pod_name:  Name of the pod, e.g. 'api-server-7d9f8b-xk2pl'.
        namespace: Kubernetes namespace. Defaults to 'default'.

    Returns:
        pod, namespace, status, container_restarts, log_lines,
        fetched_at, summary.
    """
    now = datetime.datetime.utcnow()

    def ts(delta: int = 0) -> str:
        t = now - datetime.timedelta(seconds=delta)
        return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    scenario = hash(pod_name) % 3

    if scenario == 0:
        status, restarts = "CrashLoopBackOff", random.randint(8, 24)
        logs = [
            f"{ts(300)} INFO  Initializing {pod_name} in namespace '{namespace}'",
            f"{ts(295)} INFO  Connecting to PostgreSQL at postgres-svc:5432 ...",
            f"{ts(292)} WARN  Retrying DB connection (attempt 1/5) — connection refused",
            f"{ts(289)} WARN  Retrying DB connection (attempt 2/5) — connection refused",
            f"{ts(285)} ERROR DB connection failed after 5 attempts: dial tcp postgres-svc:5432: connect: connection refused",
            f"{ts(284)} ERROR Application startup failed — required dependency unavailable",
            f"{ts(282)} FATAL exit status 1",
            f"{ts(60)}  INFO  [kubelet] Back-off restarting failed container {pod_name}",
        ]
        summary = (
            f"⚠️  CrashLoopBackOff ({restarts} restarts). "
            "DB connection refused — check postgres-svc health and network policies."
        )

    elif scenario == 1:
        status, restarts = "OOMKilled", random.randint(3, 9)
        logs = [
            f"{ts(500)} INFO  {pod_name} starting — memory limit: 512Mi",
            f"{ts(450)} INFO  Processing batch job: ingestion-2024-batch-07",
            f"{ts(380)} WARN  Heap usage at 78% (401Mi / 512Mi)",
            f"{ts(240)} WARN  Heap usage at 97% (497Mi / 512Mi) — forcing major GC",
            f"{ts(180)} ERROR Unable to allocate 64Mi for batch buffer — OutOfMemoryError",
            f"{ts(179)} ERROR java.lang.OutOfMemoryError: Java heap space",
            f"{ts(177)} FATAL OOMKilled by container runtime — limit exceeded",
            f"{ts(30)}  INFO  [kubelet] Container {pod_name} OOMKilled, restarting...",
        ]
        summary = (
            f"💥 OOMKilled ({restarts} restarts). "
            "Memory limit (512Mi) exceeded during batch processing."
        )

    else:
        status, restarts = "Running", 0
        logs = [
            f"{ts(600)} INFO  {pod_name} starting in namespace '{namespace}'",
            f"{ts(590)} INFO  HTTP server listening on :8080",
            f"{ts(400)} INFO  GET /healthz → 200 OK (2ms)",
            f"{ts(200)} WARN  CPU throttling detected — usage: 94% of 500m limit",
            f"{ts(150)} WARN  P99 latency spike: 1.8s on /api/v1/search",
            f"{ts(120)} INFO  CPU usage normalizing — 71% of 500m",
            f"{ts(10)}  INFO  Serving 142 req/s — p50: 45ms, p99: 320ms",
        ]
        summary = (
            "✅ Running — CPU throttling and latency spikes detected. "
            "Consider raising CPU limit or profiling /api/v1/search."
        )

    return {
        "pod": pod_name,
        "namespace": namespace,
        "status": status,
        "container_restarts": restarts,
        "log_lines": logs,
        "fetched_at": now.isoformat() + "Z",
        "summary": summary,
    }


# ─────────────────────────────────────────────
#  TOOL 4 — Prometheus: Query Metrics (mock)
# ─────────────────────────────────────────────

@mcp.tool()
@_audit
def prometheus_query_metrics(query: str) -> dict:
    """
    Execute a PromQL query and return metric values (simulated Prometheus API).

    Returns a response matching the Prometheus HTTP API v1/query format.
    Recognizes: cpu, memory, http, error, latency, disk, network.

    Args:
        query: PromQL expression, e.g. 'rate(http_requests_total[5m])'.

    Returns:
        Prometheus-shaped dict: status, query, data.resultType,
        data.result (list of metric + value pairs), evaluated_at, note.
    """
    now = datetime.datetime.utcnow()
    unix_now = now.timestamp()
    q = query.lower()

    def r(labels: dict, val: str) -> dict:
        return {"metric": labels, "value": [unix_now, val]}

    if "cpu" in q:
        results = [
            r({"__name__": "node_cpu_seconds_total", "instance": "node-01:9100", "mode": "user"}, f"{random.uniform(0.65, 0.94):.4f}"),
            r({"__name__": "node_cpu_seconds_total", "instance": "node-02:9100", "mode": "user"}, f"{random.uniform(0.30, 0.55):.4f}"),
        ]
    elif "memory" in q or "mem" in q:
        results = [
            r({"__name__": "container_memory_usage_bytes", "pod": "api-server-7d9f8b-xk2pl"}, str(int(random.uniform(420, 510) * 1024 * 1024))),
            r({"__name__": "container_memory_usage_bytes", "pod": "worker-6c8d9f-mn3qr"}, str(int(random.uniform(180, 280) * 1024 * 1024))),
        ]
    elif "http" in q or "request" in q:
        results = [
            r({"__name__": "http_requests_total", "status": "200", "handler": "/api/v1/search"}, f"{random.uniform(120, 180):.4f}"),
            r({"__name__": "http_requests_total", "status": "500", "handler": "/api/v1/search"}, f"{random.uniform(2, 8):.4f}"),
        ]
    elif "error" in q:
        results = [
            r({"__name__": "http_errors_total", "status": "500"}, f"{random.uniform(3, 12):.4f}"),
            r({"__name__": "http_errors_total", "status": "503"}, f"{random.uniform(0, 3):.4f}"),
        ]
    elif "latency" in q or "duration" in q:
        results = [
            r({"__name__": "http_request_duration_seconds", "quantile": "0.5"},  f"{random.uniform(0.04, 0.09):.4f}"),
            r({"__name__": "http_request_duration_seconds", "quantile": "0.95"}, f"{random.uniform(0.3, 0.7):.4f}"),
            r({"__name__": "http_request_duration_seconds", "quantile": "0.99"}, f"{random.uniform(0.9, 2.1):.4f}"),
        ]
    elif "disk" in q or "filesystem" in q:
        results = [
            r({"__name__": "node_filesystem_avail_bytes", "mountpoint": "/"}, str(int(random.uniform(12, 80) * 1024 * 1024 * 1024))),
        ]
    elif "network" in q or "net" in q:
        results = [
            r({"__name__": "node_network_receive_bytes_total",  "device": "eth0"}, f"{random.uniform(1e8, 9e8):.0f}"),
            r({"__name__": "node_network_transmit_bytes_total", "device": "eth0"}, f"{random.uniform(5e7, 5e8):.0f}"),
        ]
    else:
        results = [
            r({"__name__": "up", "job": "api",      "instance": "api-svc:8080"}, "1"),
            r({"__name__": "up", "job": "postgres",  "instance": "postgres-svc:5432"}, "0"),
        ]

    return {
        "status": "success",
        "query": query,
        "data": {"resultType": "vector", "result": results},
        "evaluated_at": now.isoformat() + "Z",
        "note": "⚠️  Simulated — wire a real Prometheus at http://localhost:9090 for production.",
    }


# ─────────────────────────────────────────────
#  TOOL 5 — Groq AI: Incident Analyzer
# ─────────────────────────────────────────────

@mcp.tool()
@_audit
def ai_analyze_incident(
    pod_name: str,
    pod_status: str,
    log_lines: list[str],
    metrics_summary: str,
    issue_title: str = "",
) -> dict:
    """
    Use a Groq-hosted LLM to perform root cause analysis on a failing deployment.

    Sends pod logs + Prometheus metrics to Llama 3 (via Groq Cloud) and returns
    a structured incident report: root cause, severity, affected components,
    immediate actions, and long-term recommendations.

    Get a free Groq API key at https://console.groq.com and set GROQ_API_KEY.
    Falls back to a heuristic analyzer if no key is configured.

    Args:
        pod_name:        Name of the failing pod.
        pod_status:      Current pod phase (e.g. 'CrashLoopBackOff', 'OOMKilled').
        log_lines:       List of recent log lines from k8s_get_pod_logs.
        metrics_summary: Plain-text summary of relevant Prometheus metrics.
        issue_title:     Optional GitHub issue title for additional context.

    Returns:
        root_cause, severity, affected_components, immediate_actions,
        long_term_recommendations, confidence, analysis_model, groq_used.
    """
    api_key = cfg.groq.api_key

    if not api_key:
        logger.warning("GROQ_API_KEY not set — returning heuristic incident analysis.")
        return _heuristic_analysis(pod_name, pod_status, log_lines)

    logs_text = "\n".join(log_lines[-20:])
    prompt = f"""You are a senior DevOps engineer performing incident root cause analysis.

## Incident Summary
- Pod: {pod_name}
- Status: {pod_status}
- Related issue: {issue_title or 'N/A'}

## Recent Pod Logs
```
{logs_text}
```

## Prometheus Metrics
{metrics_summary}

## Task
Analyze the above and respond ONLY with a valid JSON object (no markdown, no backticks) with exactly these keys:
{{
  "root_cause": "<one clear sentence>",
  "severity": "<critical|high|medium|low>",
  "affected_components": ["<component1>", "<component2>"],
  "immediate_actions": ["<action1>", "<action2>", "<action3>"],
  "long_term_recommendations": ["<rec1>", "<rec2>"],
  "confidence": "<high|medium|low>"
}}
"""

    import urllib.request
    import json

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = json.dumps({
        "model": cfg.groq.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": cfg.groq.max_tokens,
        "temperature": cfg.groq.temperature,
    }).encode()

    def _call_groq():
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            err_body = e.read().decode()
            exc = RuntimeError(f"Groq HTTP {e.code}: {err_body[:200]}")
            exc.status = e.code  # type: ignore[attr-defined]
            raise exc

    groq_resp = with_retry(
        _call_groq,
        max_attempts=cfg.groq.max_retries,
        base_delay=cfg.groq.retry_base_delay,
        max_delay=30.0,
    )

    raw_text = groq_resp["choices"][0]["message"]["content"].strip()
    raw_text = raw_text.lstrip("```json").lstrip("```").rstrip("```").strip()

    try:
        analysis = json.loads(raw_text)
    except json.JSONDecodeError:
        analysis = {
            "root_cause": raw_text,
            "severity": "unknown",
            "affected_components": [],
            "immediate_actions": [],
            "long_term_recommendations": [],
            "confidence": "low",
        }

    analysis["analysis_model"] = cfg.groq.model
    analysis["groq_used"] = True
    return analysis


def _heuristic_analysis(pod_name: str, pod_status: str, log_lines: list[str]) -> dict:
    """Keyword-based fallback when Groq is not configured."""
    logs_str = " ".join(log_lines).lower()

    if "connection refused" in logs_str or "crashloopbackoff" in pod_status.lower():
        return {
            "root_cause": "Pod cannot connect to a required dependency (likely database). CrashLoopBackOff indicates repeated startup failures.",
            "severity": "critical",
            "affected_components": [pod_name, "postgres-svc", "downstream API consumers"],
            "immediate_actions": [
                f"kubectl describe pod {pod_name} -n default",
                "kubectl get endpoints postgres-svc",
                "Review NetworkPolicy rules blocking pod-to-DB traffic",
            ],
            "long_term_recommendations": [
                "Add a readinessProbe so traffic isn't sent until DB is available",
                "Implement circuit-breaker pattern for DB connections",
            ],
            "confidence": "medium",
            "analysis_model": "heuristic",
            "groq_used": False,
        }
    elif "oomkilled" in pod_status.lower() or "outofmemoryerror" in logs_str:
        return {
            "root_cause": "Container exceeded its memory limit and was killed by the OOM killer.",
            "severity": "high",
            "affected_components": [pod_name, "batch-processor"],
            "immediate_actions": [
                "Increase memory limit in Deployment spec (resources.limits.memory)",
                "Add -Xmx JVM flag to cap heap below container limit",
                "Restart the pod to restore service immediately",
            ],
            "long_term_recommendations": [
                "Profile memory usage with async-profiler or jmap",
                "Add HorizontalPodAutoscaler to spread batch load",
            ],
            "confidence": "high",
            "analysis_model": "heuristic",
            "groq_used": False,
        }
    else:
        return {
            "root_cause": "CPU throttling causing elevated P99 latency. Pod is hitting its CPU limit.",
            "severity": "medium",
            "affected_components": [pod_name, "/api/v1/search"],
            "immediate_actions": [
                "Increase CPU limit in Deployment spec (resources.limits.cpu)",
                "Check for N+1 query patterns in /api/v1/search handler",
            ],
            "long_term_recommendations": [
                "Add VPA (Vertical Pod Autoscaler) to tune resource limits automatically",
                "Profile CPU hotspots with py-spy or async-profiler",
            ],
            "confidence": "medium",
            "analysis_model": "heuristic",
            "groq_used": False,
        }


# ─────────────────────────────────────────────
#  TOOL 6 — Audit: Recent Calls
# ─────────────────────────────────────────────

@mcp.tool()
def audit_get_recent_calls(limit: int = 10) -> dict:
    """
    Return the most recent MCP tool call audit records from SQLite.

    Args:
        limit: Number of records to return (1-100). Defaults to 10.

    Returns:
        records (list), database_path (str), db_enabled (bool).
    """
    if not db:
        return {"records": [], "db_enabled": False, "database_path": None}
    limit = max(1, min(limit, 100))
    return {
        "records": db.get_recent(limit),
        "db_enabled": True,
        "database_path": cfg.database.path,
    }


# ─────────────────────────────────────────────
#  TOOL 7 — Audit: Stats
# ─────────────────────────────────────────────

@mcp.tool()
def audit_get_stats() -> dict:
    """
    Return aggregate statistics for all MCP tool calls in the SQLite audit log.

    Returns:
        total_calls, total_errors, error_rate_pct, avg_duration_ms,
        by_tool (list with per-tool call/error/latency breakdown), db_enabled.
    """
    if not db:
        return {"db_enabled": False}
    stats = db.get_stats()
    stats["db_enabled"] = True
    return stats


# ─────────────────────────────────────────────
#  Entrypoint
# ─────────────────────────────────────────────

if __name__ == "__main__":
    transport = cfg.server.transport
    if len(sys.argv) > 1 and sys.argv[1] == "--http":
        transport = "streamable-http"

    print("=" * 62)
    print("🚀  DevOps MCP Hub  v2")
    print("=" * 62)
    print(f"   Transport  : {transport}")
    if transport == "streamable-http":
        print(f"   Endpoint   : http://{cfg.server.host}:{cfg.server.port}/mcp")
    print(f"   Log level  : {cfg.server.log_level}")
    print()
    print("   Tools exposed:")
    for t in [
        "github_fetch_issue",
        "github_create_draft_pr",
        "k8s_get_pod_logs",
        "prometheus_query_metrics",
        "ai_analyze_incident       ⭐ Groq LLM",
        "audit_get_recent_calls    ⭐ SQLite",
        "audit_get_stats           ⭐ SQLite",
    ]:
        print(f"     •  {t}")
    print()

    gh_token = cfg.github.token
    print(f"   GitHub     : {'✅  token detected (' + gh_token[:4] + '...)' if gh_token else '⚠️   GITHUB_TOKEN not set'}")

    groq_key = cfg.groq.api_key
    if groq_key:
        print(f"   Groq AI    : ✅  key detected ({groq_key[:8]}...) model: {cfg.groq.model}")
    else:
        print("   Groq AI    : ⚠️   GROQ_API_KEY not set — heuristic fallback active")
        print("                    Get a free key → https://console.groq.com")

    print(f"   Audit DB   : {'✅  SQLite → ' + cfg.database.path if cfg.database.enabled else '⚠️   disabled'}")
    print()
    print("   Connect Claude Desktop, Cursor, or VS Code! 🛠️")
    print("=" * 62)

    if transport == "streamable-http":
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")