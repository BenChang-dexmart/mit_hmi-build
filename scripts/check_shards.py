"""Whole-suite runner for scripts/check.sh: one pytest per idle core.

pytest-xdist is not in the venv and nothing may be installed, so the suite is split by hand.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTEST = [sys.executable, "-m", "pytest"]

SECONDS_PER_TEST_BY_FILE = {
    "tests/test_hmi.py": 1.6,
    "tests/test_hmi_cia402.py": 1.6,
    "tests/test_hmi_connection.py": 1.6,
    "tests/test_hmi_control.py": 1.6,
    "tests/test_hmi_copy.py": 1.6,
    "tests/test_hmi_monitor.py": 1.6,
    "tests/test_hmi_multidrive.py": 1.6,
    "tests/test_hmi_net_io.py": 1.6,
    "tests/test_hmi_parameters.py": 1.6,
    "tests/test_hmi_tools.py": 1.6,
    "tests/test_bench_scripts.py": 1.4,
    "tests/test_driverlist.py": 0.3,
    "tests/test_motor.py": 0.3,
    "tests/test_cia402.py": 0.25,
    "tests/test_pdo_motor.py": 0.25,
    "tests/test_monitor_features.py": 0.3,
    "tests/test_catalog.py": 0.3,
    "tests/test_check_reviewed.py": 0.2,
}
SECONDS_BY_SLOW_TEST = {
    "tests/test_driverlist.py::test_bundled_translations_sit_on_their_own_rows[EN]": 53,
    "tests/test_bench_scripts.py::test_torque_probe_tries_every_variant_restores_the_limits_and_stops_when_torque_appears": 23,
    "tests/test_bench_scripts.py::test_full_coverage_steps_rehearse[_cia402_mode-cia402-torque-probe]": 23,
    "tests/test_bench_scripts.py::test_torque_probe_skips_basic_joint_control_when_a_gain_is_set": 19,
    "tests/test_bench_scripts.py::test_operator_steps_rehearse_on_mock[mit-large]": 17,
    "tests/test_bench_scripts.py::test_bjc_damping_runs_every_gain_then_the_duty_limit_and_writes_the_parameters_back": 15,
    "tests/test_bench_scripts.py::test_full_coverage_steps_rehearse[_cia402_mode-cia402-bjc-damping]": 15,
    "tests/test_bench_scripts.py::test_operator_steps_rehearse_on_mock[mit-turn]": 14,
    "tests/test_bench_scripts.py::test_operator_steps_rehearse_on_mock[mit-range]": 13,
    "tests/test_hmi.py::test_offline_retry_does_a_real_read_not_the_cached_identity": 10,
    "tests/test_bench_scripts.py::test_full_coverage_steps_rehearse[_position_mode-md-position]": 10,
}
DEFAULT_SECONDS_PER_TEST = 0.1


def jobs():
    cores = os.cpu_count() or 2
    if os.environ.get("CHECK_JOBS"):
        n = int(os.environ["CHECK_JOBS"])
        if n < 1:
            raise SystemExit(f"check_shards: CHECK_JOBS must be at least 1: {n}")
        return n
    return max(2, min(cores, cores - round(os.getloadavg()[0])))


def collect():
    out = subprocess.run([*PYTEST, "--collect-only", "-q"], cwd=ROOT, capture_output=True, text=True)
    if out.returncode != 0:
        sys.stdout.write(out.stdout + out.stderr)
        raise SystemExit(f"check_shards: collection failed (pytest exit {out.returncode})")
    return [line for line in out.stdout.splitlines() if "::" in line]


def cost(test_id):
    if test_id in SECONDS_BY_SLOW_TEST:
        return SECONDS_BY_SLOW_TEST[test_id]
    return SECONDS_PER_TEST_BY_FILE.get(test_id.split("::", 1)[0], DEFAULT_SECONDS_PER_TEST)


def split(ids, n):
    loads = [0.0] * n
    shards = [[] for _ in range(n)]
    order = {test_id: i for i, test_id in enumerate(ids)}
    for test_id in sorted(ids, key=cost, reverse=True):
        k = loads.index(min(loads))
        loads[k] += cost(test_id)
        shards[k].append(test_id)
    return [sorted(s, key=order.__getitem__) for s in shards if s], loads


def start_display():
    """-displayfd lets the server pick a free display, so parallel runs never collide."""
    if shutil.which("Xvfb") is None:
        return None, None
    read, write = os.pipe()
    server = subprocess.Popen(
        ["Xvfb", "-displayfd", str(write), "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
        pass_fds=(write,),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.close(write)
    with os.fdopen(read) as pipe:
        number = pipe.readline().strip()
    if not number:
        server.kill()
        raise SystemExit("check_shards: Xvfb did not start")
    return server, f":{number}"


def last_line(text):
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "(no output)"


def main():
    ids = collect()
    if not ids:
        raise SystemExit("check_shards: pytest collected no tests")
    shards, loads = split(ids, jobs())
    print(
        f"check_shards: {len(ids)} tests in {len(shards)} shards (expected {max(loads):.0f} s each at most)"
    )
    work = Path(tempfile.mkdtemp(prefix="mit_hmi-shards-"))
    running = []
    servers = []
    started = time.monotonic()
    try:
        for i, shard in enumerate(shards):
            (work / f"{i}.ids").write_text("\n".join(shard) + "\n", encoding="utf-8")
            server, display = start_display()
            if server is not None:
                servers.append(server)
            env = dict(os.environ, DISPLAY=display) if display else None
            with open(work / f"{i}.out", "w", encoding="utf-8") as log:
                running.append(
                    subprocess.Popen(
                        [*PYTEST, "-q", "-p", "no:cacheprovider", f"@{work / f'{i}.ids'}"],
                        cwd=ROOT,
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    )
                )
            if os.environ.get("CHECK_SERIAL") == "1":  # the 7 GB bench PC holds one pytest process at a time
                running[-1].wait()
        rc = 0
        ran = 0
        for i, proc in enumerate(running):
            code = proc.wait()
            text = (work / f"{i}.out").read_text(encoding="utf-8", errors="replace")
            counts = re.findall(
                r"(\d+) (passed|failed|skipped|xfailed|xpassed|error|errors)", last_line(text)
            )
            ran += sum(int(n) for n, _ in counts)
            line = f"shard {i + 1}/{len(shards)}: {len(shards[i])} ids, exit {code}, {last_line(text)}"
            if code != 0:
                rc = 1
                print(f"===== {line} =====\n{text}", flush=True)
            else:
                print(line, flush=True)
        if rc == 0 and ran != len(ids):
            print(f"check_shards: the shards ran {ran} tests, {len(ids)} were collected")
            rc = 1
        print(f"check_shards: exit {rc} after {time.monotonic() - started:.0f} s")
        return rc
    finally:
        for proc in running:
            if proc.poll() is None:
                proc.kill()
        for server in servers:
            server.kill()
            server.wait()
        shutil.rmtree(work, ignore_errors=True)


def _exit_on(signum, _frame):
    raise SystemExit(128 + signum)  # so main's finally stops the shards and their Xvfb


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _exit_on)
    sys.exit(main())
