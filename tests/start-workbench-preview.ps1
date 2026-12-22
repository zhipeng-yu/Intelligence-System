param([switch]$OpenBrowser)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$origin = 'http://127.0.0.1:8792'
$env:LEDU_PREVIEW_PORT = '8792'
function Test-WorkbenchPreview {
    try {
        $status = Invoke-RestMethod -Uri "$origin/api/workbench/status" -TimeoutSec 2
        return ($status.demo -eq $true -and $status.online -eq $true)
    } catch { return $false }
}

if (-not (Test-WorkbenchPreview)) {
    $node = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
    $python = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ((-not $python -or $python.Source -like '*\WindowsApps\*') -and (Test-Path -LiteralPath 'D:\Program\anaconda3\python.exe')) {
        $env:Path = 'D:\Program\anaconda3;' + $env:Path
    }
    $preview = Start-Process -FilePath $node -WorkingDirectory $root -WindowStyle Hidden -PassThru -ArgumentList @(
        'tests/preview-server.mjs', '--workbench-demo'
    )
    for ($i = 0; $i -lt 40 -and -not $preview.HasExited; $i++) {
        Start-Sleep -Milliseconds 300
        if (Test-WorkbenchPreview) { break }
    }
    if (-not (Test-WorkbenchPreview)) {
        if (-not $preview.HasExited) { $preview.Kill() }
        throw 'Cannot start the local demo. Check port 8792, Node.js and Conda base with PyMuPDF, Pillow, defusedxml and pywin32.'
    }
}
$url = "$origin/?view=workbench"
Write-Output $url
if ($OpenBrowser) { Start-Process -FilePath $url }
