# MultiTool 3.0.0 kurucusu (Windows). Kayitlar, indirmeler ve modeller korunur.
# Vekil sunucu gerekiyorsa once:  $env:HTTPS_PROXY = 'http://adres:port'
# Not: Windows PowerShell 5.1 uyumu icin bu dosyada yalnizca ASCII karakter kullanilir.
param([switch]$Reinstall, [switch]$NoBrowser, [switch]$Offline)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$Version = '3.0.0'
$Imports = 'import fastapi, uvicorn, multipart, httpx, faster_whisper, yt_dlp'

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv eksik. https://docs.astral.sh/uv/getting-started/installation/ adresinden uv kurup tekrar deneyin.' }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { throw 'FFmpeg eksik. Windows icin FFmpeg kurup bin klasorunu PATH listesine ekleyin ve yeniden deneyin.' }

$Python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$Backup = $null

function Test-Runtime {
    $ErrorActionPreference = 'Continue'  # PS 5.1: yonlendirilen stderr hata sayilmasin
    if (-not (Test-Path $Python)) { return $false }
    & $Python -c $Imports 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

try {
    if (Test-Path $Python) { & $Python launch.py --stop; if ($LASTEXITCODE -ne 0) { throw 'Eski uygulama durdurulamadi.' } }
    if ($Reinstall -and (Test-Path '.venv')) { $Backup = '.venv.rollback.' + [guid]::NewGuid().ToString('N'); Move-Item '.venv' $Backup }

    Write-Host "MultiTool $Version kuruluyor. Ders gecmisi, indirmeler ve modeller korunur."
    $Extra = @()
    if ($Offline) { $Extra += '--offline' }
    & uv sync --locked @Extra
    if ($LASTEXITCODE -ne 0) {
        # Kilit dosyasi yalnizca surum numarasi yuzunden eskimis olabilir ya da ag yoktur.
        Write-Warning 'uv.lock dogrulanamadi; kilitli surumlerle (--frozen) yeniden deneniyor.'
        & uv sync --frozen @Extra
    }
    if ($LASTEXITCODE -ne 0) {
        if (Test-Runtime) { Write-Warning 'Paketler guncellenemedi (internet/vekil?). Mevcut ortam yeterli; devam ediliyor.' }
        else { throw 'Python paketleri kurulamadi. Internet baglantisini (gerekirse HTTPS_PROXY) kontrol edin.' }
    }

    & $Python -c $Imports
    if ($LASTEXITCODE -ne 0) { throw 'Gerekli Python paketleri eksik.' }
    & $Python -m unittest discover -s tests
    if ($LASTEXITCODE -ne 0) { throw 'Testler basarisiz; kurulum durduruldu.' }
    if ((Get-Command node -ErrorAction SilentlyContinue) -and (Test-Path 'browser-extension\tests')) {
        $Tests = @(Get-ChildItem 'browser-extension\tests\*.test.js' | ForEach-Object { $_.FullName })
        if ($Tests.Count -gt 0) {
            $Log = Join-Path $PSScriptRoot '.install\extension-tests.log'
            New-Item -ItemType Directory -Force (Split-Path $Log) | Out-Null
            & { $ErrorActionPreference = 'Continue'; & node --test @Tests *> $Log }
            if ($LASTEXITCODE -ne 0) { Write-Warning "Uzanti testleri basarisiz (istege bagli); ayrinti: $Log" }
        }
    }
    & $Python tools/install_native_host.py
    if ($LASTEXITCODE -ne 0) { throw 'Tarayici koprusu kurulamadi.' }

    $Wsh = New-Object -ComObject WScript.Shell
    $Shortcut = $Wsh.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'MultiTool.lnk'))
    $Shortcut.TargetPath = $Python
    $Shortcut.Arguments = '"' + (Join-Path $PSScriptRoot 'launch.py') + '"'
    $Shortcut.WorkingDirectory = $PSScriptRoot
    $Shortcut.IconLocation = Join-Path $PSScriptRoot 'assets\multitool.ico'
    $Shortcut.Description = 'MultiTool - indirme yoneticisi ve transkripsiyon'
    $Shortcut.Save()

    if ($NoBrowser) { & $Python launch.py --no-browser } else { & $Python launch.py }
    if ($LASTEXITCODE -ne 0) { throw 'MultiTool baslatilamadi.' }
    & $Python tools/cleanup_legacy.py --after-restart
    $Obsolete = $Backup; $Backup = $null
    if ($Obsolete) { Remove-Item $Obsolete -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host "MultiTool $Version kuruldu. Kayitlar, indirmeler ve modeller korundu."
} catch {
    if ($Backup) { if (Test-Path '.venv') { Remove-Item '.venv' -Recurse -Force }; Move-Item $Backup '.venv'; Write-Host 'Onceki Python ortami geri yuklendi.' }
    Write-Error $_
    exit 1
}
