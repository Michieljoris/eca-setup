#!/usr/bin/env python3
"""eca-changes-web: local browser UI for reviewing + copying jail overlay changes.

Usage:
    python3 server.py [port]        # default port 8642, binds 127.0.0.1 only

The server shells out to `eca-changes` (or ~/.local/bin/eca-changes):
    GET  /            -> index.html
    GET  /api/list    -> {changes_dir, rows:[{status,size,changed,path}]}
    GET  /api/diff?path=REL   -> {diff: "..."}  unified diff, real vs staged
    POST /api/jail-to-host -> {paths:[REL,...], force_delete:bool}
                             copy the staged files into $HOME; .wh.* whiteouts
                             delete the real file instead (force_delete limits
                             the run to whiteout apply)
    POST /api/host-to-jail -> {paths:[REL,...]}
                             copy the real $HOME files over the staged copies,
                             dropping the .wh.* marker so the entry is no
                             longer a deletion

Run this OUTSIDE the jai jail (on the host), as the normal user.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HOST = "127.0.0.1"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8642

HOME = Path.home()
HERE = Path(__file__).resolve().parent
ECA = shutil.which("eca-changes") or str(HOME / ".local" / "bin" / "eca-changes")
CHANGES_DIR = None  # detected from eca-changes output

# /api/list cache: {no_prune: (mono_start, wall_start, body)}. The pruning
# walk and the full (-P) walk produce different bodies, so each variant
# gets its own entry.
#
# Refresh is stale-while-revalidate and single-flight: a stale request is
# answered instantly from the cache while one background thread re-walks;
# concurrent polls see _walking and never stack duplicate eca-changes.
# LIST_TTL is a floor, not a ceiling: the changes dir mtime bumps whenever
# entries are added or removed at the top level, forcing an early refresh.
# Deep-only changes (a file edited inside an existing subtree) do not bump
# it, so the TTL bounds their latency. POST handlers invalidate explicitly
# after jail<->host copies.
_list_cache = {}
_list_lock = threading.Lock()
_walking = {}  # {no_prune: True} while a background walk runs
LIST_TTL = 10.0

STATUSES = {"DEL", "ADD", "MOD", "OPAQUE", "META", "NOOP"}


def run_eca(args, timeout=60):
    return subprocess.run([ECA, *args], capture_output=True, text=True,
                          timeout=timeout, errors="replace")


def detect_changes_dir():
    """Run eca-changes with a bogus flag? No: run normally and read first line."""
    global CHANGES_DIR
    if CHANGES_DIR:
        return CHANGES_DIR
    proc = run_eca(["-a", "-m"])  # exit 0/1 is fine, 2 = error
    if proc.returncode == 2:
        raise RuntimeError(proc.stderr.strip() or "eca-changes failed")
    first = proc.stdout.splitlines()[0].strip() if proc.stdout else ""
    if first and Path(first).is_dir():
        CHANGES_DIR = Path(first)
    else:
        raise RuntimeError("could not detect changes directory from eca-changes output")
    return CHANGES_DIR


def safe_rel(rel):
    """Validate a relative path; reject absolute paths and traversal."""
    rel = (rel or "").strip().lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    return rel


def staged_path(rel):
    p = CHANGES_DIR / rel
    try:
        rp = p.resolve()
    except OSError:
        return None
    if rp == CHANGES_DIR.resolve() or not str(rp).startswith(str(CHANGES_DIR.resolve()) + os.sep):
        return None
    return p


def parse_list(stdout):
    """Parse the fixed-width table eca-changes prints.

    printf '%-8s %-22s %-16s %s' -> status at 0:8, size at 9:31,
    changed at 32:48, path at 49:.
    """
    rows = []
    for line in stdout.splitlines():
        if len(line) < 49:
            continue
        status = line[:8].strip()
        if status not in STATUSES:
            continue
        size = line[9:31].strip()
        changed = line[32:48].strip()
        path = line[49:].strip()
        rows.append({"status": status, "size": size, "changed": changed, "path": path})
    rows.sort(key=lambda r: (r["status"] != "DEL", r["status"] != "MOD",
                             r["status"] != "ADD", r["path"].lower()))
    return rows


def parse_summary(stdout):
    """Pull eca-changes' tally lines into a dict:

    relevant: N  (deleted d, added a, modified m, opaque o)
    hidden:   N ignored, M pruned subtrees, X metadata-only, Y no-op whiteouts

    The "pruned subtrees" field only exists in the pruning version of
    eca-changes, so its presence doubles as a version marker for the UI.
    Older output simply leaves the field out.
    """
    summary = {}
    for line in stdout.splitlines():
        m = re.match(r"^relevant:\s+(\d+)", line)
        if m:
            summary["relevant"] = int(m.group(1))
        m = re.match(
            r"^hidden:\s+(\d+) ignored,\s+(\d+) pruned subtrees,"
            r"\s+(\d+) metadata-only,\s+(\d+) no-op whiteouts", line)
        if m:
            summary["ignored"] = int(m.group(1))
            summary["pruned"] = int(m.group(2))
            summary["meta"] = int(m.group(3))
            summary["noop"] = int(m.group(4))
    return summary


def read_noise_defaults():
    """Read jai's masked-path defaults (~/.jai/.defaults) for the UI's
    noise filter. Accepts a JSON array of globs or one pattern per line
    (# comments allowed). Unreadable/missing -> empty list; the UI has
    its own builtin fallback list."""
    f = HOME / ".jai" / ".defaults"
    pats = []
    try:
        if f.is_file():
            text = f.read_text()
            try:
                data = json.loads(text)
                if isinstance(data, list):
                    pats = [str(x) for x in data]
            except (json.JSONDecodeError, ValueError):
                for line in text.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        if line.startswith("./"):
                            line = line[2:]
                        pats.append(line)
    except OSError:
        pass
    return pats


def _do_walk(no_prune):
    """Run one eca-changes listing and build the response body.

    Returns (body, wall_start); wall_start is captured before the walk so
    the mtime trigger can detect entries added while it ran.
    """
    changes = detect_changes_dir()
    args = ["-a", "-m"] + (["-P"] if no_prune else [])
    wall_start = time.time()
    proc = run_eca(args)
    rows = parse_list(proc.stdout)
    body = {"changes_dir": str(changes), "rows": rows,
            "noise": read_noise_defaults(),
            "summary": parse_summary(proc.stdout),
            "no_prune": bool(no_prune),
            "stale": False,
            "exit_code": proc.returncode}
    return body, wall_start


def _needs_refresh(mono_start, wall_start, now):
    # Early trigger: overlay entry additions bump the changes dir mtime,
    # so top-level activity forces a refresh before the TTL expires.
    # Strict > is safe against mtime truncation (it rounds down, so a
    # write just before the walk start cannot falsely trigger).
    try:
        if Path(CHANGES_DIR).stat().st_mtime > wall_start:
            return True
    except OSError:
        pass
    return now - mono_start >= LIST_TTL


def _start_walk(no_prune):
    """Kick off one background walk unless one is already running."""
    with _list_lock:
        if _walking.get(no_prune):
            return
        _walking[no_prune] = True

    def worker():
        try:
            body, wall_start = _do_walk(no_prune)
            with _list_lock:
                _list_cache[no_prune] = (time.monotonic(), wall_start, body)
        except Exception as e:  # noqa: BLE001
            # keep serving the old cached body; the next poll retries
            sys.stderr.write("[eca-changes-web] walk failed (no_prune=%s): %s\n"
                             % (no_prune, e))
        finally:
            with _list_lock:
                _walking.pop(no_prune, None)

    threading.Thread(target=worker, daemon=True).start()


def handle_list(no_prune=False):
    # Stale-while-revalidate, single-flight per variant. Warm requests are
    # answered instantly from the cache; a stale one starts one background
    # walk and marks the body stale. Cold requests (first load, or after
    # POST invalidation) walk synchronously so the UI waits for real data.
    no_prune = bool(no_prune)
    now = time.monotonic()
    with _list_lock:
        hit = _list_cache.get(no_prune)
    if hit is not None:
        mono_start, wall_start, body = hit
        if not _needs_refresh(mono_start, wall_start, now):
            return 200, body
        _start_walk(no_prune)
        stale_body = dict(body)
        stale_body["stale"] = True
        return 200, stale_body
    body, wall_start = _do_walk(no_prune)
    with _list_lock:
        _list_cache[no_prune] = (time.monotonic(), wall_start, body)
    return 200, body


def handle_diff(query):
    rel = safe_rel(query.get("path", [""])[0])
    if not rel:
        return 400, {"error": "bad path"}
    if staged_path(rel) is None:
        return 400, {"error": "path not in changes dir"}
    proc = run_eca(["--diff", rel])
    if proc.returncode == 2:
        return 404, {"error": proc.stderr.strip() or "diff failed"}
    # rc 0 = identical, 1 = differs, both are fine.
    # +A/-D counts ride along so the UI can show them on click; the walk
    # itself no longer pays three forks per row for diffstat.
    diff_text = proc.stdout or proc.stderr
    added = sum(1 for ln in diff_text.splitlines()
                if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_text.splitlines()
                  if ln.startswith("-") and not ln.startswith("---"))
    return 200, {"diff": diff_text, "added": added, "removed": removed,
                 "exit_code": proc.returncode}


def whiteout_path_for(rel):
    """Map a displayed target path (e.g. 'sub/file') to its staged whiteout
    ('sub/.wh.file'), which is how eca-changes stores deletions."""
    parent, _, base = rel.rpartition("/")
    prefix = f"{parent}/" if parent else ""
    return staged_path(f"{prefix}.wh.{base}")


def apply_whiteout(staged, results, label):
    """staged is a .wh.* entry; delete the matching real path under HOME."""
    parent = str(staged.parent.relative_to(CHANGES_DIR))
    parent = "" if parent == "." else parent
    target_rel = f"{parent}/{staged.name[4:]}" if parent else staged.name[4:]
    target = HOME / target_rel
    try:
        rp = target.resolve()
        if not str(rp).startswith(str(HOME.resolve()) + os.sep):
            raise RuntimeError("target escapes HOME")
        if target.exists() or target.is_symlink():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
                results.append({"path": label, "ok": True,
                                "msg": f"deleted dir ~/{target_rel}"})
            else:
                target.unlink()
                results.append({"path": label, "ok": True,
                                "msg": f"deleted ~/{target_rel}"})
        else:
            results.append({"path": label, "ok": True,
                            "msg": f"already absent: ~/{target_rel}"})
    except Exception as e:  # noqa: BLE001
        results.append({"path": label, "ok": False, "msg": str(e)})


def rsync_or_copy(src, dst, delete=False):
    """Copy src (a file, or a directory's contents) over dst.

    Dir targets merge, never nest. delete=True mirrors src over dst (removing
    dst entries absent from src) but protects .wh.* markers from deletion.
    """
    if shutil.which("rsync"):
        # trailing slash on dir sources = copy contents (merge, not nest)
        s = str(src) + "/" if src.is_dir() else str(src)
        # -c: the jail copy and the real file often share size and mtime (both
        # came from the same rsync -a), and the size+mtime quick check would
        # call them identical and skip the transfer.
        cmd = ["rsync", "-a", "-c", "--exclude=.wh.*"]
        if delete:
            cmd.append("--delete")
        cmd += [s, str(dst)]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    else:
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".wh.*"))
        else:
            shutil.copy2(src, dst)


def drop_whiteout(rel):
    """Remove the staged .wh.<name> marker for rel, if any. Used by copy-down:
    the file is back on the host side of the row, so the deletion is undone."""
    wo = whiteout_path_for(rel)
    if wo is not None and wo.is_file():
        wo.unlink()
        return wo
    return None


def handle_jail_to_host(payload):
    paths = payload.get("paths") or []
    results = []
    for rel in paths:
        rel = safe_rel(rel)
        if not rel:
            results.append({"path": rel, "ok": False, "msg": "invalid path"})
            continue
        staged = staged_path(rel)
        # whiteout selected directly, or a DEL row whose staged form is .wh.*
        if staged is not None and staged.name.startswith(".wh."):
            apply_whiteout(staged, results, rel)
            continue
        if staged is None or not staged.exists():
            wo = whiteout_path_for(rel)
            if wo is not None and wo.exists():
                apply_whiteout(wo, results, rel)
                continue
            results.append({"path": rel, "ok": False, "msg": "not in changes dir"})
            continue
        # normal copy via rsync (preserve attrs, like eca-changes recommends)
        if staged.is_dir():
            # apply whiteouts nested inside the selected dir first
            for wo in sorted(staged.rglob(".wh.*")):
                if wo.is_file():
                    apply_whiteout(wo, results, rel)
        target_parent = (HOME / rel).parent
        try:
            rp = (HOME / rel).resolve()
            if not str(rp).startswith(str(HOME.resolve()) + os.sep):
                raise RuntimeError("target escapes HOME")
            target_parent.mkdir(parents=True, exist_ok=True)
            rsync_or_copy(staged, HOME / rel)
            results.append({"path": rel, "ok": True, "msg": f"copied ~/{rel}"})
        except Exception as e:  # noqa: BLE001
            results.append({"path": rel, "ok": False, "msg": str(e)})
    ok = all(r["ok"] for r in results) and results
    _list_cache.clear()  # invalidate: overlay state just changed
    return (200 if ok else 500), {"results": results}


def handle_host_to_jail(payload):
    """host -> jail: write the real home files over the staged overlay copies.

    Discards jail-side edits to the selected paths; for DEL rows it also drops
    the .wh.* marker, restoring the file inside the jail.
    """
    paths = payload.get("paths") or []
    results = []
    home_res = HOME.resolve()
    changes_res = CHANGES_DIR.resolve()
    for rel in paths:
        rel = safe_rel(rel)
        if not rel:
            results.append({"path": rel, "ok": False, "msg": "invalid path"})
            continue
        source = HOME / rel
        try:
            rp = source.resolve()
            if not str(rp).startswith(str(home_res) + os.sep):
                raise RuntimeError("source escapes HOME")
        except OSError as e:
            results.append({"path": rel, "ok": False, "msg": str(e)})
            continue
        if not source.exists() and not source.is_symlink():
            results.append({"path": rel, "ok": False, "msg": "absent from home"})
            continue
        target = CHANGES_DIR / rel
        try:
            tp = target.resolve()
            if tp != changes_res and not str(tp).startswith(str(changes_res) + os.sep):
                raise RuntimeError("target escapes changes dir")
            target.parent.mkdir(parents=True, exist_ok=True)
            # dirs mirror the host (host is the source of truth); .wh.* markers
            # inside are excluded, so they survive and keep nested deletions
            rsync_or_copy(source, target, delete=source.is_dir())
            msg = f"copied ~/{rel} into the jail"
            wo = drop_whiteout(rel)
            if wo is not None:
                msg += f" (dropped whiteout {wo.name})"
            results.append({"path": rel, "ok": True, "msg": msg})
        except Exception as e:  # noqa: BLE001
            results.append({"path": rel, "ok": False, "msg": str(e)})
    ok = all(r["ok"] for r in results) and results
    _list_cache.clear()  # invalidate: overlay state just changed
    return (200 if ok else 500), {"results": results}


class Handler(BaseHTTPRequestHandler):
    server_version = "eca-changes-web/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[eca-changes-web] %s\n" % (fmt % args))

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        # The UI polls /api/list on a timer; a cached body would make every
        # tick show stale overlay state.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        try:
            if url.path == "/":
                html = (HERE / "index.html").read_bytes()
                self._send(200, html, "text/html")
            elif url.path == "/api/list":
                q = parse_qs(url.query)
                code, body = handle_list("1" in q.get("no_prune", []))
                self._send(code, body)
            elif url.path == "/api/diff":
                code, body = handle_diff(parse_qs(url.query))
                self._send(code, body)
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": str(e)})

    def do_POST(self):
        url = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            if url.path == "/api/jail-to-host":
                code, body = handle_jail_to_host(payload)
                self._send(code, body)
            elif url.path == "/api/host-to-jail":
                code, body = handle_host_to_jail(payload)
                self._send(code, body)
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": str(e)})


def main():
    if not Path(ECA).exists():
        print(f"eca-changes not found (looked in PATH and {HOME}/.local/bin)", file=sys.stderr)
        sys.exit(2)
    try:
        detect_changes_dir()
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"warning: {e}; will retry on first request", file=sys.stderr)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"eca-changes-web listening on http://{HOST}:{PORT}  (changes: {CHANGES_DIR})")
    print("Ctrl-C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()