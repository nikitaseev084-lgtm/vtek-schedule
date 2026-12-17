#!/usr/bin/env python3
"""Run from ~/vtek on Termux. Publishes only schedule data, never credentials."""
import argparse
import base64
import datetime
import fcntl
import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from getpass import getpass
from pathlib import Path
from urllib.error import HTTPError, URLError

URL = "https://api.github.com/repos/nikitaseev084-lgtm/vtek-schedule/contents/data.json"
BOOT = """
import getpass, runpy, sys
phone = sys.stdin.readline().rstrip('\\n')
used = False
def saved_phone(*args, **kwargs):
    global used
    if used:
        raise SystemExit(13)
    used = True
    return phone
getpass.getpass = saved_phone
runpy.run_path("sync.py", run_name="__main__")
"""

def local_data():
    with sqlite3.connect(Path("schedule.db").resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        rows = db.execute("SELECT date, lessons FROM schedule").fetchall()
    result = {}
    for date, raw in rows:
        datetime.datetime.strptime(date, "%d.%m.%Y")
        items = json.loads(raw)
        if not isinstance(items, list):
            raise ValueError("Invalid lessons")
        clean = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid lesson")
            n = item.get("number")
            subject = item.get("subject")
            if type(n) is not int or not 1 <= n <= 12 or n in seen or not isinstance(subject, str) or not subject.strip():
                raise ValueError("Invalid lesson")
            seen.add(n)
            lesson = {"number": n, "subject": subject}
            for k in ("teacher", "room"):
                value = item.get(k, "")
                if not isinstance(value, str):
                    raise ValueError("Invalid text")
                lesson[k] = value
            clean.append(lesson)
        result[date] = sorted(clean, key=lambda x: x["number"])
    if not result:
        raise ValueError("Empty database")
    return result

def request(token, method, url, payload=None):
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                 "User-Agent": "VTEK-calendar-publisher"}, method=method)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)

def publish(token):
    local = local_data()
    remote = request(token, "GET", URL + "?ref=main")
    old = json.loads(base64.b64decode(remote["content"]))
    if not isinstance(old, dict):
        raise ValueError("Invalid remote data")
    merged = dict(old)
    merged.update(local)
    if merged == old:
        print("GITHUB: NO CHANGES", flush=True)
        return
    content = json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    request(token, "PUT", URL, {"message": "Update VTEK schedule", "branch": "main",
        "sha": remote["sha"], "content": base64.b64encode(content.encode()).decode()})
    print("GITHUB: PUBLISHED", len(merged), "days", flush=True)

def sync(phone):
    # The existing lpond process holds this lock while it owns its MAX sync loop.
    with Path(".lpond.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("MAX: existing lpond process active; publishing its database only", flush=True)
            return
        proc = subprocess.run([sys.executable, "-c", BOOT], input=phone + "\n",
                              text=True, capture_output=True, timeout=300)
        if proc.returncode or "SYNC COMPLETE!" not in proc.stdout:
            print("MAX: sync failed; retaining saved data", flush=True)
        elif "CHECK MANUALLY" in proc.stdout or "ERROR:" in proc.stdout:
            print("MAX: some dates need manual review", flush=True)
        else:
            print("MAX: SYNC COMPLETE", flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish-only", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if not Path("schedule.db").is_file() or (not args.publish_only and not Path("sync.py").is_file()):
        sys.exit("Run from ~/vtek containing schedule.db and sync.py")
    with Path(".pages-sync.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Publisher already running")
        token = getpass("GitHub token: ").strip()
        if not token.startswith("github_pat_"):
            sys.exit("Use a fine-grained GitHub personal access token")
        phone = None if args.publish_only else getpass("MAX phone (+7...): ").strip()
        if phone is not None and not re.fullmatch(r"[+]?[0-9]{7,16}", phone):
            sys.exit("Invalid phone")
        print("AUTO UPDATE STARTED", flush=True)
        while True:
            try:
                if phone is not None:
                    sync(phone)
            except (subprocess.TimeoutExpired, OSError):
                print("MAX: sync error; retaining saved data", flush=True)
            try:
                publish(token)
            except HTTPError as e:
                print("GITHUB: HTTP", e.code, flush=True)
                if e.code in (401, 403, 404):
                    sys.exit("Check token expiration and repository Contents read/write permission")
            except (URLError, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as e:
                print("GITHUB: RETRY", type(e).__name__, flush=True)
            if args.once:
                return
            time.sleep(600)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nPublisher stopped")
