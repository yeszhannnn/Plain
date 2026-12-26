"""Run the acceptance checks: whole programs with real browsers, databases and servers on this computer.

    python tests/acceptance.py                 every check whose tools are installed
    python tests/acceptance.py window oidc     only the checks with these words in their names
    python tests/acceptance.py --require-all   a missing tool is a failure (CI)

The unit tests (python -m unittest discover tests) need none of these tools.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import glob
import importlib.util
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]

# Each check: its arguments. {rust} is the compiler, {py:FILE} and {rs:FILE} an app built by the reference compiler and by
# it, {chromium}, {nvim}, … a tool that has to be there. NAME=VALUE before the arguments sets a variable for the
# check, and for building its apps too when it starts with "PLAIN_EXPERIMENTAL".
CHECKS = {
    "api_versions_native.py": "{rust}",
    "archive_std_native.py": "--rust {rust}",
    "channel_preview_native.py": "{rust}",
    "database_indexes_native.py": "--rust {rust}",
    "db_backup_native.py": "{rust}",
    "db_migration_cli.py": "PLAIN_MIGRATION_RUST={rust}",
    "db_page_cli.py": "PLAIN_PAGE_RUST={rust}",
    "db_relationships_cli.py": "{rust}",
    "db_rename_cli.py": "PLAIN_RENAME_RUST={rust}",
    "dependency_audit_cli.py": "{rust}",
    "dispatch_map_browser.py": "{playwright} {chromium} {py:examples/dispatch-map/route.eng} "
                               "{rs:examples/dispatch-map/route.eng}",
    "dispatch_optimistic_browser.py": "PLAIN_TEST_CHROMIUM={chromium} {playwright} --rust {rust}",
    "distributed_trace_native.py": "--rust {rust}",
    "durable_queue_native.py": "{rust}",
    "editor_neovim.py": "{nvim} {rust}",
    "editor_tree_sitter.py": "{tree-sitter} --plain {rust}",
    "field_quickfix_neovim.py": "{nvim} {rust} lsp",
    "http_preview_native.py": "{rust}",
    "keyed_picker_browser.py": "PLAIN_EXPERIMENTAL_KEYED_PICKER=1 PLAIN_TEST_CHROMIUM={chromium} {playwright} "
                               "{py:examples/web/keyed-couriers.eng} {rs:examples/web/keyed-couriers.eng}",
    "live_fragments_browser.py": "CHROMIUM={chromium} {playwright} {rs:examples/apps/live-fragments.eng}",
    "mfa_browser.py": "PLAIN_PRIVATE_MFA_REFRESH=1 PLAIN_TEST_CHROMIUM={chromium} {playwright} {mfa} {chromium} "
                      "{py:examples/web/account-mfa.eng} {rs:examples/web/account-mfa.eng}",
    "mixed_preview_cache_smoke.py": "{!clang-19} PLAIN_PREVIEW_RUST={rust}",
    "mixed_preview_cli_matrix.py": "{!clang-19} PLAIN_PREVIEW_RUST={rust}",
    "mixed_preview_startup_cleanup.py": "{!clang-19} PLAIN_PREVIEW_RUST={rust}",
    "nested_cancel_native.py": "{rust}",
    "offline_browser.py": "{playwright} {offline} --chromium {chromium} --native {rust}",
    "offline_worker_*.mjs": "{offline}/offline-assets.js",
    "oidc_loopback.py": "{authlib} PLAIN_EXPERIMENTAL_OIDC=1 {rs:examples/web/oidc-account.eng}",
    "parallel_debug_native.py": "{rust}",
    "postgresql_backup_native.py": "{postgres} --rust {rust}",
    "postgresql_multi_instance.py": "{postgres} --rust {rust}",
    "postgresql_native.py": "{postgres} --rust {rust}",
    "private-physical/deep-check.py": "{rust}",
    "private-physical/paired-cli.py": "{rust}",
    "rest_api_native.py": "{rust}",
    "s3_upload_native.py": "{rust} {garage}",
    "slow_query_native.py": "{postgres} --rust {rust}",
    "socket_loopback_native.py": "{rust}",
    "status_motion_browser.py": "{playwright} {chromium} {py:examples/status-motion/order.eng} "
                                "{rs:examples/status-motion/order.eng}",
    "task_deadline_native.py": "{rust}",
    "timer_native.py": "{rust}",
    "typed_request_native.py": "{rust}",
    "websocket_room_native.py": "{playwright} {rust}",
    "window_browser.py": "CHROMIUM={chromium} {playwright} {rs:examples/apps/window.eng}",
    "workspace_cache_native.py": "{py:examples/workspaces/dispatch.eng} {rs:examples/workspaces/dispatch.eng} "
                                 "{redis-server} {redis-cli}",
    "xlsx_roundtrip.py": "{openpyxl} {rust}",
}


class Missing(Exception):
    pass


def program(name):
    found = shutil.which(name)
    if not found and name.startswith("chrom"):
        found = next(iter(sorted(glob.glob("/opt/pw-browsers/chromium")) +
                          sorted(glob.glob(str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux*/chrome")))), None)
    if not found:
        raise Missing(name)
    return found


def fill(word, rust, folder, env):
    """The words an argument stands for."""
    if "{" not in word:
        return [word]
    before, _, rest = word.partition("{")
    what, _, after = rest.partition("}")
    if what[0] == "!":                      # it only has to be there
        program(what[1:])
        return []
    if what == "rust":
        return [before + str(rust)]
    if what in ("playwright", "authlib", "pyotp", "fido2", "openpyxl"):
        if importlib.util.find_spec(what) is None:
            raise Missing(f"the Python package {what}")
        return []
    if what == "mfa":
        for package in ("pyotp", "fido2"):
            fill("{%s}" % package, rust, folder, env)
        (folder / "state").mkdir(mode=0o700)
        done = subprocess.run([sys.executable, str(ROOT / "tools/install-account-provider.py"), str(folder / "state/provider")],
                              check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return [line for line in done.stdout.split() if line.startswith("PLAIN_MFA_")]
    if what == "offline":
        subprocess.run([sys.executable, str(ROOT / "tools/build_offline_playground.py"), str(folder / "offline")], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return [str(folder / "offline") + after]
    if what == "postgres":
        found = sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=lambda p: int(p.split("/")[4]))
        if not found:
            raise Missing("PostgreSQL")
        if os.geteuid() == 0:
            raise Missing("a user other than root, which PostgreSQL refuses")
        return ["--pg-bin", found[-1], "--pg-share", f"/usr/share/postgresql/{found[-1].split('/')[4]}"]
    if what[:3] in ("py:", "rs:"):
        source = ROOT / what[3:]
        app = folder / f"{source.stem}-{what[:2]}"
        compiler = [str(rust)] if what[:2] == "rs" else [sys.executable, str(ROOT / "engc.py")]
        subprocess.run([*compiler, "build", str(source), "-o", str(app)], check=True, cwd=folder, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return [str(app)]
    return [before + program(what)]


def check(name, rust, limit):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="plain-acceptance-") as folder:
        env = dict(os.environ, PLAIN_NO_UPDATE_CHECK="1")
        args = []
        try:
            for word in CHECKS[name].split():
                for part in fill(word, rust, Path(folder), env):
                    if re.match("[A-Z_]+=", part):
                        env.update([part.split("=", 1)])
                    else:
                        args.append(part)
            result, out = "passed", ""
            for script in sorted((ROOT / "tests").glob(name)):
                runner = program("node") if script.suffix == ".mjs" else sys.executable
                done = subprocess.run([runner, str(script), *args], cwd=ROOT, env=env, timeout=limit,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
                if done.returncode != 0:
                    result, out = "failed", out + f"{script.name}:\n{done.stdout}\n"
        except Missing as what:
            result, out = "skipped", f"needs {what}"
        except subprocess.CalledProcessError as err:
            result, out = "failed", err.stdout
        except subprocess.TimeoutExpired as err:
            out = err.stdout or b""
            result, out = "failed", (out if isinstance(out, str) else out.decode(errors="replace")) + f"\nstopped after {limit} s"
    return name, result, time.monotonic() - start, out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("words", nargs="*")
    parser.add_argument("--rust", type=lambda p: Path(p).resolve(), default=ROOT / "compiler-rs/target/release/plain")
    parser.add_argument("--require-all", action="store_true")
    parser.add_argument("--except", dest="without", action="append", default=[], help="a check whose tool may be missing")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--limit", type=int, default=300, help="seconds for one check")
    options = parser.parse_args()
    names = [n for n in CHECKS if not options.words or any(w in n for w in options.words)]
    bad = 0
    with ThreadPoolExecutor(options.jobs) as pool:
        for name, result, seconds, out in pool.map(lambda n: check(n, options.rust, options.limit), names):
            wrong = result == "failed" or (result == "skipped" and options.require_all and name not in options.without)
            bad += wrong
            print(f"{result:8}{seconds:6.0f} s  {name}" + (f"  ({out})" if result == "skipped" else ""), flush=True)
            if result == "failed":
                print("    " + "\n    ".join(out.strip().splitlines()[-25:]), flush=True)
    print(f"{len(names)} checks, {bad} not right")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
