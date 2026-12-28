#!/usr/bin/env python3
"""Helpers for running a CLI worker: schema check, failure classes, attempt folders. Used by agent_run.py."""
import json
import os
import re
import signal
import subprocess
from pathlib import Path

DEFAULT_SCHEMA = Path(__file__).resolve().parent.parent / "assets" / "result.schema.json"
PRINT_LIMIT = 4000
TYPES = {"string": str, "array": list, "object": dict, "boolean": bool,
         "integer": int, "number": (int, float)}


def validate(value, schema, path="$"):
    """Minimal JSON-schema check: type, enum, required, properties, additionalProperties, items."""
    errors = []
    t = schema.get("type")
    if t and (not isinstance(value, TYPES[t])
              or (t in ("integer", "number") and isinstance(value, bool))):
        return [f"{path}: expected {t}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing '{key}'")
        if schema.get("additionalProperties") is False:
            errors += [f"{path}: unexpected '{k}'" for k in value if k not in props]
        for k, sub in props.items():
            if k in value:
                errors += validate(value[k], sub, f"{path}.{k}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors += validate(item, schema["items"], f"{path}[{i}]")
    return errors


def kill_tree(proc):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def parse_log(text):
    tokens = sid = None
    m = re.search(r"tokens used\s*[\r\n]+\s*([\d,]+)", text)
    if m:
        tokens = int(m.group(1).replace(",", ""))
    m = re.search(r"session id:\s*([0-9a-fA-F-]{8,})", text)
    if m:
        sid = m.group(1)
    return tokens, sid


def classify(code, timed_out, result, errors, log):
    if timed_out:
        return "timeout"
    if code != 0:
        # classify only from error records, never from the model's own transcript text
        err = "\n".join(l for l in log.splitlines()
                        if re.match(r"\s*(error|fatal)\b", l, re.I)).lower()
        if re.search(r"\b(401|403|unauthorized|invalid api key|not logged in)\b", err):
            return "auth"
        if re.search(r"(permission denied|access is denied|operation not permitted)", err):
            return "permission"
        if re.search(r"(model[^\n]*(not found|not supported|unsupported|does not exist)"
                     r"|unknown model|invalid config|failed to (load|parse) config)", err):
            return "model_or_config"
        return "process_error"
    if not result:
        return "no_result"
    if errors:
        return "invalid_result"
    return None


def next_attempt_dir(out):
    out.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        d = out / f"attempt-{n}"
        try:
            d.mkdir()  # atomic: concurrent callers never share a directory
            return d
        except FileExistsError:
            n += 1
