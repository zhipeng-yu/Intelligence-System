# Start the local synthetic-photo Ark preview with the Windows route for Ark.
[CmdletBinding(PositionalBinding=$false)]
param(
    [ValidateRange(1, 65535)]
    [int] $Port = $(if ($env:LEDU_PREVIEW_PORT) { [int] $env:LEDU_PREVIEW_PORT } else { 8789 }),
    [switch] $OpenBrowser,
    [Parameter(ValueFromRemainingArguments)]
    [string[]] $Sample = @()
)

$ErrorActionPreference = 'Stop'
$workbenchUrl = "http://127.0.0.1:$Port/?grading=workbench"

function Test-WorkbenchReady {
    $request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/test/ark-samples/chinese-composition.png")
    $request.Proxy = $null
    $request.Timeout = 1000
    $request.AllowAutoRedirect = $false
    try {
        $response = $request.GetResponse()
        try { return $response.ContentType -eq 'image/png' }
        finally { $response.Close() }
    } catch [Net.WebException] {
        if ($_.Exception.Response) { $_.Exception.Response.Close() }
        return $false
    }
}

if ($OpenBrowser -and (Test-WorkbenchReady)) {
    Start-Process $workbenchUrl
    return
}
$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
$start.WorkingDirectory = Split-Path -Parent $PSScriptRoot
$start.UseShellExecute = $false
$start.CreateNoWindow = [bool] $OpenBrowser
$start.EnvironmentVariables['LEDU_PREVIEW_PORT'] = [string] $Port

$target = [uri] 'https://ark.cn-beijing.volces.com/api/v3/responses'
$route = [Net.WebRequest]::GetSystemWebProxy()
$proxyFlag = '--no-use-env-proxy'
if ($route -and !$route.IsBypassed($target)) {
    $proxy = $route.GetProxy($target)
    if ($proxy -and $proxy -ne $target) {
        if ($proxy.Scheme -notin 'http', 'https' -or $proxy.UserInfo -or $proxy.AbsolutePath -ne '/' -or $proxy.Query -or $proxy.Fragment) {
            throw 'The configured Windows proxy for Ark must be an HTTP(S) proxy without embedded credentials.'
        }
        $start.EnvironmentVariables['HTTPS_PROXY'] = $proxy.GetLeftPart([UriPartial]::Authority)
        $start.EnvironmentVariables['NO_PROXY'] = '127.0.0.1,localhost,::1'
        $proxyFlag = '--use-env-proxy'
    }
}

# Valid Windows filenames cannot contain a quote, so this also works on Windows PowerShell 5.1.
$nodeArgs = @($proxyFlag, '--env-file=.dev.vars', 'tests/preview-server.mjs', '--ark-samples')
foreach ($name in $Sample) {
    $photo = Get-Item -LiteralPath ($name -replace '^--sample=', '')
    if ($photo -isnot [IO.FileInfo]) { throw 'Each sample must be a local image file.' }
    $nodeArgs += '"--sample=' + $photo.FullName + '"'
}
$start.Arguments = $nodeArgs -join ' '
$server = [Diagnostics.Process]::Start($start)
if ($OpenBrowser) {
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        do {
            if (Test-WorkbenchReady) {
                Start-Process $workbenchUrl
                return
            }
            if ($server.HasExited) { break }
            Start-Sleep -Milliseconds 250
        } while ([DateTime]::UtcNow -lt $deadline)
        throw "Workbench startup failed on port $Port. Check Node.js, .dev.vars and port availability."
    } finally { $server.Dispose() }
}
try {
    Wait-Process -InputObject $server
    if ($server.ExitCode -ne 0) { throw "The Ark preview exited with code $($server.ExitCode)." }
} finally {
    if (!$server.HasExited) { $server.Kill() }
    $server.Dispose()
}
