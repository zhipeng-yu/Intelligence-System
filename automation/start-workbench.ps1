<#
.SYNOPSIS
Starts the production Ledu workbench supervisor for this Windows user.
.DESCRIPTION
Run .\automation\start-workbench.ps1 with no options to start now, or
with -Install to add a shortcut for future sign-ins. Use -NativeCurrentLogin
when starting or installing to run Codex locally as the signed-in Windows
user, with that user's applications, network and Codex tools.
An install changes future sign-ins only. -Status reports the installed mode
and supervisor presence. The website's heartbeat determines availability.
-Stop requests shutdown until the next start or sign-in. -Uninstall also
removes this checkout's shortcut. Neither action closes the Codex desktop app.
#>
[CmdletBinding(DefaultParameterSetName = 'Start')]
param(
    [Parameter(ParameterSetName = 'Install')][switch]$Install,
    [Parameter(ParameterSetName = 'Uninstall')][switch]$Uninstall,
    [Parameter(ParameterSetName = 'Status')][switch]$Status,
    [Parameter(ParameterSetName = 'Stop')][switch]$Stop,
    [Parameter(ParameterSetName = 'Run')][switch]$Run,
    [switch]$NativeCurrentLogin
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$shell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$desktopLaunch = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $PSCommandPath + '" -Run'
$nativeLaunch = $desktopLaunch + ' -NativeCurrentLogin'
$launch = if ($NativeCurrentLogin) { $nativeLaunch } else { $desktopLaunch }
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$hash = [Security.Cryptography.SHA256]::Create()
try {
    $bytes = $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant()))
    $signalName = "Local\LeduWorkbench-$sid-" + [BitConverter]::ToString($bytes)
} finally {
    $hash.Dispose()
}

function Get-WorkbenchPython {
    foreach ($candidate in @(
        'D:\Program\anaconda3\python.exe'
        (Join-Path $env:USERPROFILE 'anaconda3\python.exe')
        (Join-Path $env:ProgramData 'anaconda3\python.exe')
    )) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
    throw 'Conda base Python not found.'
}

function Test-WorkbenchSupervisor {
    param([switch]$RequestStop)
    $handle = $null
    if (-not [Threading.EventWaitHandle]::TryOpenExisting($signalName, [ref]$handle)) { return $false }
    try {
        if ($RequestStop) { [void]$handle.Set() }
        return $true
    } finally {
        $handle.Dispose()
    }
}

if ($Install -or $Uninstall -or $Status) {
    $startup = [Environment]::GetFolderPath('Startup')
    if (-not $startup) { throw 'Windows user Startup folder unavailable.' }
    $path = Join-Path $startup 'Ledu AI Workbench.lnk'
    $installed = Test-Path -LiteralPath $path
    if ($installed) {
        $item = Get-Item -LiteralPath $path -Force
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Unexpected item in the Startup folder. Left unchanged.'
        }
    }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    if ($installed -and ($shortcut.TargetPath -ne $shell -or
            $shortcut.Arguments -notin @($desktopLaunch, $nativeLaunch))) {
        throw 'Startup shortcut belongs to another installation. Left unchanged.'
    }
    if ($Status) {
        $mode = if (-not $installed) { 'None' } elseif ($shortcut.Arguments -eq $nativeLaunch) {
            'NativeCurrentLogin'
        } else { 'Desktop' }
        [pscustomobject]@{ SignInShortcut = $installed; SupervisorRunning = (Test-WorkbenchSupervisor); SignInMode = $mode }
        return
    }
    if ($Install) {
        [void](Get-WorkbenchPython)
        if (-not $installed -or $shortcut.Arguments -ne $launch) {
            $shortcut.TargetPath = $shell
            $shortcut.Arguments = $launch
            $shortcut.WorkingDirectory = $root
            $shortcut.WindowStyle = 7
            $shortcut.Save()
        }
        return
    }
    if ($installed) { Remove-Item -LiteralPath $path }
}

if ($Stop -or $Uninstall) {
    for ($i = 0; $i -lt 450; $i++) {
        if (-not (Test-WorkbenchSupervisor -RequestStop)) { return }
        Start-Sleep -Milliseconds 100
    }
    throw 'Shutdown requested. The worker has not exited yet.'
}

$python = Get-WorkbenchPython
if (-not $Run) {
    if (Test-WorkbenchSupervisor) { return }
    $child = Start-Process -FilePath $shell -WorkingDirectory $root -WindowStyle Hidden -PassThru -ArgumentList $launch
    for ($i = 0; $i -lt 100; $i++) {
        if (Test-WorkbenchSupervisor) { return }
        if ($child.HasExited) { break }
        Start-Sleep -Milliseconds 100
    }
    throw 'Could not start the workbench supervisor.'
}

# Each supervisor has its own stop event. No PID files or process-name matching.
# Closing this pipe also signals the worker if the supervisor exits unexpectedly.
$created = $false
$shutdown = [Threading.EventWaitHandle]::new($false, 'ManualReset', $signalName, [ref]$created)
try {
    if (-not $created) { return }
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $python
    $info.WorkingDirectory = $root
    $workerMode = if ($NativeCurrentLogin) { '--native-current-login' } else { '--desktop' }
    $info.Arguments = "-E -s -B -X utf8 -m automation.workbench_worker $workerMode --base-url https://ledu-school-archive.pages.dev --exit-on-stdin-close"
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $delay = 10
    while (-not $shutdown.WaitOne(0)) {
        $uptime = [Diagnostics.Stopwatch]::StartNew()
        $worker = $null
        try {
            $worker = [Diagnostics.Process]::Start($info)
            while (-not $worker.WaitForExit(500)) {
                if ($shutdown.WaitOne(0)) {
                    $worker.StandardInput.Close()
                    $worker.WaitForExit()
                    return
                }
            }
        } catch [ComponentModel.Win32Exception] {
            # Conda may be temporarily unavailable during an update.
            if ($null -ne $worker) { throw }
        } finally {
            if ($null -ne $worker) { $worker.Dispose() }
        }
        # The worker handles network outages. Restart only exited processes.
        if ($uptime.Elapsed.TotalMinutes -ge 5) { $delay = 10 }
        if ($shutdown.WaitOne($delay * 1000)) { return }
        $delay = [Math]::Min(300, $delay * 2)
    }
} finally {
    $shutdown.Dispose()
}
