param([switch]$SkipTest)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$env:PYTHONUTF8 = '1'

$UvVersion = '0.14.0'
$UvSha256 = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
$Root = $PSScriptRoot
$Tools = Join-Path $Root '.tools'
$Uv = Join-Path $Tools 'uv.exe'
$Venv = Join-Path $Root '.venv'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Bin = Join-Path $Venv 'bin'

function Stop-Setup([string]$Message) {
    Write-Host "SETUP FAILED: $Message"
    exit 1
}

function Test-Libraries {
    & $Python -c "import onnxruntime, cv2, pymupdf"
    return ($LASTEXITCODE -eq 0)
}

Set-Location -LiteralPath $Root
Write-Host "Folder: $Root"
if (-not [Environment]::Is64BitOperatingSystem) { Stop-Setup '64-bit Windows is required.' }
if ($Root.Length -gt 110) { Stop-Setup 'The folder path is too long. Move the project to a short folder such as C:\medbooks and run setup again.' }
if ($Root -match 'OneDrive') { Write-Host 'WARNING: this folder is synced by OneDrive. C:\medbooks is safer and faster.' }

Write-Host '[1/6] uv (Python installer)'
New-Item -ItemType Directory -Force -Path $Tools | Out-Null
if (-not (Test-Path -LiteralPath $Uv)) {
    $Zip = Join-Path $Tools 'uv.zip'
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $Zip
    if ((Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash -ne $UvSha256) {
        Remove-Item -LiteralPath $Zip
        Stop-Setup 'The uv download is damaged (wrong SHA256). Run setup again.'
    }
    Expand-Archive -LiteralPath $Zip -DestinationPath $Tools -Force
    Remove-Item -LiteralPath $Zip
}
if (-not (Test-Path -LiteralPath $Uv)) { Stop-Setup 'uv.exe was not found after download. An antivirus program may have removed it.' }

Write-Host '[2/6] Python 3.12'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools 'python'
$env:UV_CACHE_DIR = Join-Path $Tools 'cache'
if (-not (Test-Path -LiteralPath $Python)) {
    & $Uv venv --python 3.12 --managed-python $Venv
    if ($LASTEXITCODE -ne 0) { Stop-Setup 'Python could not be installed. Check the internet connection.' }
}

Write-Host '[3/6] Python libraries'
& $Uv pip install --python $Python -r (Join-Path $Root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Stop-Setup 'The Python libraries could not be installed. Check the internet connection.' }

Write-Host '[4/6] Microsoft Visual C++ runtime'
if (-not (Test-Libraries)) {
    Write-Host 'The Visual C++ runtime is missing. Windows will ask for permission: choose Yes.'
    $Vc = Join-Path $Tools 'vc_redist.x64.exe'
    Invoke-WebRequest -UseBasicParsing -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile $Vc
    $Signature = Get-AuthenticodeSignature -LiteralPath $Vc
    if ($Signature.Status -ne 'Valid' -or $Signature.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        Remove-Item -LiteralPath $Vc
        Stop-Setup 'The Visual C++ installer has no valid Microsoft signature.'
    }
    $Install = Start-Process -FilePath $Vc -ArgumentList '/install', '/passive', '/norestart' -Verb RunAs -Wait -PassThru
    if ($Install.ExitCode -notin 0, 1638, 3010) { Stop-Setup "The Visual C++ installer ended with code $($Install.ExitCode)." }
    if (-not (Test-Libraries)) { Stop-Setup 'The libraries still do not load. Restart Windows and run setup again.' }
}

Write-Host '[5/6] Same command on every system: .venv/bin/python'
if (-not (Test-Path -LiteralPath (Join-Path $Bin 'python.exe'))) {
    New-Item -ItemType Junction -Path $Bin -Target (Join-Path $Venv 'Scripts') | Out-Null
}
New-Item -ItemType Directory -Force -Path (Join-Path $Root 'source_books') | Out-Null

Write-Host '[6/6] Check'
if ($SkipTest) { & "$Bin\python.exe" mpt.py doctor --quick } else { & "$Bin\python.exe" mpt.py doctor }
exit $LASTEXITCODE
