param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir,
    [string]$Package = 'rapidocr-onnxruntime>=1.4.4,<2'
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Test-OcrImport([string]$PyExe) {
    $ErrorActionPreference = 'Continue'
    & $PyExe -c "import rapidocr_onnxruntime" *> $null
    return ($LASTEXITCODE -eq 0)
}

try {
    $root = [System.IO.Path]::GetFullPath($InstallDir)
    $embedPy = Join-Path $root 'runtime\python\python.exe'
    $extrasDir = Join-Path $root 'extras'
    $venvPy = Join-Path $root '.venv\Scripts\python.exe'

    if (Test-Path -LiteralPath $embedPy) {
        if (Test-OcrImport $embedPy) {
            Write-Output 'studio-ocr is already installed.'
            exit 0
        }
        New-Item -ItemType Directory -Force -Path $extrasDir | Out-Null
        $pipPyz = Join-Path $env:TEMP ("mica-pip-{0}.pyz" -f ([guid]::NewGuid().ToString('N')))
        try {
            Write-Output 'Downloading standalone pip bootstrap...'
            Invoke-WebRequest -UseBasicParsing -Uri 'https://bootstrap.pypa.io/pip/pip.pyz' -OutFile $pipPyz
            Write-Output "Installing $Package into extras directory..."
            & $embedPy $pipPyz install --no-compile --target $extrasDir --upgrade --only-binary=:all: --timeout 60 --retries 3 $Package
            if ($LASTEXITCODE -ne 0) {
                throw "pip install failed with exit code $LASTEXITCODE"
            }
        } finally {
            if (Test-Path -LiteralPath $pipPyz) {
                Remove-Item -LiteralPath $pipPyz -Force -ErrorAction SilentlyContinue
            }
        }
        if (-not (Test-OcrImport $embedPy)) {
            throw 'OCR package installed, but import rapidocr_onnxruntime failed.'
        }
        Get-ChildItem -LiteralPath $extrasDir -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Write-Output 'studio-ocr installed successfully.'
        exit 0
    }

    if (Test-Path -LiteralPath $venvPy) {
        if (Test-OcrImport $venvPy) {
            Write-Output 'studio-ocr is already installed.'
            exit 0
        }
        & $venvPy -m pip install --upgrade --timeout 60 --retries 3 $Package
        if ($LASTEXITCODE -ne 0 -or -not (Test-OcrImport $venvPy)) {
            throw "OCR package install failed in venv (exit code $LASTEXITCODE)."
        }
        Write-Output 'studio-ocr installed successfully.'
        exit 0
    }

    throw "Mica Python runtime not found under $root"
} catch {
    Write-Error -ErrorAction Continue $_
    exit 1
}
