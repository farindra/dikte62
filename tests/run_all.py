"""Jalankan test per modul dengan batas waktu — dipakai CI di semua OS.

Kenapa per modul: satu modul yang menggantung tidak boleh menahan seluruh job.
Skrip ini juga mengeluarkan anotasi GitHub (`::error::`) sehingga penyebabnya
terlihat tanpa perlu membuka log.
"""

import os
import signal
import subprocess
import sys
import time

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

MODULES = [
    "test_syntax",
    "test_platform",
    "test_validator",
    "test_glossary",
    "test_render",
    "test_server",
]
TIMEOUT = 120


def kill_tree(proc: subprocess.Popen) -> None:
    """Hentikan proses beserta anak-cucunya (server yang dijalankan test)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        proc.kill()


def run_module(mod: str) -> tuple[int, str, float]:
    started = time.time()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "unittest", "-v", mod],
            cwd="tests",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            start_new_session=(os.name != "nt"),
        )
    except Exception as e:  # noqa: BLE001
        return 1, f"!! gagal menjalankan: {e!r}", time.time() - started

    try:
        out, _ = proc.communicate(timeout=TIMEOUT)
        return proc.returncode or 0, out, time.time() - started
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            out = ""
        return 124, f"{out}\n!! melebihi {TIMEOUT}s (proses dihentikan)", time.time() - started


def main() -> int:
    failed = []
    for mod in MODULES:
        code, out, elapsed = run_module(mod)
        print(f"::group::{mod} · {elapsed:.1f}s · exit {code}", flush=True)
        print(out, flush=True)
        print("::endgroup::", flush=True)
        if code:
            failed.append(mod)
            tail = "%0A".join(out.strip().splitlines()[-18:])
            print(f"::error title={mod} exit {code} ({elapsed:.1f}s)::{tail}", flush=True)
        else:
            print(f"[ok] {mod} ({elapsed:.1f}s)", flush=True)

    if failed:
        print("::error::modul gagal: " + ", ".join(failed), flush=True)
        return 1
    print("semua modul lulus", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
