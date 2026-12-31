<#
.SYNOPSIS
Starts the production Ledu workbench supervisor for this Windows user.
.DESCRIPTION
Run .\automation\start-workbench.ps1 with no options to start now, or
with -Install to add a sign-in shortcut and an interactive recovery task. Both use
NativeCurrentLogin. The explicit -NativeCurrentLogin switch remains valid.
An install changes future sign-ins only. -Status reports the installed mode
and supervisor presence. The website's heartbeat determines availability.
-Stop requests shutdown until the next start or sign-in. -Uninstall also
removes this checkout's shortcut and task. Neither closes the Codex desktop app.
#>
[CmdletBinding(DefaultParameterSetName = 'Start')]
param(
    [Parameter(ParameterSetName = 'Install')][switch]$Install,
    [Parameter(ParameterSetName = 'Uninstall')][switch]$Uninstall,
    [Parameter(ParameterSetName = 'Status')][switch]$Status,
    [Parameter(ParameterSetName = 'Stop')][switch]$Stop,
    [Parameter(ParameterSetName = 'Run')][switch]$Run,
    [Parameter(ParameterSetName = 'Run')][switch]$Recover,
    [switch]$NativeCurrentLogin
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$shell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$desktopLaunch = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $PSCommandPath + '" -Run'
$nativeLaunch = $desktopLaunch + ' -NativeCurrentLogin'
$launch = $nativeLaunch
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$hash = [Security.Cryptography.SHA256]::Create()
try {
    $bytes = $hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant()))
    $signalName = "Local\LeduWorkbench-$sid-" + [BitConverter]::ToString($bytes)
    $instance = [BitConverter]::ToString($bytes, 0, 12).Replace('-', '')
} finally {
    $hash.Dispose()
}
$taskName = "Ledu-AI-Workbench-$instance"
$recoveryLaunch = "$nativeLaunch -Recover"
$launcher = Join-Path $PSScriptRoot 'workbench_launcher.py'
$quietLaunch = '-I -S -B "' + $launcher + '" "' + $signalName + '" "' + $PSCommandPath + '" -Run -NativeCurrentLogin'
$quietRecovery = "$quietLaunch -Recover"
$pauseFile = Join-Path $env:LOCALAPPDATA "LeduWorkbench\paused-$instance.txt"

function Get-WorkbenchLogon {
    # A Windows logon SID changes on sign-in, even for the same user.
    $info = [Diagnostics.ProcessStartInfo]::new("$env:WINDIR\System32\whoami.exe", '/logonid')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $process = [Diagnostics.Process]::Start($info)
    try {
        $logon = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
    } finally { $process.Dispose() }
    if ($logon -notmatch 'S-1-5-5-\d+-\d+') { throw 'Windows logon ID unavailable.' }
    return $Matches[0]
}

function Suspend-WorkbenchRecovery {
    $logon = Get-WorkbenchLogon
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $pauseFile))
    [IO.File]::WriteAllText($pauseFile, $logon)
}

function Test-WorkbenchPaused {
    return [IO.File]::Exists($pauseFile) -and [IO.File]::ReadAllText($pauseFile) -eq (Get-WorkbenchLogon)
}

function Register-WorkbenchRecovery($folder, $service, $existing) {
    $task = $service.NewTask(0)
    $task.RegistrationInfo.Description = 'Recover the signed-in Ledu AI Workbench supervisor after an unexpected exit.'
    $task.Principal.UserId = $sid
    $task.Principal.LogonType = 3 # Interactive token, no stored password.
    $task.Settings.MultipleInstances = 2 # IgnoreNew
    $task.Settings.DisallowStartIfOnBatteries = $false
    $task.Settings.StopIfGoingOnBatteries = $false
    $task.Settings.StartWhenAvailable = $true
    $task.Settings.ExecutionTimeLimit = 'PT0S'
    $logon = $task.Triggers.Create(9) # LogonTrigger
    $logon.UserId = $sid
    # A cancelled reboot may kill both processes without a new sign-in.
    $timer = $task.Triggers.Create(1) # TimeTrigger, indefinite repetition
    $timer.StartBoundary = (Get-Date).AddMinutes(1).ToString('s')
    $timer.Repetition.Interval = 'PT1M'
    $action = $task.Actions.Create(0)
    $action.Path = $windowless
    $action.Arguments = $quietRecovery
    $action.WorkingDirectory = $root
    $flags = if ($existing) { 4 } else { 2 } # Update only our own task, or create.
    [void]$folder.RegisterTaskDefinition($taskName, $task, $flags, $sid, $null, 3)
}

$interpreters = @(
    'D:\Program\anaconda3\python.exe'
    (Join-Path $env:USERPROFILE 'anaconda3\python.exe')
    (Join-Path $env:ProgramData 'anaconda3\python.exe')
)
$windowlessPaths = foreach ($exe in $interpreters) { Join-Path (Split-Path -Parent $exe) 'pythonw.exe' }
function Get-WorkbenchPython {
    foreach ($candidate in $interpreters) {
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

if ($Recover -and (-not $Run -or -not $NativeCurrentLogin)) { throw 'Invalid recovery invocation.' }
if ($Install -or $Uninstall -or $Status -or $Recover) {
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
    # Accept the previous direct PowerShell entries during upgrade or removal.
    $oldShortcut = $shortcut.TargetPath -eq $shell -and $shortcut.Arguments -in @($desktopLaunch, $nativeLaunch)
    $quietShortcut = $shortcut.TargetPath -in $windowlessPaths -and $shortcut.Arguments -eq $quietLaunch
    if ($installed -and -not ($oldShortcut -or $quietShortcut)) {
        throw 'Startup shortcut belongs to another installation. Left unchanged.'
    }
    if ($Recover) {
        if (-not $installed -or -not ($quietShortcut -or $shortcut.Arguments -eq $nativeLaunch) -or
                (Test-WorkbenchSupervisor) -or (Test-WorkbenchPaused)) { return }
    } else {
        $service = New-Object -ComObject Schedule.Service
        $service.Connect()
        $folder = $service.GetFolder('\')
        try { $task = $folder.GetTask($taskName) } catch [IO.FileNotFoundException] { $task = $null }
        if ($task) {
            $actions = $task.Definition.Actions
            $action = $actions.Item(1)
            $oldTask = $action.Path -eq $shell -and $action.Arguments -eq $recoveryLaunch
            $quietTask = $action.Path -in $windowlessPaths -and $action.Arguments -eq $quietRecovery
            if ($actions.Count -ne 1 -or -not ($oldTask -or $quietTask) -or $action.WorkingDirectory -ne $root) {
                throw 'Recovery task belongs to another installation. Left unchanged.'
            }
        }
    }
    if ($Status) {
        $mode = if (-not $installed) { 'None' } elseif ($quietShortcut -or $shortcut.Arguments -eq $nativeLaunch) {
            'NativeCurrentLogin'
        } else { 'Desktop' }
        [pscustomobject]@{
            SignInShortcut = $installed
            SupervisorRunning = (Test-WorkbenchSupervisor)
            SignInMode = $mode
            RecoveryEnabled = $installed -and $task.Enabled -and -not (Test-WorkbenchPaused)
        }
        return
    }
    if ($Install) {
        $windowless = Join-Path (Split-Path -Parent (Get-WorkbenchPython)) 'pythonw.exe'
        if (-not (Test-Path -LiteralPath $windowless -PathType Leaf) -or
                -not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw 'Windowless launcher unavailable.' }
        if (-not (Test-WorkbenchSupervisor)) { Suspend-WorkbenchRecovery }
        if (-not $installed -or -not $quietShortcut -or $shortcut.TargetPath -ne $windowless) {
            $shortcut.TargetPath = $windowless
            $shortcut.Arguments = $quietLaunch
            $shortcut.WorkingDirectory = $root
            $shortcut.WindowStyle = 7
            $shortcut.Save()
        }
        Register-WorkbenchRecovery $folder $service $task
        return
    }
    if ($Uninstall) {
        if ($task) { $folder.DeleteTask($taskName, 0) }
        if ($installed) { Remove-Item -LiteralPath $path }
        [IO.File]::Delete($pauseFile)
    }
}

if ($Stop -or $Uninstall) {
    if ($Stop) { Suspend-WorkbenchRecovery }
    for ($i = 0; $i -lt 450; $i++) {
        if (-not (Test-WorkbenchSupervisor -RequestStop)) { return }
        Start-Sleep -Milliseconds 100
    }
    throw 'Shutdown requested. The worker has not exited yet.'
}

$python = Get-WorkbenchPython
if (-not $Recover) { [IO.File]::Delete($pauseFile) }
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
    # Stop or uninstall may have raced the scheduled invocation.
    if ($Recover -and ((Test-WorkbenchPaused) -or -not (Test-Path -LiteralPath $path))) { return }
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $python
    $info.WorkingDirectory = $root
    $workerMode = '--native-current-login'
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
