# Starts QuickOPD: backend in Docker + your already signed-in Chrome (ChatGPT) via its remote-debugging session.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$portFile = Join-Path $env:LocalAppData 'Google\Chrome\User Data\DevToolsActivePort'
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LocalAppData\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not (Test-Path $portFile)) {
    Write-Host 'Chrome remote debugging is not enabled yet.'
    Write-Host 'In your signed-in Chrome open chrome://inspect/#remote-debugging and switch it ON.'
    if ($chrome) { Start-Process $chrome -ArgumentList 'chrome://inspect/#remote-debugging' }
    Read-Host 'Press Enter here once it is enabled'
}
if (-not (Test-Path $portFile)) { throw 'Still no Chrome debugging port found.' }

New-Item -ItemType Directory -Force data | Out-Null
Copy-Item $portFile (Join-Path $PSScriptRoot 'data\chrome_endpoint.txt') -Force   # only port + socket path

docker compose up -d --build
Write-Host "`nQuickOPD is running at http://127.0.0.1:8010  (ChatGPT opens in your own Chrome when you press Generate;"
Write-Host 'Chrome may ask you once to Allow the remote-debugging connection.)'
Start-Process 'http://127.0.0.1:8010'
