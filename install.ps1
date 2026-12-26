# Install the native Windows release. Uses the current user's PATH and needs no admin rights.
param(
    [switch]$Update,
    [string]$ExpectedCurrentVersion
)
$ErrorActionPreference = 'Stop'
$hasExpectedCurrentVersion = $PSBoundParameters.ContainsKey('ExpectedCurrentVersion')

function Assert-PlainUpdateRequest([string]$Install, [string]$TargetTag, [string]$ExpectedVersion) {
    $pattern = '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
    if (-not $Install -or $ExpectedVersion -cnotmatch $pattern -or
        $TargetTag -cnotmatch ('^v' + $pattern.Substring(1))) {
        throw 'Updating Plain needs its installation directory, target tag and current version.'
    }
    $previous = $ExpectedVersion.Split('.')
    $target = $TargetTag.Substring(1).Split('.')
    $comparison = 0
    for ($i = 0; $i -lt 3; $i++) {
        # The compiler accepts only canonical unsigned 64-bit version components.
        $oldPart = [uint64]0
        $newPart = [uint64]0
        if (-not [uint64]::TryParse($previous[$i], [ref]$oldPart) -or
            -not [uint64]::TryParse($target[$i], [ref]$newPart)) {
            throw 'Plain update needs valid release version components.'
        }
        if ($comparison -eq 0) {
            $comparison = $newPart.CompareTo($oldPart)
        }
    }
    if ($comparison -le 0) {
        throw 'The update target must be newer than the current Plain version.'
    }
}

function Assert-PlainInstalledVersion([string]$Install, [string]$ExpectedVersion) {
    $installedPlain = Join-Path $Install 'bin/plain.exe'
    $marker = Join-Path $Install '.plain-install'
    if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -or
        -not (Test-Path -LiteralPath $installedPlain -PathType Leaf) -or
        ([string](Get-Content -LiteralPath $marker -Raw)).Trim() -cne "v$ExpectedVersion") {
        throw 'This Plain installation changed. Run plain update again.'
    }
    $installedVersion = & $installedPlain --version
    if ($LASTEXITCODE -ne 0 -or @($installedVersion).Count -ne 1 -or
        $installedVersion -cnotlike "plain $ExpectedVersion *") {
        throw 'This Plain installation changed. Run plain update again.'
    }
}

function Get-PlainWindowsArchitecture([string]$ProcessArchitecture, [string]$NativeArchitecture) {
    $machine = if ($NativeArchitecture) { $NativeArchitecture } else { $ProcessArchitecture }
    switch ($machine) {
        'AMD64' { 'x86_64' }
        'ARM64' { 'aarch64' }
        default { throw "Unsupported Windows architecture: $machine" }
    }
}

& {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
        throw 'This installer needs 64-bit Windows.'
    }
    if ($Update) {
        Assert-PlainUpdateRequest $env:PLAIN_HOME $env:PLAIN_VERSION $ExpectedCurrentVersion
    } elseif ($hasExpectedCurrentVersion) {
        throw 'ExpectedCurrentVersion is only valid with Update.'
    }
    $repo = if ($env:PLAIN_REPO) { $env:PLAIN_REPO } else { 'unindexed0/Plain' }
    $version = $env:PLAIN_VERSION
    if (-not $repo -and (-not $version -or -not $env:PLAIN_DOWNLOAD)) {
        throw 'Use the installer from a Plain release or set PLAIN_REPO to its GitHub repository.'
    }
    if (-not $version) {
        $version = (Invoke-RestMethod -TimeoutSec 15 -Uri "https://api.github.com/repos/$repo/releases/latest").tag_name
    }
    if ($version -cnotmatch '^(v[0-9]+\.[0-9]+\.[0-9]+|dev)$') {
        throw 'I could not find a valid Plain release tag.'
    }

    $install = $env:PLAIN_HOME
    if (-not $install) { $install = Join-Path $env:LOCALAPPDATA 'Plain' }
    $install = [IO.Path]::GetFullPath($install).TrimEnd('\', '/')
    $parent = Split-Path -Parent $install
    if (-not $parent) { throw 'PLAIN_HOME needs to name an installation directory.' }
    $arch = Get-PlainWindowsArchitecture $env:PROCESSOR_ARCHITECTURE $env:PROCESSOR_ARCHITEW6432
    $name = "plain-$version-$arch-windows"
    $base = if ($env:PLAIN_DOWNLOAD) { $env:PLAIN_DOWNLOAD.TrimEnd('/') } else { "https://github.com/$repo/releases/download" }
    $url = "$base/$version/$name.tar.gz"

    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    $lock = "$install.update-lock"
    New-Item -ItemType Directory -Path $lock | Out-Null
    $work = Join-Path $parent ('.plain-stage-' + [Guid]::NewGuid().ToString('N'))
    $backup = Join-Path $work 'previous'
    $published = $false
    try {
        if ($Update) {
            Assert-PlainInstalledVersion $install $ExpectedCurrentVersion
        }
        New-Item -ItemType Directory -Path $work | Out-Null
        $archive = Join-Path $work "$name.tar.gz"
        $checksum = "$archive.sha256"
        Write-Host "Downloading Plain $version for Windows $arch"
        & curl.exe -fsSL --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 180 $url -o $archive
        if ($LASTEXITCODE -ne 0) { throw "Release $version has no Windows $arch archive available." }
        & curl.exe -fsSL --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 30 --max-filesize 4096 "$url.sha256" -o $checksum
        if ($LASTEXITCODE -ne 0) { throw 'I could not download the Plain release checksum.' }
        $digest = ((Get-Content -LiteralPath $checksum -TotalCount 1) -split '\s+')[0]
        if ($digest -notmatch '^[0-9a-f]{64}$' -or (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne $digest) {
            throw 'The download does not match its SHA-256. The installation was left in place.'
        }

        $unpack = Join-Path $work 'payload'
        New-Item -ItemType Directory -Path $unpack | Out-Null
        & tar.exe -xzf $archive -C $unpack
        if ($LASTEXITCODE -ne 0) { throw 'I could not unpack the Plain release.' }
        $roots = @(Get-ChildItem -LiteralPath $unpack -Force)
        if ($roots.Count -ne 1 -or $roots[0].Name -cne $name) { throw 'Unexpected archive root.' }
        $bundle = Join-Path $unpack $name
        # The release may not supply installer-owned state or links.
        $pending = [Collections.Generic.Stack[string]]::new()
        $pending.Push($bundle)
        while ($pending.Count) {
            $item = Get-Item -LiteralPath ($pending.Pop()) -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
                $item.Name -ieq '.plain-install') {
                throw 'The archive contains a link or installer-owned state.'
            }
            if ($item.PSIsContainer) {
                Get-ChildItem -LiteralPath $item.FullName -Force | ForEach-Object { $pending.Push($_.FullName) }
            }
        }
        $plain = Join-Path $bundle 'bin/plain.exe'
        if (-not (Test-Path -LiteralPath $plain -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $bundle 'lib/plain/zig/zig.exe') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $bundle 'lib/plain/gc/lib/libgc.a') -PathType Leaf)) {
            throw 'The archive is missing Plain or its bundled C toolchain.'
        }
        $reported = & $plain --version
        if ($LASTEXITCODE -ne 0 -or ($version -ne 'dev' -and $reported -notlike "plain $($version.Substring(1)) *")) {
            throw "The downloaded Plain does not report version $version."
        }
        $source = Join-Path $work 'ready.eng'
        Set-Content -LiteralPath $source -Encoding Ascii -Value 'say "Plain is ready.".'
        # Use the staged toolchain even when PLAIN_HOME points at an existing installation.
        $savedHome = $env:PLAIN_HOME
        try {
            $env:PLAIN_HOME = $bundle
            $ready = & $plain run $source
            if ($LASTEXITCODE -ne 0 -or $ready -ne 'Plain is ready.') {
                throw 'The downloaded release could not build and run its first program.'
            }
        } finally {
            $env:PLAIN_HOME = $savedHome
        }

        if (Test-Path -LiteralPath $install) {
            if (-not (Test-Path -LiteralPath (Join-Path $install '.plain-install') -PathType Leaf)) {
                throw "The directory $install does not contain a Plain installation."
            }
            [IO.Directory]::Move($install, $backup)
        }
        try {
            Set-Content -LiteralPath (Join-Path $bundle '.plain-install') -Encoding Ascii -Value $version
            [IO.Directory]::Move($bundle, $install)
            $published = $true
        } catch {
            if (Test-Path -LiteralPath $backup) { [IO.Directory]::Move($backup, $install) }
            throw
        }

        $bin = Join-Path $install 'bin'
        if (-not $env:PLAIN_NO_MODIFY_PATH) {
            $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
            if ($bin -notin ($userPath -split ';')) {
                $newPath = if ($userPath) { "$($userPath.TrimEnd(';'));$bin" } else { $bin }
                [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
            }
            if ($bin -notin ($env:Path -split ';')) { $env:Path = "$bin;${env:Path}" }
        }
        Write-Host "Installed $reported in $bin"
        Write-Host 'In another terminal, open a new session to use plain.'
    } finally {
        # An unrelated destination may appear while rollback is failing. Its
        # existence does not prove that the staged installation was published.
        if (-not (Test-Path -LiteralPath $backup) -or $published) {
            if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
        } else {
            Write-Warning "Previous installation kept at $backup"
        }
        Remove-Item -LiteralPath $lock -Force
    }
}
