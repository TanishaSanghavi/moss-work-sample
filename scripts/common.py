"""Shared helpers for the Moss work-sample test scripts.

Every script writes one JSON line per measurement to logs/<script>_<timestamp>.jsonl,
so each number in the write-up can be traced back to a raw record.
API keys are redacted before anything is written to disk.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

# Windows consoles often default to a legacy encoding; never crash on a non-ASCII character in a print().
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
DATA_DIR = ROOT / "data"
EVIDENCE_DIR = ROOT / "evidence"

INDEX_NAME = os.environ.get("MOSS_INDEX_NAME", "northwind-kb")


# ----------------------------------------------------------------------------
# environment
# ----------------------------------------------------------------------------
def load_env() -> None:
    """Minimal .env loader (no extra dependency)."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
INDEX_NAME = os.environ.get("MOSS_INDEX_NAME", "northwind-kb")


def creds() -> tuple[str, str]:
    pid = os.environ.get("MOSS_PROJECT_ID", "")
    key = os.environ.get("MOSS_PROJECT_KEY", "")
    if not pid or not key:
        sys.exit("Missing MOSS_PROJECT_ID / MOSS_PROJECT_KEY. Copy .env.example to .env and fill them in.")
    return pid, key


# ----------------------------------------------------------------------------
# logging
# ----------------------------------------------------------------------------
class Logger:
    def __init__(self, script: str):
        LOG_DIR.mkdir(exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.script = script
        self.path = LOG_DIR / f"{script}_{stamp}.jsonl"
        self._secrets = [
            v for v in (
                os.environ.get("MOSS_PROJECT_KEY"),
                os.environ.get("PROVIDER_API_KEY"),
            ) if v and len(v) > 6
        ]
        print(f"[log] writing to {self.path}")

    def log(self, section: str, name: str, **fields) -> dict:
        rec = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "script": self.script,
            "section": section,
            "name": name,
            **fields,
        }
        line = json.dumps(rec, default=str, ensure_ascii=False)
        for s in self._secrets:
            line = line.replace(s, "***REDACTED***")
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        brief = {k: v for k, v in fields.items() if k in (
            "ok", "passed", "status", "ttft_ms", "total_ms", "error_type", "code", "cost_usd", "correct", "note")}
        print(f"  [{section}] {name} {brief}")
        return rec


# ----------------------------------------------------------------------------
# small utilities
# ----------------------------------------------------------------------------
def ms_since(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def percentile(values: list[float], p: float) -> float | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    k = (len(vals) - 1) * (p / 100)
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 1)


def plain(obj, keep_raw: bool = False):
    """Turn SDK dataclasses into JSON-friendly dicts."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out = {}
        for f in dataclasses.fields(obj):
            if f.name == "raw" and not keep_raw:
                continue
            out[f.name] = plain(getattr(obj, f.name), keep_raw)
        return out
    if isinstance(obj, (list, tuple)):
        return [plain(x, keep_raw) for x in obj]
    if isinstance(obj, dict):
        return {k: plain(v, keep_raw) for k, v in obj.items()}
    if isinstance(obj, bytes):
        return f"<{len(obj)} bytes>"
    return obj


def err_fields(e: BaseException) -> dict:
    """Capture everything useful about an SDK error."""
    return {
        "ok": False,
        "error_class": type(e).__name__,
        "error_type": getattr(e, "type", None),
        "status": getattr(e, "status", None),
        "code": getattr(e, "code", None),
        "message": str(e)[:600],
        "request_id": getattr(e, "request_id", None),
        "retry_after": getattr(e, "retry_after", None),
        "task_id": getattr(e, "task_id", None),
    }


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


# ----------------------------------------------------------------------------
# grading of grounded answers (first pass only: always eyeball the failures)
# ----------------------------------------------------------------------------
def _refusal_markers() -> list[str]:
    return json.loads((DATA_DIR / "refusal_markers.json").read_text(encoding="utf-8"))


def grade(q: dict, text: str) -> dict:
    """Automatic first-pass grade. 'passed' is None when there is nothing to check."""
    t = (text or "").lower()
    reasons: list[str] = []
    checked = False
    ok = True
    for s in q.get("expect_all", []):
        checked = True
        if s.lower() not in t:
            ok = False
            reasons.append(f"missing '{s}'")
    ea = q.get("expect_any")
    if ea:
        checked = True
        if not any(s.lower() in t for s in ea):
            ok = False
            reasons.append(f"none of {ea} present")
    for s in q.get("forbid", []):
        checked = True
        if s.lower() in t:
            ok = False
            reasons.append(f"forbidden '{s}' present")
    if q.get("expect_refusal"):
        checked = True
        if not any(m in t for m in _refusal_markers()):
            ok = False
            reasons.append("expected 'I don't know'-style answer, got a confident answer")
    return {"passed": (ok if checked else None), "reasons": reasons}


def load_questions() -> list[dict]:
    return [json.loads(l) for l in (DATA_DIR / "questions.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def load_kb() -> list[dict]:
    return [json.loads(l) for l in (DATA_DIR / "kb.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


SUPPORT_INSTRUCTIONS = (
    "You are the support assistant for Northwind Trail Co. Answer only from the provided context. "
    "If the answer is not in the context, say you don't have that information. Be concise."
)
