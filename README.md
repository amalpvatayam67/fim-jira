# File Integrity Monitoring (FIM) + Jira Auto-Ticketing
A step-by-step guide to monitor a folder for file integrity changes and automatically create Jira issues. The script only creates a ticket **when changes are detected**.

---

## 1) What you get
- Recursively scans a folder, computes **SHA-256** (or MD5) file hashes.
- Saves a **baseline snapshot** of hashes.
- On added/removed/modified files, creates a **Jira issue** with a detailed summary.
- Designed to run via **cron** (or systemd timer).
- Works with **Jira Cloud** (email + API token) and **Jira Data Center/Server** (Personal Access Token).

> Email notifications: Jira Cloud usually won’t email you for events done by *your* account (including API token). Use the **Automation** rule in §7 to send an email on every new ticket.

---

## 2) Requirements
- Linux/macOS/WSL
- Python 3.9+
- `pip`, `venv`
- Network access to your Jira site (HTTPS)
- Optional: `curl`, `jq` for quick API tests

---

## 3) Project layout (example)
```
fim-jira/
├─ .venv/                      (virtualenv)
├─ monitor_fim_jira.py         (the FIM script)
├─ requirements.txt            (requests, python-dotenv)
└─ .env                        (config – keep secret, do not commit)
```

Install deps:
```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

---

## 4) Configure `.env`
> **Do not commit this file**. Keep it private. Use placeholders below.

**Minimal template (Jira Cloud):**
```ini
# ---------- Monitoring ----------
# Absolute path to the folder you want to monitor
MONITOR_DIR=/home/amal/Desktop/dummy_server

# Keep state/log OUTSIDE the monitored folder
STATE_FILE=/home/amal/Desktop/Tools/fim-jira/.fim_state_dummy_server.json
LOG_FILE=/home/amal/Desktop/Tools/fim-jira/fim.log

HASH_ALGO=sha256
EXCLUDE_GLOBS=*.tmp,*.swp,.git/*

# ---------- Jira (Cloud) ----------
JIRA_AUTH_METHOD=basic
JIRA_BASE_URL=https://<your-site>.atlassian.net
JIRA_EMAIL=<your-atlassian-email>
JIRA_API_TOKEN=<YOUR_API_TOKEN>     # Create once at id.atlassian.com → API tokens
JIRA_PROJECT_KEY=SEC                # e.g., SEC
JIRA_ISSUE_TYPE=Task                # Use an issue type that exists in your project

# ---------- Behavior ----------
JIRA_LABELS=fim,autocreated
DRY_RUN=false
VERIFY_TLS=true
MAX_TICKET_LINES=1000
```

**Jira Data Center/Server (instead of the Cloud block above):**
```ini
JIRA_AUTH_METHOD=bearer
JIRA_BASE_URL=https://jira.internal.example.com
JIRA_BEARER_TOKEN=<YOUR_PAT>
JIRA_PROJECT_KEY=SEC
JIRA_ISSUE_TYPE=Task
```

**Security tips**
- `chmod 600 .env`
- Add `.env` to `.gitignore`
- Rotate token if it’s ever exposed (revoke & create a new one).

---

## 5) Initial baseline & one-off test
From the project folder:
```bash
. .venv/bin/activate

# 1) Baseline (saves current state; NO ticket)
python monitor_fim_jira.py --env .env --init --verbose

# 2) Make a small change inside MONITOR_DIR (add or edit a file)

# 3) One run now (creates a Jira issue)
python monitor_fim_jira.py --env .env --once --verbose
```
If configured correctly you’ll see `Created Jira ticket: SEC-###`.

**Why a ticket might fail**
- 400 “Specify a valid issue type” → set `JIRA_ISSUE_TYPE=Task` (or a type that exists).
- 400 “Operation value must be an Atlassian Document” → script uses **ADF** for `description` (v3). If using a custom script, send ADF or call API v2.
- 401/403 → wrong token/email or insufficient permissions to create issues in the project.

---

## 6) Run automatically with cron (every 15 minutes)
Edit the user crontab:
```bash
crontab -e
```
Paste one of these lines (replace the project path if different).

**Basic:**
```
*/15 * * * * /home/amal/Desktop/Tools/fim-jira/.venv/bin/python /home/amal/Desktop/Tools/fim-jira/monitor_fim_jira.py --env /home/amal/Desktop/Tools/fim-jira/.env --once >> /home/amal/Desktop/Tools/fim-jira/fim_cron.log 2>&1
```

**Safer (prevents overlap):**
```
*/15 * * * * flock -n /tmp/fim.lock /home/amal/Desktop/Tools/fim-jira/.venv/bin/python /home/amal/Desktop/Tools/fim-jira/monitor_fim_jira.py --env /home/amal/Desktop/Tools/fim-jira/.env --once >> /home/amal/Desktop/Tools/fim-jira/fim_cron.log 2>&1
```

Make sure cron service is running (Debian/Kali):
```bash
sudo systemctl enable --now cron
sudo systemctl status cron --no-pager
```

Watch logs:
```bash
tail -f /home/amal/Desktop/Tools/fim-jira/fim_cron.log
```

**Tip:** The job runs at minute 0/15/30/45. To test quicker, change `*/15` to `*/1` for a moment.

---

## 7) Get email notifications (Jira Automation)
By default, Jira Cloud does not email you for actions done by *you* (including your API token). Use Automation to email you on every new ticket.

**In a Business (JWM) project:**
1. Project settings → **Automation** → **Create rule**  
2. **Trigger** = **Work item created**  
3. **Action** = **Send email** → set Recipient, Subject, Body (e.g., include `{{issue.key}}`, `{{issue.url}}`)  
4. **Rule details → Actor**: set to **your user** *or* add **Automation for Jira** to the project under **Access/People** so it can view issues.
5. Turn on the rule.

(Optional) Auto-assign to you so you also get standard notifications:
- Action **Edit work item** → set **Assignee = you**.

---

## 8) How the script decides to create a ticket
- Each run scans `MONITOR_DIR` and compares to the last saved **state**.
- If **added/removed/modified** files exist → create a Jira issue with a human-readable summary + details.
- The script **ignores** its own state/log (store them **outside** MONITOR_DIR as in §4).

If you keep state/log inside the monitored folder, add them to `EXCLUDE_GLOBS` or they will appear as modifications each run.

---

## 9) Useful Jira API checks (optional; replace placeholders)
**Who am I (Cloud):**
```bash
curl -s -u "<EMAIL>:<API_TOKEN>" -H "Accept: application/json" "https://<your-site>.atlassian.net/rest/api/3/myself" | jq .
```
**Create a test issue (Cloud):**
```bash
curl -s -u "<EMAIL>:<API_TOKEN>" -H "Content-Type: application/json" \
  -d '{"fields":{"project":{"key":"SEC"},"summary":"Hello from API","issuetype":{"name":"Task"}}}' \
  "https://<your-site>.atlassian.net/rest/api/3/issue" | jq .
```

**Find allowed issue types for your project:**
```bash
curl -s -u "<EMAIL>:<API_TOKEN>" \
  -G --data-urlencode "projectKeys=SEC" --data-urlencode "expand=projects.issuetypes.fields" \
  "https://<your-site>.atlassian.net/rest/api/3/issue/createmeta" | jq -r '.projects[0].issuetypes[].name'
```

> Never paste your real token in a shared file or screenshot. Rotate immediately if exposed.

---

## 10) Troubleshooting
- **No ticket created**
  - No actual file changes; or `DRY_RUN=true`.
  - Missing Jira config → script logs which keys are missing.
- **400 invalid issue type** → use a type that exists (e.g., `Task`). See API call above.
- **400 ADF description** → ensure your script sends **ADF** for `description` on Cloud v3 (this repo does). As a fallback, use API v2.
- **401/403** → wrong/expired token or no permission to create issues.
- **No email** → add the **Send email** automation; ensure **Actor** can view the project.
- **Tickets created every run** → you are monitoring the state/log files. Move them outside `MONITOR_DIR` (or exclude them) and re-baseline.
- **TLS/SSL errors** (Kali, proxies) → disable intercepting proxy for `*.atlassian.net`, reset Firefox TLS prefs, or set `VERIFY_TLS=false` only for trusted internal Jira.

---

## 11) Uninstall / disable
- Remove cron job: `crontab -e` → delete the line → save.
- Stop systemd timer (if used): `sudo systemctl disable --now fim.timer`.
- Delete the state file if you want a clean restart.

---

## 12) Security checklist
- Keep `.env` private (`chmod 600 .env`, `.gitignore`).
- Rotate API tokens regularly.
- Prefer a **service/bot account** for production.
- Limit token scope/permissions where possible.

---

## 13) Example paths used in this guide
- Project dir: `/home/amal/Desktop/Tools/fim-jira`
- Monitor dir: `/home/amal/Desktop/dummy_server`
- Cron log: `/home/amal/Desktop/Tools/fim-jira/fim_cron.log`

---

**Done!** If you want a one-liner to install the cron job for your exact paths:
```bash
( crontab -l 2>/dev/null; echo '*/15 * * * * /home/amal/Desktop/Tools/fim-jira/.venv/bin/python /home/amal/Desktop/Tools/fim-jira/monitor_fim_jira.py --env /home/amal/Desktop/Tools/fim-jira/.env --once >> /home/amal/Desktop/Tools/fim-jira/fim_cron.log 2>&1' ) | crontab -
```
