"""Test process rendezvous against genuine PowerShell, without installing Plain."""
import base64
import os
from pathlib import Path
import subprocess
import sys
import time
import tempfile

root = Path(__file__).resolve().parents[1]
helper = root / "compiler-rs/src/windows_update.ps1"
source = "$script:PlainUpdateInstaller = {\n" + (root / "install.ps1").read_text() + "\n}\n" + helper.read_text()


def encode(text):
    return base64.b64encode(text.encode("utf-16le")).decode("ascii")


# The helper function is tested from PowerShell's actual parsed source, not by
# emulating Windows platform checks or running the installer.
parse_and_rendezvous = r"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$combined = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($env:PLAIN_RENDEZVOUS_SOURCE))
$ast = [Management.Automation.Language.Parser]::ParseInput($combined, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$nodes = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Wait-PlainUpdateParent'
}, $true))
if ($nodes.Count -ne 1) { throw 'Expected exactly one rendezvous function.' }
. ([scriptblock]::Create($nodes[0].Extent.Text))
try {
    Wait-PlainUpdateParent ([int]$env:PLAIN_UPDATE_PARENT_ID)
    [Console]::Error.WriteLine('WAIT_COMPLETE')
} catch {
    [Console]::Error.WriteLine('WAIT_REFUSED')
    exit 1
}
"""


def parent(pwsh, mode):
    env = dict(os.environ, PLAIN_UPDATE_PARENT_ID=str(os.getpid()),
               PLAIN_RENDEZVOUS_SOURCE=encode(source))
    proc = subprocess.Popen([pwsh, "-NoProfile", "-NonInteractive", "-EncodedCommand",
                             encode(source if mode == "platform" else parse_and_rendezvous)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=None, env=env, text=True)
    assert proc.stdout.readline().strip() == "PLAIN_UPDATE_READY"
    if mode in ("yes", "platform"):
        proc.stdin.write("PLAIN_UPDATE_GO\n")
        proc.stdin.flush()
        proc.stdin.close()
        time.sleep(0.15)
        assert proc.poll() is None
        print("PARENT_EXIT", flush=True, file=sys.stderr)
    else:
        if mode == "wrong":
            proc.stdin.write("incorrect\n")
            proc.stdin.flush()
        proc.stdin.close()
        assert proc.wait(timeout=10) != 0
        print("PARENT_EXIT", flush=True, file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "parent":
        parent(sys.argv[2], sys.argv[3])
    else:
        assert len(sys.argv) == 2
        encoded_len = len(encode(source))
        assert encoded_len <= 30000, f"Windows update command length: {encoded_len}"
        # Only invoke the full helper on non-Windows: its real platform
        # guard must reject before any download or installation.
        modes = ["yes", "wrong", "eof"]
        if os.name != "nt" and os.environ.get("OS") != "Windows_NT":
            modes.append("platform")
        for mode in modes:
            with tempfile.TemporaryDirectory() as tmp:
                log = Path(tmp) / "stderr"
                with log.open("w") as sink:
                    completed = subprocess.Popen([sys.executable, __file__, "parent", sys.argv[1], mode],
                                                 stdout=subprocess.DEVNULL, stderr=sink)
                    assert completed.wait(timeout=10) == 0, log.read_text()
                # Reap the real parent before the PowerShell subprocess checks
                # for exit. Waiting on its inherited stderr pipe would leave
                # a zombie parent on Unix.
                deadline = time.monotonic() + 15
                expected_end = "This installer needs 64-bit Windows." if mode == "platform" else "WAIT_COMPLETE"
                while mode in ("yes", "platform") and expected_end not in log.read_text() and time.monotonic() < deadline:
                    time.sleep(0.02)
                err = log.read_text().splitlines()
            if mode == "yes":
                assert err == ["PARENT_EXIT", "WAIT_COMPLETE"], err
            elif mode == "platform":
                assert err == ["PARENT_EXIT", "This installer needs 64-bit Windows."], err
            else:
                assert err == ["WAIT_REFUSED", "PARENT_EXIT"], err
            print(f"PASS {mode}: " + ", ".join(err))
        print(f"All {len(modes)} actual process rendezvous cases passed.")
