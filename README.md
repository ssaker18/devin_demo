# Devin Autonomous Remediation Control Center

A Dockerized Streamlit control center for a human-in-the-loop Devin remediation
workflow. It manages a bounded 10-regression exercise in
[`ssaker18/devin_superset`](https://github.com/ssaker18/devin_superset), tracks
GitHub issues, starts focused remediation sessions, and verifies merged pull
requests before adding their estimated ROI to the KPI bar.

## What it does

- **🐛 Plant 10 Bugs** starts a specifically bounded Devin session that
  introduces ten non-security, behavior-level regressions and merges its PR
  into the evaluation fork. The UI requires an explicit acknowledgement first.
- **🔍 Scan Repo** starts a second bounded Devin session. It inspects only those
  ten known behaviors, opens one labeled GitHub issue per regression, and does
  not edit source code.
- **🔄 Refresh** globally refreshes all data: GitHub issues, active Devin sessions, PR status, and metrics in one action.
- **Backlog tab** displays GitHub issues awaiting remediation. A human explicitly chooses
  an issue before **Deploy Devin** starts a narrow remediation session.
- **In Progress tab** shows active Devin sessions with individual **Refresh** buttons to check session status.
  Sessions move to **Completed** when Devin creates a PR or fails.
- **Completed tab** shows all completed remediations with PR links and color-coded status:
  - 🟢 **Merged** (green) - PR was successfully merged
  - 🟡 **Review** (yellow) - PR is open and awaiting review  
  - 🔴 **Closed** (red) - PR was closed without merging (not useful)
  Only merged remediation PRs contribute to engineering-hours and cost-saved metrics.
- **ROI Metrics** display real-time engineering hours saved, cost saved, and issues
  remediated based on merged pull requests.

## Setup

### Prerequisites

- Docker and Docker Compose installed
- A GitHub account with access to the target repository
- A Devin account with API access

### Step 1: GitHub Repository Setup

1. **Fork the target repository** (if not already done)
   - Navigate to the repository you want to use for evaluation
   - Click "Fork" to create your own copy

2. **Enable GitHub Issues** on your fork
   - Go to your fork's repository settings: `https://github.com/YOUR_USERNAME/YOUR_REPO/settings`
   - Scroll down to the "Features" section
   - Check the box for "Issues"
   - Click "Save changes"

3. **Configure Devin GitHub App integration**
   - Sign in to [Devin](https://devin.ai)
   - Go to **Settings → Integrations → GitHub**
   - Select **Add Connection**
   - Authorize GitHub with your personal account
   - Choose **Only select repositories**
   - Select your forked repository
   - Complete the installation

### Step 2: Environment Configuration

1. Create the local environment file.

   ```bash
   cp .env.example .env
   ```

   `.env` is excluded from Git and the Docker build context, so secrets are
   supplied only by Docker Compose at runtime.

2. Set the required values in `.env`:

   **Why these credentials are needed:**
   - `GITHUB_TOKEN`: Required for the control center to read/write GitHub issues, check PR status, and verify merges
   - `DEVIN_API_KEY`: Authenticates Devin API requests to start and manage autonomous coding sessions
   - `DEVIN_ORG_ID`: Identifies your Devin organization for session management and billing
   - `TARGET_REPO`: Specifies which repository Devin should work on

   **GitHub Token:**

   **GitHub Token:**
   - Go to GitHub Settings → Developer settings → Personal access tokens → Tokens (classic)
   - Click "Generate new token (classic)"
   - Add a descriptive note like "Devin Demo Control Center"
   - Select expiration period (recommend 90 days or no expiration for development)
   - Choose scopes:
     - For public repositories: `public_repo` 
     - For private repositories: `repo` (full control)
   - Click "Generate token"
   - **Important**: Copy the token immediately (you won't see it again)
   - Set in `.env`: `GITHUB_TOKEN=ghp_your_copied_token_here`

   **Devin API Credentials:**
   - In Devin, go to **Settings → Service users**
   - Create a service user named `devin-demo-control-center`
   - Choose the **Member** role
   - Click **Generate API key** and copy the one-time `cog_...` key
   - Copy the **Organization ID** from the same page
   - Set as:
     ```
     DEVIN_API_KEY=cog_your_service_user_key
     DEVIN_ORG_ID=your_devin_organization_id
     ```

   **Target Repository:**
   - Set to your forked repository: `TARGET_REPO=your_username/your_repo`
   - Defaults to `ssaker18/devin_superset` if not specified

### Step 3: Start the Control Center

```bash
docker compose up --build
```

The application will be available at [http://localhost:8501](http://localhost:8501).

### Troubleshooting

**"GitHub Issues are disabled" error:**
- Ensure Issues are enabled in your fork's repository settings
- Verify your GitHub token has the correct permissions (`public_repo` or `repo`)

**GitHub token authentication errors:**
- Double-check the token is correctly copied (no extra spaces or characters)
- Verify the token hasn't expired
- Confirm the token has the required scopes for your repository type
- Try regenerating the token if you suspect it was corrupted during copy

**"Unable to start the scan" or Devin API errors:**
- Check that `DEVIN_API_KEY` and `DEVIN_ORG_ID` are correctly set
- Verify the Devin GitHub App has access to your target repository
- Ensure your Devin service user has the proper permissions

**"No backlog items yet" message:**
- First run the "Plant 10 Bugs" workflow to introduce regressions
- Then run "Scan Repo" to detect them and create GitHub issues
- Finally, click "Refresh" to load the issues into the control center

**Docker container fails to start:**
- Ensure Docker and Docker Compose are installed and running
- Check that the `.env` file exists in the project root
- Verify all required environment variables are set in `.env`
- Try `docker compose down` then `docker compose up --build`

## Evaluation flow

1. Click **🐛 Plant 10 Bugs** and acknowledge the warning to start the regression planting session
2. Wait for the planting Devin session to open and merge its PR into `main`
3. Click **🔍 Scan Repo** to start the bounded triage session
4. Once the triage session has opened its issues, click **🔄 Refresh** to load all data
5. In the **Backlog** tab, choose a single issue and select **Deploy Devin**
6. Use the **Refresh** button in the **In Progress** tab to check session status. Devin creates a PR but does not merge it
7. Approve and merge the PR through GitHub manually
8. Click the global **🔄 Refresh** button to verify PR merge status and update ROI metrics for merged PRs

## API behavior

The app uses Devin's current organization-scoped API:
`POST https://api.devin.ai/v3/organizations/{org_id}/sessions` and
`GET https://api.devin.ai/v3/organizations/{org_id}/sessions/{session_id}`.
Each request uses a Bearer-authenticated service-user key, includes the target
repository, and caps a session at eight ACUs. The control center treats
`finished`, `completed`, and `exit` as successful terminal states.

Devin session responses do not always expose a USD token cost. When one of
`token_cost_usd`, `cost_usd`, or `cost` is present, it is deducted from the ROI
calculation. Otherwise, the tracked token cost remains zero while the GitHub
merge gate still keeps the leadership metrics conservative.

## Event-Driven Architecture

### Current Implementation (Demo Mode)
The current implementation uses button-driven triggers for controllable demonstration purposes. This allows the entire workflow to be shown in a single session while maintaining human oversight and safety. The core automation logic is the same regardless of trigger method.

### Production Event-Driven Extensions
The system is designed to be easily extended for true event-driven automation in production environments:

#### 1. GitHub Webhook Triggers
Add webhook endpoints to automatically trigger remediation when:
- New issues are created with specific labels (e.g., `devin-demo`, `autonomous-remediation`)
- Pull requests are opened/closed/merged
- Repository branches are updated

**Implementation:**
```python
# Add Flask/FastAPI endpoint for GitHub webhooks
@app.post('/webhook/github')
def github_webhook(payload: dict):
    if payload.get('action') == 'opened' and 'devin-demo' in payload.get('issue', {}).get('labels', []):
        issue = payload['issue']
        deploy_issue({
            'number': issue['number'],
            'title': issue['title'],
            'url': issue['html_url'],
            'body': issue['body']
        })
    return {"status": "triggered"}
```

#### 2. Scheduled/Periodic Triggers
Set up automated scans on a schedule:
- Daily security vulnerability scans
- Weekly dependency upgrade checks
- Monthly code quality assessments

**Implementation:**
```python
# Add cron job or scheduler
from apscheduler.schedulers.background import BackgroundScheduler

scheduler = BackgroundScheduler()
scheduler.add_job(scan_repository, 'interval', hours=24)  # Daily scan
scheduler.start()
```

#### 3. External Event Triggers
Respond to external systems:
- Vulnerability scanner results (Snyk, Dependabot)
- CI/CD pipeline failures
- Monitoring alerts
- Dependency update notifications

**Implementation:**
```python
# Add REST API endpoint for external triggers
@app.post('/api/trigger-remediation')
def trigger_remediation(issue_data: dict):
    deploy_issue(issue_data)
    return {"status": "session_started", "session_id": session_id}
```

### Architecture Benefits
The event-driven approach provides:
- **Immediate Response**: Issues are addressed as soon as they're detected
- **Scalability**: Handles high volumes of issues without manual intervention
- **Consistency**: Standardized remediation process across all triggers
- **Observability**: All events are logged and tracked in the same dashboard

### Production Deployment Considerations
- **Authentication**: Add webhook signature verification for GitHub
- **Rate Limiting**: Implement throttling to prevent API abuse
- **Error Handling**: Robust retry logic and failure notifications
- **Security**: Ensure only authorized events trigger remediation
- **Monitoring**: Enhanced logging and alerting for production events

The transition from demo to production is straightforward - the core `start_devin_session()`, `get_devin_session()`, and `remediation_prompt()` functions remain unchanged. Only the trigger mechanism needs to be added.
