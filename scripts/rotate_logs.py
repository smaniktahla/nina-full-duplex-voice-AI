#!/usr/bin/env python3
"""Rotate and expire Nina's diagnostic logs. Author: Claude (Claude Code on AI2).

Dry run unless told otherwise; nothing is installed to run it by itself.
  rotate_logs.py                 report what each step would do
  rotate_logs.py --rotate        copy each log that is at least --min-mb into a dated .gz next to it, then empty the original
                                 (copy-then-truncate: the service keeps its file open for appending). Nothing is lost; no deletion.
  rotate_logs.py --prune         delete rotated archives older than the retention limit (retention.log_days, default 7).
                                 Only archives this script made are ever deleted; the live logs never are.
Log lines carry no dates, so age is the archive's date: the first --rotate archives everything written so far as one file.
Only diagnostic logs are covered: enrollment, identity evidence and claims have their own policies (live/retention.py)."""
import argparse
import gzip
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "live"))
import retention  # noqa: E402

HOME = os.path.expanduser("~")
LOGS = [os.path.join(HOME, ".local/share/nina/server.log"), os.path.join(HOME, ".local/share/needle_voice/sessions.jsonl")]
STAMP = re.compile(r"\.(\d{8}-\d{6})\.gz$")


def archives(log):
    d, base = os.path.split(log)
    out = []
    for name in os.listdir(d):
        m = STAMP.search(name)
        if name.startswith(base + ".") and m:
            out.append((time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S")), os.path.join(d, name)))
    return sorted(out)


def rotate(log, now, apply):
    size = os.path.getsize(log)
    dest = "%s.%s.gz" % (log, time.strftime("%Y%m%d-%H%M%S", time.localtime(now)))
    print("%s %s (%.1f MB) -> %s" % ("rotate" if apply else "would rotate", log, size / 1e6, os.path.basename(dest)))
    if not apply:
        return
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw, open(log, "rb") as src, gzip.GzipFile(fileobj=raw, mode="wb") as out:
        copied = 0
        for chunk in iter(lambda: src.read(1 << 20), b""):
            out.write(chunk)
            copied += len(chunk)
    with open(log, "r+b") as live:                                   # only what was copied goes: lines written meanwhile are kept
        rest = live.read()[copied:]
        live.seek(0)
        live.write(rest)
        live.truncate()


def prune(log, now, days, apply):
    for stamp, path in archives(log):
        if now - stamp > days * 86400:
            print("%s %s (%.1f MB, %d days old)" % ("delete" if apply else "would delete", path, os.path.getsize(path) / 1e6, (now - stamp) // 86400))
            if apply:
                os.remove(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rotate", action="store_true", help="actually rotate (default: dry run)")
    ap.add_argument("--prune", action="store_true", help="actually delete expired archives (default: dry run)")
    ap.add_argument("--min-mb", type=float, default=1.0, help="rotate logs at least this big")
    ap.add_argument("--days", type=float, help="archive age limit (default: retention.log_days)")
    ap.add_argument("logs", nargs="*", default=LOGS)
    a = ap.parse_args(argv)
    days, now = a.days or retention.config()["log_days"], time.time()
    for log in a.logs:
        if os.path.exists(log) and os.path.getsize(log) >= a.min_mb * 1e6:
            rotate(log, now, a.rotate)
        elif os.path.exists(log):
            print("keep %s (%.2f MB, under %.1f MB)" % (log, os.path.getsize(log) / 1e6, a.min_mb))
        prune(log, now, days, a.prune)
    if not (a.rotate or a.prune):
        print("dry run: nothing changed")


if __name__ == "__main__":
    main()
