# Verify the architecture selector from the installer without running an installation.
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$installer = Join-Path $PSScriptRoot '../install.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($installer, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$fn = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Get-PlainWindowsArchitecture'
}, $true)
if ($fn.Count -ne 1) { throw 'Expected exactly one architecture selector.' }
. ([scriptblock]::Create($fn[0].Extent.Text))
$cases = @(
    @('AMD64', '', 'x86_64'),
    @('ARM64', '', 'aarch64'),
    @('arm64', '', 'aarch64'),
    @('x86', 'AMD64', 'x86_64'),
    @('AMD64', 'ARM64', 'aarch64'),
    @('x86', 'ARM64', 'aarch64')
)
foreach ($case in $cases) {
    $actual = Get-PlainWindowsArchitecture $case[0] $case[1]
    if ($actual -cne $case[2]) { throw "Expected $($case[2]), got $actual" }
}
try {
    Get-PlainWindowsArchitecture 'x86' ''
    throw 'Unexpected architecture accepted.'
} catch {
    if ($_.Exception.Message -notlike 'Unsupported Windows architecture:*') { throw }
}
Write-Output '7 architecture cases passed'
