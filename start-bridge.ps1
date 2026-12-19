param(
    [ValidateRange(1,65535)][int]$Port=4173,
    [switch]$Foreground,
    [switch]$Open
)
$ErrorActionPreference='Stop'
$scriptPath=Join-Path $PSScriptRoot 'bridge.py'
$url="http://127.0.0.1:$Port"
function Test-WordPauseService {
    try {
        $health=Invoke-RestMethod -Uri "$url/health" -TimeoutSec 1
        return $health.service -eq 'word-pause'
    } catch { return $false }
}
if (-not (Test-WordPauseService)) {
    if ($Foreground) {
        if ($Open) { python -B $scriptPath --port $Port --open }
        else { python -B $scriptPath --port $Port }
        exit $LASTEXITCODE
    }
    $exe = (Get-Command pythonw.exe -ErrorAction Stop).Source
    $proc = Start-Process -FilePath $exe -WindowStyle Hidden -WorkingDirectory $PSScriptRoot -ArgumentList @('-B','"bridge.py"','--port',"$Port") -PassThru
    for ($i=0; $i -lt 12; $i++) {
        Start-Sleep -Milliseconds 350
        if (Test-WordPauseService) { break }
        if ($proc.HasExited) { throw 'Failed to start. Check requirements.txt or use -Foreground for details.' }
    }
}
if (-not (Test-WordPauseService)) { throw "No Word Pause service on port $Port" }
Write-Output "Word Pause is running at $url"
if ($Open) { Start-Process $url }

