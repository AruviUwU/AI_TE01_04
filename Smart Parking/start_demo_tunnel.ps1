<#
.SYNOPSIS
  Menjalankan server FastAPI Cloud AI (port 8000) sekaligus membuka URL publik HTTPS
  gratis melalui Cloudflare Quick Tunnel (cloudflared).

.EXAMPLE
  .\start_demo_tunnel.ps1
  .\start_demo_tunnel.ps1 -Port 8000
#>
param(
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

# 1. Cari executable cloudflared
$cfExe = $null
$cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
if ($cmd) {
    $cfExe = $cmd.Source
} else {
    foreach ($candidate in @(
        "C:\Program Files (x86)\cloudflared\cloudflared.exe",
        "C:\Program Files\cloudflared\cloudflared.exe",
        "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe"
    )) {
        if (Test-Path $candidate) {
            $cfExe = $candidate
            break
        }
    }
}

if (-not $cfExe) {
    Write-Host "[ERROR] cloudflared belum terpasang." -ForegroundColor Red
    Write-Host "Pasang dulu dengan perintah ini di PowerShell normal:"
    Write-Host "  winget install --id Cloudflare.cloudflared -e" -ForegroundColor Yellow
    exit 1
}

$uvicorn = Join-Path $Root ".venv\Scripts\uvicorn.exe"
if (-not (Test-Path $uvicorn)) {
    Write-Host "[ERROR] Virtual environment belum ditemukan di $uvicorn" -ForegroundColor Red
    exit 1
}

# 2. Pastikan FastAPI berjalan (dengan endpoint /dashboard/state terbaru)
$startedServer = $false
$serverProc = $null
$needStart = $true

try {
    $dashCheck = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/dashboard/state" -TimeoutSec 2
    if ($dashCheck.camera_id) {
        Write-Host "[OK] FastAPI sudah berjalan di http://127.0.0.1:$Port (model: $($dashCheck.model))" -ForegroundColor Green
        $needStart = $false
    }
} catch {
    # Cek apakah ada server lama di port yang sama tanpa /dashboard/state
    try {
        $oldHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        if ($oldHealth.status -eq "ok") {
            Write-Host "[WARN] FastAPI versi lama masih berjalan di port $Port (belum ada route /dashboard)." -ForegroundColor Yellow
            Write-Host "       Tutup terminal uvicorn lama (Ctrl+C) lalu jalankan ulang skrip ini, atau gunakan -Port 8001."
            exit 1
        }
    } catch {
        $needStart = $true
    }
}

if ($needStart) {
    Write-Host "[1/2] Menyalakan FastAPI Smart Parking di http://0.0.0.0:$Port ..." -ForegroundColor Cyan
    $serverProc = Start-Process -FilePath $uvicorn `
        -ArgumentList "api_server:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "$Port" `
        -PassThru -NoNewWindow
    $startedServer = $true

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
            if ($h.status -eq "ok") { $ready = $true; break }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $ready) {
        Write-Host "[ERROR] Server FastAPI gagal menyala dalam 15 detik." -ForegroundColor Red
        if ($serverProc -and -not $serverProc.HasExited) { Stop-Process -Id $serverProc.Id -Force }
        exit 1
    }
    Write-Host "[OK] FastAPI siap! (Supabase configured: $($h.supabase_configured), ROI loaded: $($h.rois_loaded))" -ForegroundColor Green
}

Write-Host ""
Write-Host "[2/2] Membuka Cloudflare Quick Tunnel menuju http://127.0.0.1:$Port ..." -ForegroundColor Cyan
Write-Host "      Tunggu beberapa detik sampai muncul URL https://xxxxx.trycloudflare.com" -ForegroundColor Yellow
Write-Host "      Buka URL tersebut + /dashboard di HP/browser mana saja. Tekan Ctrl+C untuk berhenti." -ForegroundColor Yellow
Write-Host ""

try {
    & $cfExe tunnel --url "http://127.0.0.1:$Port"
} finally {
    if ($startedServer -and $serverProc -and -not $serverProc.HasExited) {
        Write-Host "`nMenghentikan FastAPI server..." -ForegroundColor Gray
        Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
    }
}
