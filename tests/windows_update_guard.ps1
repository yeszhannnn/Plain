# Test actual installer guard functions without invoking platform-specific installation.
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
foreach ($name in @('Assert-PlainUpdateRequest','Assert-PlainInstalledVersion')) {
    $function = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true))
    if ($function.Count -ne 1) { throw "Expected one guard function $name." }
    . ([scriptblock]::Create($function[0].Extent.Text))
}
$passed = 0
function Assert-Rejected([scriptblock]$Attempt, [string]$Message) {
    try {
        & $Attempt
    } catch {
        if ($_.Exception.Message -notlike "*$Message*") { throw }
        $script:passed++
        return
    }
    throw "Expected rejection: $Message"
}
$work = Join-Path ([IO.Path]::GetTempPath()) ('plain guard ' + [guid]::NewGuid().ToString('N'))
try {
    $bin = Join-Path $work bin
    New-Item -ItemType Directory -Path $bin | Out-Null
    $old = Join-Path $bin plain.exe
    Copy-Item -LiteralPath $Plain -Destination $old
    if ($env:OS -ne 'Windows_NT') {
        & chmod +x $old
        if ($LASTEXITCODE -ne 0) { throw 'Unable to prepare executable permission.' }
    }
    $out = & $old --version
    if ($LASTEXITCODE -ne 0 -or @($out).Count -ne 1 -or
        $out -cnotmatch '^plain ([0-9]+\.[0-9]+\.[0-9]+) ') {
        throw 'The supplied executable is not a Plain release compiler.'
    }
    $current = $Matches[1]
    $marker = Join-Path $work '.plain-install'
    $before = (Get-FileHash -LiteralPath $old -Algorithm SHA256).Hash
    Set-Content -LiteralPath $marker -Value "v$current" -Encoding Ascii
    Assert-PlainUpdateRequest $work 'v900.0.0' $current
    $passed++
    Assert-PlainInstalledVersion $work $current
    $passed++
    Assert-Rejected { Assert-PlainUpdateRequest '' 'v900.0.0' $current } 'installation directory'
    Assert-Rejected { Assert-PlainUpdateRequest $work 'v9.01.0' $current } 'installation directory'
    Assert-Rejected { Assert-PlainUpdateRequest $work 'v900.0.0' 'invalid' } 'installation directory'
    Assert-Rejected { Assert-PlainUpdateRequest $work "v$current" $current } 'target must be newer'
    Assert-Rejected { Assert-PlainUpdateRequest $work 'v0.0.0' $current } 'target must be newer'
    Assert-Rejected { Assert-PlainUpdateRequest $work 'v18446744073709551616.0.0' $current } 'valid release version'
    Set-Content -LiteralPath $marker -Value 'v900.0.0' -Encoding Ascii
    Assert-Rejected { Assert-PlainInstalledVersion $work $current } 'installation changed'
    Assert-Rejected { Assert-PlainInstalledVersion $work '900.0.0' } 'installation changed'
    Set-Content -LiteralPath $marker -Value '' -Encoding Ascii
    Assert-Rejected { Assert-PlainInstalledVersion $work $current } 'installation changed'
    Remove-Item -LiteralPath $marker -Force
    Assert-Rejected { Assert-PlainInstalledVersion $work $current } 'installation changed'
    if ((Get-FileHash -LiteralPath $old -Algorithm SHA256).Hash -ne $before) {
        throw 'Guard changed installed executable.'
    }
    $passed++
    Set-Content -LiteralPath $marker -Value "v$current" -Encoding Ascii
    Assert-PlainInstalledVersion $work $current
    $passed++
    Write-Output "Passed $passed installer guard checks (not an installation)."
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force
}
