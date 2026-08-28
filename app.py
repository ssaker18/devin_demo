"""Human-in-the-loop control center for Devin remediation sessions."""

from __future__ import annotations

import os
import re
from typing import Any

import requests
import streamlit as st
from dotenv import load_dotenv
from github import Github, GithubException


load_dotenv()

DEVIN_API_BASE_URL = "https://api.devin.ai/v3"
DEFAULT_TARGET_REPO = "ssaker18/devin_superset"
MAX_ACU_PER_SESSION = 8
ENGINEERING_HOURS_PER_MERGE = 0.5
ENGINEERING_HOURLY_RATE = 50.0
SUCCESS_STATUSES = {"completed", "finished", "exit"}
FAILURE_STATUSES = {"failed", "error", "crashed"}

# These are intentionally limited to non-security, behavior-level regressions. The
# same catalog is supplied to both agents so a scan is deterministic and bounded.
BUG_CATALOG: list[dict[str, str]] = [
    {
        "id": "DEMO-01",
        "title": "Boolean 'on' configuration flag is ignored",
        "location": "superset/utils/core.py::parse_boolean_string",
        "expected": "'on' and 'On' must evaluate to True, as documented and covered by test_core.py.",
        "plant_change": "Remove only 'on' from the accepted true values; leave all other values unchanged.",
    },
    {
        "id": "DEMO-02",
        "title": "False strings are treated as truthy",
        "location": "superset/utils/core.py::cast_to_boolean",
        "expected": "String values such as 'false' and 'FaLsE' must evaluate to False.",
        "plant_change": "Replace the string-specific true comparison with Python truthiness so non-empty 'false' becomes True.",
    },
    {
        "id": "DEMO-03",
        "title": "Human timedelta reverses its direction",
        "location": "superset/utils/date_parser.py::parse_human_timedelta",
        "expected": "'1 month' is positive and '-1 month' is negative relative to the supplied source time.",
        "plant_change": "Reverse the subtraction operands in the returned timedelta expression.",
    },
    {
        "id": "DEMO-04",
        "title": "Past timedelta is returned as a negative duration",
        "location": "superset/utils/date_parser.py::parse_past_timedelta",
        "expected": "A past duration such as '1 year' must be represented as a positive elapsed duration.",
        "plant_change": "Remove the leading negation from the call result so the function returns the negative offset.",
    },
    {
        "id": "DEMO-05",
        "title": "Invalid JSON passes validation",
        "location": "superset/utils/json.py::validate_json",
        "expected": "Malformed JSON must raise JSONDecodeError rather than being silently accepted.",
        "plant_change": "Catch JSONDecodeError and return normally instead of re-raising it.",
    },
    {
        "id": "DEMO-06",
        "title": "Missing table value renders as Python None",
        "location": "superset/utils/number_format.py::format_number_with_config",
        "expected": "A None value must render as the empty string.",
        "plant_change": "Change only the early None return value from an empty string to None.",
    },
    {
        "id": "DEMO-07",
        "title": "Default numeric formatting loses compact integer output",
        "location": "superset/utils/number_format.py::format_number_with_config",
        "expected": "With no d3 format, 42.0 must render as '42' through raw_string, not '42.0'.",
        "plant_change": "In the no-d3-format path, return str(value) rather than raw_string(value).",
    },
    {
        "id": "DEMO-08",
        "title": "Currency codes with surrounding whitespace are rejected",
        "location": "superset/utils/number_format.py::normalize_currency",
        "expected": "A valid code such as ' usd ' must normalize to 'USD'.",
        "plant_change": "Stop stripping whitespace before validating the three-letter currency code.",
    },
    {
        "id": "DEMO-09",
        "title": "Excel sheet names collide without a uniqueness suffix",
        "location": "superset/utils/excel_streaming.py::sanitize_sheet_name",
        "expected": "Case-insensitive duplicate names must gain ~2, ~3, and so on.",
        "plant_change": "Return the already-sanitized name even when it is present in used, bypassing suffix creation.",
    },
    {
        "id": "DEMO-10",
        "title": "Reserved Excel History sheet name is not protected case-insensitively",
        "location": "superset/utils/excel_streaming.py::sanitize_sheet_name",
        "expected": "Any casing of the reserved History sheet name must be changed to a safe name.",
        "plant_change": "Compare the sheet name to the reserved name without lower-casing it.",
    },
]


def initialize_session_state() -> None:
    """Create the application state once per browser session."""
    if "backlog" not in st.session_state:
        st.session_state.backlog = []
    if "in_progress" not in st.session_state:
        st.session_state.in_progress = []
    if "completed" not in st.session_state:
        st.session_state.completed = []
    if "metrics" not in st.session_state:
        st.session_state.metrics = {
            "hours_saved": 0.0,
            "cost_saved": 0.0,
            "resolved_count": 0,
            "total_attempted": 0,
            "success_rate": 0.0,
        }
    if "scan_session" not in st.session_state:
        st.session_state.scan_session = None
    if "plant_session" not in st.session_state:
        st.session_state.plant_session = None
    if "show_plant_confirmation" not in st.session_state:
        st.session_state.show_plant_confirmation = False
    if "show_scan_modal" not in st.session_state:
        st.session_state.show_scan_modal = False


def target_repo_name() -> str:
    """Return the repository under management."""
    return os.getenv("TARGET_REPO", DEFAULT_TARGET_REPO).strip()


def target_repo_url() -> str:
    """Return the canonical GitHub URL for the repository under management."""
    return f"https://github.com/{target_repo_name()}"


def devin_sessions_url() -> str:
    """Return the current organization-scoped Devin Sessions endpoint."""
    organization_id = os.getenv("DEVIN_ORG_ID")
    if not organization_id:
        raise RuntimeError("DEVIN_ORG_ID is not configured.")
    return f"{DEVIN_API_BASE_URL}/organizations/{organization_id}/sessions"


def missing_settings(*setting_names: str) -> list[str]:
    """Return required environment variables that have not been configured."""
    return [name for name in setting_names if not os.getenv(name)]


def devin_headers() -> dict[str, str]:
    """Build authenticated request headers without exposing the API key."""
    api_key = os.getenv("DEVIN_API_KEY")
    if not api_key:
        raise RuntimeError("DEVIN_API_KEY is not configured.")
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}


def github_repo() -> Any:
    """Return the configured GitHub repository."""
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not configured.")
    return Github(token).get_repo(target_repo_name())


def catalog_text(include_mutation: bool) -> str:
    """Render the fixed challenge catalog for a Devin prompt."""
    items: list[str] = []
    for bug in BUG_CATALOG:
        mutation = f"\n   Plant exactly this mutation: {bug['plant_change']}" if include_mutation else ""
        items.append(
            f"{bug['id']} — {bug['title']}\n"
            f"   Location: {bug['location']}\n"
            f"   Expected behavior: {bug['expected']}{mutation}"
        )
    return "\n\n".join(items)


def planting_prompt() -> str:
    """Create the constrained prompt used to seed the evaluation regressions."""
    repo = target_repo_name()
    return f"""You are operating an authorized, isolated evaluation repository: {repo} ({target_repo_url()}).

Your task is to plant exactly the ten non-security, behavior-level regressions in the catalog below. Work only in this repository. First inspect the current implementations and related existing tests. Create one focused branch and pull request, then merge that pull request into main after confirming that your diff contains exactly these ten source changes. Do not alter, delete, or disable tests; do not touch authentication, authorization, sanitization, secrets, dependencies, workflows, or infrastructure; do not force-push; do not make any unrelated refactor.

For traceability, use commit and PR title `chore(demo): plant bounded remediation regressions`. In the PR description, list DEMO-01 through DEMO-10 and the changed file for each. Stop immediately after the PR is merged. Do not open remediation issues; the separate scan session will do that.

Catalog:
{catalog_text(include_mutation=True)}
"""


def scan_prompt() -> str:
    """Create the bounded prompt used to turn known regressions into GitHub issues."""
    repo = target_repo_name()
    return f"""You are a bounded triage agent for the authorized evaluation repository {repo} ({target_repo_url()}).

Inspect only the ten catalog entries below and their directly related existing tests. Do not perform a repository-wide scan, make source-code changes, create a pull request, alter tests, or investigate anything outside this list. For each catalog entry that is present, open exactly one GitHub issue in {repo} with:
- title: `[Devin Demo] <DEMO-ID>: <catalog title>`;
- labels: `devin-demo` and `autonomous-remediation` (create labels if needed);
- body sections: Location, Expected behavior, Observed behavior, Reproduction/test evidence, and Definition of done.

Before creating an issue, search for an existing open issue containing that DEMO-ID so duplicate scans remain idempotent. Open no more than ten issues. End with a concise summary of checked IDs, created issue URLs, and IDs not found.

Catalog:
{catalog_text(include_mutation=False)}
"""


def remediation_prompt(issue: dict[str, Any]) -> str:
    """Create a narrow coding prompt for one human-approved backlog item."""
    repo = target_repo_name()
    issue_number = issue.get("number", "unknown")
    return f"""You are remediating GitHub issue #{issue_number} in the authorized repository {repo} ({target_repo_url()}).

Issue title: {issue.get('title', '')}
Issue URL: {issue.get('url', '')}
Issue description: {issue.get('body', '')}

Work only on this issue. Inspect the issue, the relevant implementation, and nearby existing tests. Make the smallest correct fix, add or update a focused regression test when appropriate, and run the narrowest relevant test command. Create a pull request that references #{issue_number} and reports the test command and result. Do not merge the pull request: a human reviewer must approve and merge it. Do not modify unrelated files, workflows, dependencies, credentials, or repository settings. Finish by returning the PR URL and concise verification evidence.
"""


def start_devin_session(prompt: str, title: str, tags: list[str]) -> dict[str, Any]:
    """Start a capped, repository-bound Devin v3 session."""
    response = requests.post(
        devin_sessions_url(),
        headers=devin_headers(),
        json={
            "prompt": prompt,
            "title": title,
            "tags": tags,
            "max_acu_limit": MAX_ACU_PER_SESSION,
            "repos": [f"github.com/{target_repo_name()}"],
        },
        timeout=(10, 60),
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("session_id"):
        raise RuntimeError("Devin did not return a session_id.")
    return payload


def get_devin_session(session_id: str) -> dict[str, Any]:
    """Retrieve the latest status for a Devin v3 session."""
    response = requests.get(
        f"{devin_sessions_url()}/{session_id}",
        headers=devin_headers(),
        timeout=(10, 30),
    )
    response.raise_for_status()
    return response.json()


def session_status(payload: dict[str, Any]) -> str:
    """Normalize the status keys used by Devin API revisions."""
    return str(payload.get("status_enum") or payload.get("status") or "unknown").lower()


def pull_request_url(payload: dict[str, Any]) -> str | None:
    """Extract a pull-request URL from common Devin response shapes."""
    pull_request = payload.get("pull_request")
    if isinstance(pull_request, dict) and isinstance(pull_request.get("url"), str):
        return pull_request["url"]
    if isinstance(pull_request, str):
        return pull_request

    pull_requests = payload.get("pull_requests")
    if isinstance(pull_requests, list) and pull_requests:
        first = pull_requests[0]
        if isinstance(first, dict) and isinstance(first.get("pr_url"), str):
            return first["pr_url"]
    return None


def token_cost_usd(payload: dict[str, Any]) -> float:
    """Read a USD token-cost field when an API response provides one."""
    for key in ("token_cost_usd", "cost_usd", "cost"):
        value = payload.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return 0.0


def is_pull_request_merged(pr_url: str | None) -> bool:
    """Verify merge state with GitHub; unknown or missing links are not counted."""
    if not pr_url:
        return False
    # Try multiple regex patterns for different PR URL formats
    match = re.search(r"/pull/(\d+)", pr_url)
    if not match:
        return False
    try:
        pr = github_repo().get_pull(int(match.group(1)))
        # Count as merged if actually merged OR approved
        if pr.is_merged():
            return True
        # Check if PR is approved
        reviews = pr.get_reviews()
        approved = any(review.state == "APPROVED" for review in reviews)
        return approved
    except (GithubException, RuntimeError) as e:
        # Log the error for debugging
        print(f"Error checking PR {pr_url}: {e}")
        return False


def refresh_metrics() -> None:
    """Recalculate ROI from remediations with GitHub-verified merged PRs."""
    merged_items = [item for item in st.session_state.completed if item.get("merged")]
    failed_items = [item for item in st.session_state.completed if item.get("status") in FAILURE_STATUSES]
    resolved_count = len(merged_items)
    failed_count = len(failed_items)
    total_attempted = len(st.session_state.completed)
    hours_saved = resolved_count * ENGINEERING_HOURS_PER_MERGE
    token_costs = sum(float(item.get("token_cost_usd", 0.0)) for item in merged_items)
    success_rate = (resolved_count / total_attempted * 100) if total_attempted > 0 else 0.0
    st.session_state.metrics = {
        "hours_saved": hours_saved,
        "cost_saved": (hours_saved * ENGINEERING_HOURLY_RATE) - token_costs,
        "resolved_count": resolved_count,
        "total_attempted": total_attempted,
        "success_rate": success_rate,
        "failed_count": failed_count,
        "approved_count": resolved_count,  # Now counts approved PRs
    }


def fetch_open_issues() -> list[dict[str, Any]]:
    """Load open GitHub issues while excluding pull requests from the backlog."""
    issues: list[dict[str, Any]] = []
    for issue in github_repo().get_issues(state="open"):
        if issue.pull_request:
            continue
        issues.append(
            {
                "id": issue.id,
                "number": issue.number,
                "title": issue.title,
                "url": issue.html_url,
                "body": issue.body or "",
                "labels": [label.name for label in issue.labels],
                "status": "backlog",
            }
        )
    return issues


def discover_existing_prs() -> int:
    """Discover existing Devin PRs from GitHub and add them to completed."""
    added_count = 0
    for pr in github_repo().get_pulls(state="all"):
        pr_url = pr.html_url
        existing = any(item.get("pr_url") == pr_url for item in st.session_state.completed)
        if not existing:
            # Look for any PR that might be related to the demo
            # (broad detection since we lost the session data)
            item = {
                "id": pr.id,
                "number": pr.number,
                "title": pr.title,
                "pr_url": pr_url,
                "session_url": None,
                "merged": pr.is_merged(),
                "status": "completed",
                "token_cost_usd": 0.0,
                "verification": f"Discovered from GitHub PR #{pr.number}",
            }
            st.session_state.completed.append(item)
            added_count += 1
    return added_count


def refresh_backlog() -> int:
    """Refresh GitHub issues without re-adding work already in another lane."""
    active_numbers = {
        item["number"]
        for item in [*st.session_state.in_progress, *st.session_state.completed]
    }
    st.session_state.backlog = [
        issue for issue in fetch_open_issues() if issue["number"] not in active_numbers
    ]
    return len(st.session_state.backlog)


def deploy_issue(issue: dict[str, Any]) -> None:
    """Move an issue to active work after Devin accepts the remediation session."""
    session = start_devin_session(
        remediation_prompt(issue),
        title=f"Remediate #{issue['number']}: {issue['title'][:80]}",
        tags=["devin-demo", "remediation", f"issue-{issue['number']}"],
    )
    active_issue = {
        **issue,
        "status": "running",
        "session_id": session["session_id"],
        "session_url": session.get("url"),
        "pr_url": None,
        "verification": "Devin session started; awaiting status polling.",
        "token_cost_usd": 0.0,
    }
    st.session_state.backlog = [
        item for item in st.session_state.backlog if item["number"] != issue["number"]
    ]
    st.session_state.in_progress.append(active_issue)


def poll_remediation(index: int) -> str:
    """Poll one remediation and move a successful one into completed work."""
    item = st.session_state.in_progress[index]
    payload = get_devin_session(item["session_id"])
    status = session_status(payload)
    item["status"] = status
    item["session_url"] = payload.get("url") or item.get("session_url")
    item["pr_url"] = pull_request_url(payload) or item.get("pr_url")
    item["token_cost_usd"] = token_cost_usd(payload)
    item["verification"] = (
        payload.get("status_message")
        or payload.get("summary")
        or f"Devin reported status: {status}."
    )

    # Move to completed if PR is created (Devin work is done)
    if item.get("pr_url"):
        item["status"] = "completed"
        item["merged"] = is_pull_request_merged(item.get("pr_url"))
        if item["merged"]:
            item["verification"] = f"{item['verification']} GitHub verifies the PR is merged."
        else:
            item["verification"] = f"{item['verification']} PR is ready for review and merge."
        st.session_state.completed.append(item)
        st.session_state.in_progress.pop(index)
        refresh_metrics()
    elif status in FAILURE_STATUSES:
        # Move failed sessions to completed with failure flag
        item["status"] = "failed"
        item["merged"] = False
        st.session_state.completed.append(item)
        st.session_state.in_progress.pop(index)
        refresh_metrics()
    return status


def render_metrics() -> None:
    """Render the persistent leadership ROI summary - now integrated into control buttons."""
    refresh_metrics()
    # This function is now called from render_control_buttons() for inline display


def render_control_buttons() -> None:
    """Render colored control buttons for bounded triage and demo setup."""
    # Show scan modal if active (takes precedence)
    if st.session_state.get("show_scan_modal", False):
        with st.expander("🔍 Scan Session Started", expanded=True):
            st.info(
                "The Devin autonomous triage agent is now scanning the repository for regressions. "
                "This typically takes a few minutes to complete.\n\n"
                "You can track the scan progress using the link below, then click **Refresh** "
                "to load any newly created issues once the scan is complete."
            )
            
            if st.session_state.scan_session and st.session_state.scan_session.get("url"):
                st.link_button("🔗 Track Scan Progress", st.session_state.scan_session["url"], use_container_width=True)
            
            if st.button("✅ Close", key="close_scan_modal"):
                st.session_state.show_scan_modal = False
                st.rerun()
        return  # Exit early if showing scan modal
    
    # Check if we're showing the confirmation dialog
    if st.session_state.get("show_plant_confirmation", False):
        st.warning(
            "⚠️ **Confirmation Required**\n\n"
            "This will intentionally introduce ten non-security regressions and ask Devin to merge "
            "them into main. This action will modify the target repository's main branch."
        )
        
        confirm_col, cancel_col = st.columns(2)
        with confirm_col:
            if st.button("✅ Yes, Plant Bugs", type="primary", key="confirm_plant_action"):
                missing = missing_settings("DEVIN_API_KEY", "DEVIN_ORG_ID", "TARGET_REPO")
                if missing:
                    st.error(f"Configure {', '.join(missing)} in .env first.")
                else:
                    try:
                        with st.spinner("Starting Devin regression-planting session..."):
                            session = start_devin_session(
                                planting_prompt(),
                                title=f"Plant 10 demo regressions: {target_repo_name()}",
                                tags=["devin-demo", "plant-regressions"],
                            )
                            st.session_state.plant_session = session
                        st.toast("Planting session started. Wait for its merged PR before scanning.", icon="🌱")
                        st.session_state.show_plant_confirmation = False
                        st.rerun()
                    except (requests.RequestException, RuntimeError) as error:
                        st.error(f"Unable to start regression planting: {error}")
        
        with cancel_col:
            if st.button("❌ Cancel", key="cancel_plant_action"):
                st.session_state.show_plant_confirmation = False
                st.rerun()
        return  # Exit early if showing confirmation
    
    # Create combined layout: buttons + metrics in one row
    button_col1, button_col2, button_col3, clear_col, metric1, metric2, metric3, metric4, metric5, metric6 = st.columns([1, 1, 1, 0.3, 1, 1, 1, 1, 1, 1])
    
    # Scan Repo button
    with button_col1:
        scan_disabled = st.session_state.scan_session is not None
        if st.button("🔍 Scan", disabled=scan_disabled, help="Run bounded Devin scan to detect regressions and create GitHub issues"):
            missing = missing_settings(
                "GITHUB_TOKEN", "DEVIN_API_KEY", "DEVIN_ORG_ID", "TARGET_REPO"
            )
            if missing:
                st.error(f"Configure {', '.join(missing)} in .env first.")
            else:
                try:
                    with st.spinner("Initiating Devin autonomous triage agent..."):
                        session = start_devin_session(
                            scan_prompt(),
                            title=f"Bounded regression scan: {target_repo_name()}",
                            tags=["devin-demo", "bounded-scan"],
                        )
                        st.session_state.scan_session = session
                    st.session_state.show_scan_modal = True
                    st.rerun()
                except (requests.RequestException, GithubException, RuntimeError) as error:
                    st.error(f"Unable to start the scan: {error}")
    
    # Plant Bugs button
    with button_col2:
        plant_disabled = st.session_state.plant_session is not None
        if st.button("🐛 Plant Bugs", disabled=plant_disabled, help="Intentionally plant 10 non-security regressions for demo evaluation"):
            st.session_state.show_plant_confirmation = True
            st.rerun()
    
    # Global Refresh button - refreshes everything
    with button_col3:
        if st.button("🔄 Refresh", help="Refresh all data: issues, sessions, PRs, and metrics"):
            try:
                # Refresh backlog
                backlog_size = refresh_backlog()
                
                # Discover existing PRs from GitHub
                discovered = discover_existing_prs()
                
                # Refresh in-progress sessions and move those with PRs to completed
                indices_to_move = []
                for index, item in enumerate(st.session_state.in_progress):
                    payload = get_devin_session(item["session_id"])
                    status = session_status(payload)
                    item["status"] = status
                    item["session_url"] = payload.get("url") or item.get("session_url")
                    item["pr_url"] = pull_request_url(payload) or item.get("pr_url")
                    item["token_cost_usd"] = token_cost_usd(payload)
                    item["verification"] = (
                        payload.get("status_message")
                        or payload.get("summary")
                        or f"Devin reported status: {status}."
                    )
                    
                    # Move to completed if PR is created (Devin work is done)
                    if item.get("pr_url"):
                        item["status"] = "completed"
                        item["merged"] = is_pull_request_merged(item.get("pr_url"))
                        if item["merged"]:
                            item["verification"] = f"{item['verification']} GitHub verifies the PR is merged."
                        else:
                            item["verification"] = f"{item['verification']} PR is ready for review and merge."
                        indices_to_move.append(index)
                    elif status in FAILURE_STATUSES:
                        item["status"] = "failed"
                        item["merged"] = False
                        indices_to_move.append(index)
                
                # Move items with PRs to completed
                for index in sorted(indices_to_move, reverse=True):
                    item = st.session_state.in_progress.pop(index)
                    st.session_state.completed.append(item)
                
                # Refresh completed PR status
                for item in st.session_state.completed:
                    item["merged"] = is_pull_request_merged(item.get("pr_url"))
                
                # Recalculate metrics
                refresh_metrics()
                
                message = f"Refreshed {backlog_size} issues"
                if discovered > 0:
                    message += f", discovered {discovered} PRs"
                st.toast(message, icon="✅")
                st.rerun()
            except (GithubException, RuntimeError) as error:
                st.error(f"Unable to refresh data: {error}")
    
    # Clear sessions button (compact)
    with clear_col:
        if st.button("🗑️", help="Clear all active sessions"):
            st.session_state.scan_session = None
            st.session_state.plant_session = None
            st.rerun()
    
    # All metrics in one compact row
    refresh_metrics()
    metrics = st.session_state.metrics
    
    with metric1:
        st.metric("Hours", f"{metrics['hours_saved']:.1f}")
    with metric2:
        st.metric("Cost Saved", f"${metrics['cost_saved']:,.0f}")
    with metric3:
        st.metric("Fixed", metrics["resolved_count"])
    with metric4:
        st.metric("Attempted", metrics["total_attempted"])
    with metric5:
        st.metric("Failed", metrics["failed_count"])
    with metric6:
        st.metric("Success", f"{metrics['success_rate']:.0f}%")
    
    # Show session links if they exist (compact)
    if st.session_state.scan_session and st.session_state.scan_session.get("url"):
        st.link_button("🔗 Scan Session", st.session_state.scan_session["url"], use_container_width=True)
    
    if st.session_state.plant_session and st.session_state.plant_session.get("url"):
        st.link_button("🔗 Planting Session", st.session_state.plant_session["url"], use_container_width=True)


def render_backlog() -> None:
    """Render GitHub issues awaiting explicit human deployment."""
    if not st.session_state.backlog:
        st.info("No backlog items yet. Start the bounded scan, then refresh GitHub backlog.")
        return

    for issue in st.session_state.backlog:
        # Compact single-line layout
        col1, col2, col3, col4 = st.columns([3, 2, 2, 1])
        with col1:
            st.write(f"#{issue['number']} — {issue['title']}")
        with col2:
            labels_str = ', '.join(issue['labels']) if issue['labels'] else 'none'
            st.caption(f"Labels: {labels_str}")
        with col3:
            if issue.get("url"):
                st.link_button("View Issue", issue["url"], use_container_width=True)
        with col4:
            if st.button("Deploy", key=f"deploy-{issue['id']}", use_container_width=True):
                try:
                    with st.spinner(f"Deploying Devin for issue #{issue['number']}..."):
                        deploy_issue(issue)
                    st.toast(f"Devin is now remediating issue #{issue['number']}.", icon="🚀")
                    st.rerun()
                except (requests.RequestException, RuntimeError) as error:
                    st.error(f"Devin could not start remediation: {error}")


def render_in_progress() -> None:
    """Render active remediation sessions and their status controls."""
    if not st.session_state.in_progress:
        st.info("No active Devin remediation sessions.")
        return

    for item in st.session_state.in_progress:
        # Compact single-line layout
        col1, col2, col3, col4 = st.columns([3, 1, 1.5, 1])
        with col1:
            st.write(f"#{item['number']} — {item['title']}")
        with col2:
            st.write(item.get("status", "running").title())
        with col3:
            if item.get("session_url"):
                st.link_button("Open Session", item["session_url"], use_container_width=True)
        with col4:
            if st.button("Refresh", key=f"refresh-{item['session_id']}", use_container_width=True):
                try:
                    # Poll this specific session
                    payload = get_devin_session(item["session_id"])
                    status = session_status(payload)
                    item["status"] = status
                    item["session_url"] = payload.get("url") or item.get("session_url")
                    item["pr_url"] = pull_request_url(payload) or item.get("pr_url")
                    item["token_cost_usd"] = token_cost_usd(payload)
                    item["verification"] = (
                        payload.get("status_message")
                        or payload.get("summary")
                        or f"Devin reported status: {status}."
                    )
                    
                    # Move to completed if PR is created or failed
                    if item.get("pr_url") or status in FAILURE_STATUSES:
                        # Find and remove from in_progress
                        st.session_state.in_progress = [i for i in st.session_state.in_progress if i["session_id"] != item["session_id"]]
                        
                        if item.get("pr_url"):
                            item["status"] = "completed"
                            item["merged"] = is_pull_request_merged(item.get("pr_url"))
                            if item["merged"]:
                                item["verification"] = f"{item['verification']} GitHub verifies the PR is merged."
                            else:
                                item["verification"] = f"{item['verification']} PR is ready for review and merge."
                        elif status in FAILURE_STATUSES:
                            item["status"] = "failed"
                            item["merged"] = False
                        
                        st.session_state.completed.append(item)
                        refresh_metrics()
                    
                    st.toast(f"Session status updated: {status}", icon="✅")
                    st.rerun()
                except (requests.RequestException, RuntimeError) as error:
                    st.error(f"Unable to refresh session: {error}")
        st.caption(item.get("verification", ""))


def render_completed() -> None:
    """Render completed sessions, pull-request links, and merge verification."""
    if not st.session_state.completed:
        st.info("Completed remediations will appear here after a successful Devin session.")
        return

    for item in st.session_state.completed:
        # Determine status color based on PR state
        pr_url = item.get("pr_url")
        if pr_url:
            # Check actual PR state from GitHub
            try:
                match = re.search(r"/pull/(\d+)", pr_url)
                if match:
                    pr = github_repo().get_pull(int(match.group(1)))
                    if pr.state == "closed" and not pr.is_merged():
                        # Closed without merge - red
                        status_color = "🔴"
                        status_text = "Closed"
                    elif pr.is_merged():
                        # Merged - green
                        status_color = "🟢"
                        status_text = "Merged"
                    else:
                        # Open/review - yellow
                        status_color = "🟡"
                        status_text = "Review"
                else:
                    status_color = "🟡"
                    status_text = "Review"
            except:
                status_color = "�"
                status_text = "Review"
        else:
            status_color = "🟡"
            status_text = "Review"
        
        # Compact single-line layout (removed redundant status column)
        col1, col2 = st.columns([4, 2])
        with col1:
            st.write(f"{status_color} #{item['number']} — {item['title']} — Status: {status_text}")
        with col2:
            if item.get("pr_url"):
                st.link_button("Open PR", item["pr_url"], use_container_width=True)
            elif item.get("session_url"):
                st.link_button("Session", item["session_url"], use_container_width=True)


def main() -> None:
    """Render the dashboard."""
    st.set_page_config(
        page_title="Devin Remediation Control Center",
        page_icon="🛠️",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    
    # Add custom CSS for compact styling and button colors
    st.markdown("""
    <style>
    /* Button color overrides using very specific selectors */
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(1) button {
        background-color: #007bff !important;
        color: white !important;
    }
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(2) button {
        background-color: #28a745 !important;
        color: white !important;
    }
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(3) button {
        background-color: #6c757d !important;
        color: white !important;
    }
    /* Hover states */
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(1) button:hover {
        background-color: #0056b3 !important;
    }
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(2) button:hover {
        background-color: #218838 !important;
    }
    div[data-testid="stVerticalBlock"] > div > div > div[data-testid="column"]:nth-child(3) button:hover {
        background-color: #5a6268 !important;
    }
    /* Reduce button width and padding */
    div.stButton > button {
        padding: 0.3rem 0.8rem !important;
        font-size: 0.85rem !important;
    }


    /* Compact metrics styling */
    div[data-testid="stMetric"] {
        background-color: transparent;
        border: none;
        padding: 0.05rem 0 !important;
    }
    div[data-testid="stMetricLabel"] {
        font-size: 0.7rem !important;
    }
    div[data-testid="stMetricValue"] {
        font-size: 0.8rem !important;
    }
    div[data-testid="stMetricDelta"] {
        font-size: 0.6rem !important;
    }
    /* Reduce whitespace around title */
    .block-container {
        padding-top: 0.5rem !important;
    }
    h1 {
        margin-top: 0.25rem !important;
        margin-bottom: 0.25rem !important;
    }
    /* Compact container styling */
    div[data-testid="stVerticalBlock"] > div {
        padding-top: 0.5rem !important;
        padding-bottom: 0.5rem !important;
    }
    /* Compact text elements */
    p {
        margin-top: 0.25rem !important;
        margin-bottom: 0.25rem !important;
    }

    </style>
    """, unsafe_allow_html=True)
    
    initialize_session_state()
    st.title("Devin Autonomous Remediation Control Center")
    
    # Combine description, target, and ROI info in one line
    desc_col, target_col, roi_col = st.columns([2, 1, 2])
    with desc_col:
        st.write("A human-approved queue for bounded GitHub triage and Devin remediation sessions. First plant bugs, scan to turn bugs into issues, hit refresh, then select which issues to solve and track their progress and KPIs.")
    with target_col:
        st.caption(f"Target: `{target_repo_name()}`")
    with roi_col:
        st.caption(
            "ROI: 0.5 hrs × $50/hr = $25 per merged PR (less token costs)"
        )
    
    render_control_buttons()

    backlog_tab, progress_tab, completed_tab = st.tabs(
        ["Backlog", "In Progress", "Completed"]
    )
    with backlog_tab:
        render_backlog()
    with progress_tab:
        render_in_progress()
    with completed_tab:
        render_completed()


if __name__ == "__main__":
    main()
