param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir,
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'

try {
    $root = [System.IO.Path]::GetFullPath($InstallDir)
    $runtime = Join-Path $root 'runtime\python'
    $venv = Join-Path $root '.venv\Scripts'
    $executables = @($runtime, $venv) | ForEach-Object {
        Join-Path $_ 'Mica.exe'
        Join-Path $_ 'python.exe'
        Join-Path $_ 'pythonw.exe'
    }

    function Get-MicaProcess {
        $processes = Get-CimInstance -ClassName Win32_Process -OperationTimeoutSec 8 -Filter "Name = 'Mica.exe' OR Name = 'python.exe' OR Name = 'pythonw.exe'"
        $owned = $processes | Where-Object {
            $_.ExecutablePath -in $executables -and
            ($Port -eq 0 -or $_.CommandLine -match "(?:^|\s)--port\s+$Port(?:\s|$)")
        }
        # A venv redirector starts the base interpreter as a child process.
        foreach ($launcher in ($owned | Where-Object { (Split-Path -Parent $_.ExecutablePath) -eq $venv })) {
            $processes | Where-Object {
                $_.ParentProcessId -eq $launcher.ProcessId -and $_.CreationDate -ge $launcher.CreationDate
            }
        }
        $owned
    }

    foreach ($match in (Get-MicaProcess)) {
        $process = Get-Process -Id $match.ProcessId -ErrorAction SilentlyContinue
        if ($null -ne $process) {
            try {
                Stop-Process -InputObject $process -Force
                Wait-Process -InputObject $process -Timeout 10
            } catch {
                if (-not $process.HasExited) { throw }
            }
        }
    }

    if (Get-MicaProcess) {
        throw 'Mica is still running in the selected installation directory.'
    }
    exit 0
} catch {
    Write-Error -ErrorAction Continue $_
    exit 1
}
