# Exercise the actual local swap and cleanup in the installer; no download,
# platform guard or Windows installation is performed.
param(
    [Parameter(Mandatory = $true)][string]$Plain,
    [string]$Installer = (Join-Path $PSScriptRoot '../install.ps1')
)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path -LiteralPath $Installer).Path, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$outer = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.TryStatementAst] -and
        $node.Finally -and $node.Finally.Extent.Text.Contains('Previous installation kept at')
}, $true))
$swap = @($ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.TryStatementAst] -and
        (-not $node.Finally) -and $node.Body.Extent.Text.Contains('[IO.Directory]::Move($bundle, $install)')
}, $true))
if ($outer.Count -ne 1 -or $swap.Count -ne 1) { throw 'Expected one publication and cleanup block.' }
$publishBlock = [scriptblock]::Create($swap[0].Extent.Text)
$cleanupText = $outer[0].Finally.Extent.Text
$cleanupBlock = [scriptblock]::Create($cleanupText.Substring(1, $cleanupText.Length - 2))

function Assert-Condition([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

$root = Join-Path ([IO.Path]::GetTempPath()) ('plain swap ' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
try {
    foreach ($case in @('publish', 'rollback', 'colliding-destination')) {
        $fixture = Join-Path $root $case
        $work = Join-Path $fixture 'stage folder'
        $backup = Join-Path $work previous
        $bundle = Join-Path $work bundle
        $install = Join-Path $fixture 'install folder'
        $lock = "$install.update-lock"
        $version = 'v900.0.0'
        $published = $false
        $oldBin = Join-Path $backup bin
        New-Item -ItemType Directory -Path $oldBin,$lock | Out-Null
        $old = Join-Path $oldBin 'plain.exe'
        Copy-Item -LiteralPath $Plain -Destination $old
        if ($env:OS -ne 'Windows_NT') {
            & chmod +x $old
            if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare executable permission.' }
        }
        $oldVersion = & $old --version
        Assert-Condition ($LASTEXITCODE -eq 0 -and @($oldVersion).Count -eq 1) 'Old executable must run.'
        $oldDigest = (Get-FileHash -LiteralPath $old -Algorithm SHA256).Hash
        $project = Join-Path $fixture 'user project.eng'
        Set-Content -LiteralPath $project -Value 'say "Keep this project".' -Encoding Ascii
        $projectDigest = (Get-FileHash -LiteralPath $project -Algorithm SHA256).Hash
        Set-Content -LiteralPath (Join-Path $backup '.plain-install') -Value 'previous' -Encoding Ascii
        if ($case -ne 'rollback') {
            New-Item -ItemType Directory -Path $bundle | Out-Null
            Set-Content -LiteralPath (Join-Path $bundle 'candidate.txt') -Value 'new release'
        }
        if ($case -eq 'colliding-destination') {
            # State immediately after the old installation moved aside:
            # an external process created a directory at the original path.
            New-Item -ItemType Directory -Path $install | Out-Null
            Set-Content -LiteralPath (Join-Path $install 'unrelated.txt') -Value 'preserve me'
        }
        $failed = $false
        try {
            . $publishBlock
        } catch {
            $failed = $true
        } finally {
            . $cleanupBlock
        }
        Assert-Condition (-not (Test-Path -LiteralPath $lock)) 'Update lock not released.'
        Assert-Condition ((Get-FileHash -LiteralPath $project -Algorithm SHA256).Hash -eq $projectDigest) 'Project changed.'
        if ($case -eq 'publish') {
            Assert-Condition (-not $failed -and $published) 'Publication failed.'
            Assert-Condition ((Test-Path -LiteralPath (Join-Path $install 'candidate.txt')) -and
                ((Get-Content -LiteralPath (Join-Path $install '.plain-install') -Raw).Trim() -ceq $version)) 'New installation missing.'
            Assert-Condition (-not (Test-Path -LiteralPath $work)) 'Successful publication left old staging files.'
        } else {
            Assert-Condition ($failed -and (-not $published)) 'Expected publication failure.'
            $restored = if ($case -eq 'rollback') { $install } else { $backup }
            $restoredPlain = Join-Path $restored 'bin/plain.exe'
            Assert-Condition ((Test-Path -LiteralPath $restoredPlain -PathType Leaf) -and
                ((Get-FileHash -LiteralPath $restoredPlain -Algorithm SHA256).Hash -eq $oldDigest)) 'Previous executable lost or altered.'
            $restoredVersion = & $restoredPlain --version
            Assert-Condition ($LASTEXITCODE -eq 0 -and $restoredVersion -ceq $oldVersion) 'Previous executable no longer runs.'
            if ($case -eq 'rollback') {
                Assert-Condition (-not (Test-Path -LiteralPath $work)) 'Successful rollback left staging files.'
            } else {
                Assert-Condition ((Test-Path -LiteralPath $work) -and
                    ((Get-Content -LiteralPath (Join-Path $install 'unrelated.txt') -Raw).Trim() -ceq 'preserve me')) 'Colliding directory or recovery staging lost.'
            }
        }
        Write-Output "Passed $case with actual file moves and cleanup."
    }
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
}
