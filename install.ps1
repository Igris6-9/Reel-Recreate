# Reel Recreate by IGR!S, for Windows. Installs everything it needs for this user only, then opens the app.
# In the downloaded folder run:  powershell -ExecutionPolicy Bypass -File install.ps1
& {
    $ErrorActionPreference = 'Stop'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $here = if ($PSCommandPath) { Split-Path -Parent $PSCommandPath }
    $source = if ($env:REEL_RECREATE_SOURCE) { $env:REEL_RECREATE_SOURCE } elseif ($here -and (Test-Path -LiteralPath (Join-Path $here 'pyproject.toml'))) { $here } else { 'https://github.com/Igris6-9/Reel-Recreate/archive/refs/heads/main.zip' }
    function Assert-Ok($what) { if ($LASTEXITCODE) { throw "$what did not finish. Check your internet and run the same command again." } }

    $env:Path = "$HOME\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host 'Getting the installer (uv)...'
        powershell -NoProfile -ExecutionPolicy Bypass -Command 'irm https://astral.sh/uv/install.ps1 | iex'
        Assert-Ok 'uv'
    }
    Write-Host 'Installing Reel Recreate...'
    uv tool install --force --upgrade --reinstall-package reel-recreate --refresh-package reel-recreate --python 3.13 $source
    Assert-Ok 'Reel Recreate'
    if (-not $env:UV_NO_MODIFY_PATH) { uv tool update-shell }
    $app = Join-Path (uv tool dir --bin) 'reel-recreate.exe'
    & $app setup
    Assert-Ok 'FFmpeg'
    Write-Host "`nInstalled. Next time, open a new terminal and type: reel-recreate`n" -ForegroundColor Green
    if (-not $env:REEL_RECREATE_NO_START) { & $app }
}
