$ErrorActionPreference = 'Stop'
function Wait-PlainUpdateParent([int]$ParentId) {
    $parent = [Diagnostics.Process]::GetProcessById($ParentId)
    try {
        $handle = $parent.Handle
        if ($handle -eq [IntPtr]::Zero -or $parent.HasExited) {
            throw 'The initiating Plain process is no longer available.'
        }
        [Console]::Out.WriteLine('PLAIN_UPDATE_READY')
        [Console]::Out.Flush()
        $go = [Console]::In.ReadLineAsync()
        if (-not $go.Wait(20000) -or $go.Result -cne 'PLAIN_UPDATE_GO') {
            throw 'The initiating Plain process did not acknowledge readiness.'
        }
        if (-not $parent.WaitForExit(120000)) {
            throw 'Plain did not exit in time. The installation was left in place.'
        }
    } finally {
        $parent.Dispose()
    }
}
try {
    Wait-PlainUpdateParent ([int]$env:PLAIN_UPDATE_PARENT_ID)
    & $script:PlainUpdateInstaller -Update -ExpectedCurrentVersion $env:PLAIN_UPDATE_EXPECTED *>&1 |
        ForEach-Object { [Console]::Error.WriteLine($_.ToString()) }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
