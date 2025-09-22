#!/usr/bin/env python3
"""
File Integrity Monitor (FIM) with Jira auto-ticketing.

- Recursively scans a folder, computes SHA256 (or MD5) of files, and stores state.
- On differences (added/modified/deleted), optionally creates a Jira ticket via REST API.
- Designed to be invoked periodically via cron/systemd; also supports --once (single run).

Author: ChatGPT
License: MIT
"""
import argparse
import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Tuple, List, Optional

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None

import requests


# ----------------------------- Config via ENV -----------------------------
def load_config(env_path: Optional[str]) -> dict:
    if env_path and Path(env_path).exists() and load_dotenv:
        load_dotenv(env_path)

    cfg = {
        # Monitoring
        "MONITOR_DIR": os.getenv("MONITOR_DIR", ""),
        "STATE_FILE": os.getenv("STATE_FILE", ""),
        "HASH_ALGO": os.getenv("HASH_ALGO", "sha256").lower(),
        "EXCLUDE_GLOBS": os.getenv("EXCLUDE_GLOBS", ""),

        # Jira
        # e.g. https://yourorg.atlassian.net
        "JIRA_BASE_URL": os.getenv("JIRA_BASE_URL", ""),
        # for basic auth (Jira Cloud)
        "JIRA_EMAIL": os.getenv("JIRA_EMAIL", ""),
        # for basic auth (Jira Cloud)
        "JIRA_API_TOKEN": os.getenv("JIRA_API_TOKEN", ""),
        # basic | bearer
        "JIRA_AUTH_METHOD": os.getenv("JIRA_AUTH_METHOD", "basic").lower(),
        # for Jira DC with PAT
        "JIRA_BEARER_TOKEN": os.getenv("JIRA_BEARER_TOKEN", ""),
        # e.g. SEC
        "JIRA_PROJECT_KEY": os.getenv("JIRA_PROJECT_KEY", ""),
        "JIRA_ISSUE_TYPE": os.getenv("JIRA_ISSUE_TYPE", "Incident"),
        "JIRA_LABELS": [x.strip() for x in os.getenv("JIRA_LABELS", "fim,autocreated").split(",") if x.strip()],
        "JIRA_COMPONENTS": [x.strip() for x in os.getenv("JIRA_COMPONENTS", "").split(",") if x.strip()],

        # Behavior
        "DRY_RUN": os.getenv("DRY_RUN", "false").lower() in ("1", "true", "yes", "y"),
        "LOG_FILE": os.getenv("LOG_FILE", ""),
        "VERIFY_TLS": os.getenv("VERIFY_TLS", "true").lower() not in ("0", "false", "no", "n"),
        "MAX_TICKET_LINES": int(os.getenv("MAX_TICKET_LINES", "1000")),
    }

    # Default paths
    if not cfg["MONITOR_DIR"]:
        raise SystemExit("MONITOR_DIR is required (path to monitor)")
    if not cfg["STATE_FILE"]:
        cfg["STATE_FILE"] = str(
            Path(cfg["MONITOR_DIR"]).absolute() / ".fim_state.json")
    if not cfg["LOG_FILE"]:
        cfg["LOG_FILE"] = str(Path(cfg["MONITOR_DIR"]).absolute() / "fim.log")

    if cfg["HASH_ALGO"] not in ("sha256", "md5"):
        raise SystemExit("HASH_ALGO must be 'sha256' or 'md5'")

    if cfg["JIRA_AUTH_METHOD"] not in ("basic", "bearer"):
        raise SystemExit("JIRA_AUTH_METHOD must be 'basic' or 'bearer'")

    return cfg


# ----------------------------- Logging -----------------------------------
def setup_logging(log_file: str, verbose: bool):
    log = logging.getLogger("fim")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    sh.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear()
    log.addHandler(sh)
    if log_file:
        fh = logging.FileHandler(log_file)
        fh.setFormatter(fmt)
        fh.setLevel(logging.DEBUG)
        log.addHandler(fh)
    return log


# ----------------------------- Hashing -----------------------------------
def file_hash(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def should_exclude(path: Path, monitor_root: Path, patterns: List[str]) -> bool:
    if not patterns:
        return False
    rel = str(path.relative_to(monitor_root))
    import fnmatch
    for pat in patterns:
        pat = pat.strip()
        if not pat:
            continue
        if fnmatch.fnmatch(rel, pat):
            return True
    return False


def scan_dir(root: Path, algo: str, exclude_globs: List[str],
             log: logging.Logger, absolute_excludes: Optional[set] = None) -> Dict[str, Dict]:
    absolute_excludes = absolute_excludes or set()
    out = {}
    for p in root.rglob("*"):
        if p.is_file():
            try:
                if p.resolve() in absolute_excludes:
                    continue
            except Exception:
                pass
            if should_exclude(p, root, exclude_globs):
                continue
            try:
                stat = p.stat()
                out[str(p.relative_to(root))] = {
                    "hash": file_hash(p, algo),
                    "size": stat.st_size,
                    "mtime": int(stat.st_mtime),
                }
            except Exception as e:
                log.warning(f"Skipping {p}: {e}")
    return out


# ----------------------------- State -------------------------------------
def load_state(state_file: Path) -> Dict:
    if state_file.exists():
        try:
            return json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state_file: Path, data: Dict):
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(state_file)


# ----------------------------- Diffing -----------------------------------
def diff_states(old: Dict, new: Dict) -> Tuple[List[str], List[str], List[str]]:
    old_keys = set(old.keys())
    new_keys = set(new.keys())
    added = sorted(list(new_keys - old_keys))
    removed = sorted(list(old_keys - new_keys))
    modified = []
    for k in sorted(old_keys & new_keys):
        if old[k]["hash"] != new[k]["hash"] or old[k].get("size") != new[k].get("size"):
            modified.append(k)
    return added, removed, modified


def text_to_adf(text: str) -> dict:
    content = []
    for line in text.splitlines():
        if line.strip():
            content.append({"type": "paragraph",
                            "content": [{"type": "text", "text": line}]})
        else:
            content.append({"type": "paragraph", "content": []})
    return {"version": 1, "type": "doc", "content": content}


# For Jira Cloud (basic auth) use ADF; DC often accepts plain text
# desc_field = text_to_adf(
#     description) if cfg["JIRA_AUTH_METHOD"] == "basic" else description

# ----------------------------- Jira --------------------------------------


def jira_create_issue(cfg: dict, title: str, description: str, log: logging.Logger) -> Optional[str]:
    if cfg["DRY_RUN"]:
        log.info("[DRY-RUN] Would create Jira ticket: %s", title)
        return None

    base = cfg["JIRA_BASE_URL"].rstrip("/")
    if not base:
        log.warning("Jira base URL empty; skipping ticket.")
        return None

    url = f"{base}/rest/api/3/issue"
    headers = {"Accept": "application/json",
               "Content-Type": "application/json"}

    # Auth
    auth = None
    if cfg["JIRA_AUTH_METHOD"] == "basic":
        auth = (cfg["JIRA_EMAIL"], cfg["JIRA_API_TOKEN"])
        if not (cfg["JIRA_EMAIL"] and cfg["JIRA_API_TOKEN"]):
            log.error(
                "Basic auth selected but JIRA_EMAIL or JIRA_API_TOKEN not set.")
            return None
    else:
        if not cfg["JIRA_BEARER_TOKEN"]:
            log.error("Bearer auth selected but JIRA_BEARER_TOKEN not set.")
            return None
        headers["Authorization"] = f"Bearer {cfg['JIRA_BEARER_TOKEN']}"

    # 🔸 IMPORTANT: build description in ADF for Cloud (v3)
    desc_field = text_to_adf(
        description) if cfg["JIRA_AUTH_METHOD"] == "basic" else description

    components = [{"name": c} for c in cfg["JIRA_COMPONENTS"]]
    payload = {
        "fields": {
            "project": {"key": cfg["JIRA_PROJECT_KEY"]},
            "summary": title,
            "issuetype": {"name": cfg["JIRA_ISSUE_TYPE"]},  # e.g., Task
            "labels": cfg["JIRA_LABELS"],
            "description": desc_field,
        }
    }
    if components:
        payload["fields"]["components"] = components

    try:
        resp = requests.post(url, headers=headers, json=payload,
                             auth=auth, timeout=30, verify=cfg["VERIFY_TLS"])
    except Exception as e:
        log.error("Jira request error: %s", e)
        return None

    if resp.status_code not in (200, 201):
        log.error("Jira create failed (%s): %s", resp.status_code, resp.text)
        return None

    key = resp.json().get("key")
    log.info("Created Jira ticket: %s", key)
    return key


def build_description(monitor_dir: Path, algo: str,
                      added: List[str], removed: List[str], modified: List[str],
                      new_state: Dict, max_lines: int) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    lines = []
    lines.append(f"*FIM Alert* on `{monitor_dir}` at {ts} (hash={algo})")
    if added:
        lines.append("\n*Added files:*")
        for f in added:
            meta = new_state.get(f, {})
            lines.append(
                f"- `{f}` size={meta.get('size', '?')} hash={meta.get('hash', '')}")
    if removed:
        lines.append("\n*Removed files:*")
        for f in removed:
            lines.append(f"- `{f}`")
    if modified:
        lines.append("\n*Modified files:*")
        for f in modified:
            meta = new_state.get(f, {})
            lines.append(
                f"- `{f}` new_hash={meta.get('hash', '')} size={meta.get('size', '?')}")

    desc = "\n".join(lines)
    sl = desc.splitlines()
    if len(sl) > max_lines:
        head = sl[:max_lines]
        head.append(f"\n...(truncated, {len(sl)-max_lines} more lines)")
        desc = "\n".join(head)
    return desc


# ----------------------------- Main --------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="File Integrity Monitor with Jira auto-ticketing"
    )
    parser.add_argument("--env", help="Path to .env file (optional)")
    parser.add_argument("--once", action="store_true",
                        help="Run once and exit")
    parser.add_argument("--init", action="store_true",
                        help="Initialize state file without alerting")
    parser.add_argument("--verbose", action="store_true",
                        help="Verbose logging")
    args = parser.parse_args()

    cfg = load_config(args.env)
    log = setup_logging(cfg["LOG_FILE"], args.verbose)

    root = Path(cfg["MONITOR_DIR"]).expanduser().resolve()
    state_file = Path(cfg["STATE_FILE"]).expanduser().resolve()

    if not root.exists() or not root.is_dir():
        log.error("MONITOR_DIR does not exist or is not a directory: %s", root)
        sys.exit(2)

    # Glob-style excludes from .env (relative to MONITOR_DIR)
    exclude_globs = [g.strip() for g in cfg["EXCLUDE_GLOBS"].split(
        ",")] if cfg["EXCLUDE_GLOBS"] else []

    # Absolute excludes: always ignore the state file; ignore the log if it lives under MONITOR_DIR
    absolute_excludes = {state_file.resolve()}
    log_path = Path(cfg["LOG_FILE"]).expanduser().resolve()
    if str(log_path).startswith(str(root)):
        absolute_excludes.add(log_path)

    # ---- Scan current snapshot (state/log are ignored) ----
    new_state = scan_dir(root, cfg["HASH_ALGO"],
                         exclude_globs, log, absolute_excludes)

    # ---- Load previous snapshot ----
    old = load_state(state_file)
    if args.init or not old:
        save_state(state_file, new_state)
        log.info("Initialized state at %s with %d files",
                 state_file, len(new_state))
        return

    # ---- Diff snapshots ----
    added, removed, modified = diff_states(old, new_state)
    if not (added or removed or modified):
        log.info("No changes detected. Files tracked: %d", len(new_state))
        save_state(state_file, new_state)  # refresh baseline
        return

    # ---- Compose ticket ----
    title = f"FIM: Changes detected in {root.name} (added={len(added)}, removed={len(removed)}, modified={len(modified)})"
    description = build_description(
        root, cfg["HASH_ALGO"], added, removed, modified, new_state, cfg["MAX_TICKET_LINES"]
    )

    # ---- Call Jira if configured ----
    missing = []
    if cfg["JIRA_AUTH_METHOD"] == "basic":
        for k in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY"):
            if not cfg.get(k):
                missing.append(k)
    else:
        for k in ("JIRA_BASE_URL", "JIRA_BEARER_TOKEN", "JIRA_PROJECT_KEY"):
            if not cfg.get(k):
                missing.append(k)

    if missing:
        log.warning(
            "Jira not fully configured (%s). Skipping ticket creation.", ", ".join(missing))
    else:
        jira_create_issue(cfg, title, description, log)

    # ---- Save new snapshot ----
    save_state(state_file, new_state)
    log.info("State updated. Files tracked: %d", len(new_state))


if __name__ == "__main__":
    main()
