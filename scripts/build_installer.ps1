# Builds the Windows installer:  .\scripts\build_installer.ps1
#   build\app\                  staged app (code, uv.exe, launcher)  - also runnable directly
#   dist\WhisCriber-Setup-X.exe the installer (needs Inno Setup 6: winget install JRSoftware.InnoSetup)
$ErrorActionPreference = "Stop"
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$build = Join-Path $root "build"
$stage = Join-Path $build "app"
$version = ((Get-Content (Join-Path $root "pyproject.toml")) | Select-String '^version\s*=\s*"(.+)"').Matches[0].Groups[1].Value
Write-Host "Building WhisCriber $version"

if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage, (Join-Path $stage "docs") | Out-Null

# 1. App code and the exact dependency lock (uv installs from it on first start)
robocopy (Join-Path $root "src") (Join-Path $stage "src") /E /XD __pycache__ /NFL /NDL /NJH /NJS | Out-Null
robocopy (Join-Path $root "examples") (Join-Path $stage "examples") /E /NFL /NDL /NJH /NJS | Out-Null
foreach ($f in "pyproject.toml", "uv.lock", "README.md", "THIRD_PARTY_NOTICES.md") { Copy-Item (Join-Path $root $f) $stage }
foreach ($f in "guide.html", "index.html", "style.css", "site.js", "demo.js", "demo.mp3", "logo.svg", "img") {  # the user guide
    Copy-Item -Recurse (Join-Path $root "docs\$f") (Join-Path $stage "docs")
}
Set-Content -Path (Join-Path $stage "VERSION") -Value $version -Encoding ascii -NoNewline

# 2. uv (single executable)
$uv = (Get-Command uv -ErrorAction Stop).Source
Copy-Item $uv (Join-Path $stage "uv.exe")

# 3. Icon (drawn with Pillow from the dev environment) and the launcher
$ico = Join-Path $build "whiscriber.ico"
$env:UV_PROJECT_ENVIRONMENT = "$env:USERPROFILE\.whiscriber\venv"
uv run --no-sync --project $root python -c @"
from PIL import Image, ImageDraw, ImageFont
img = Image.new('RGBA', (256, 256), (0, 0, 0, 0)); d = ImageDraw.Draw(img)
d.rounded_rectangle((8, 8, 248, 248), radius=56, fill=(36, 88, 198, 255))
for i, h in enumerate((70, 130, 170, 110, 60)):  # sound-wave bars
    x = 52 + i * 34; d.rounded_rectangle((x, 128 - h // 2, x + 20, 128 + h // 2), radius=10, fill=(255, 255, 255, 255))
img.save(r'$ico', sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
"@
$csc = Get-ChildItem "C:\Windows\Microsoft.NET\Framework64\v4.*\csc.exe" | Select-Object -Last 1
$exeOut = Join-Path $stage "WhisCriber.exe"
$csSrc = Join-Path $root "packaging\launcher\WhisCriberLauncher.cs"
& $csc.FullName /nologo /target:winexe /optimize+ "/win32icon:$ico" "/out:$exeOut" `
    /r:System.Windows.Forms.dll /r:System.Drawing.dll $csSrc
if ($LASTEXITCODE -ne 0) { throw "Launcher compilation failed" }

$size = (Get-ChildItem $stage -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("Staged app: {0} ({1:N0} MB)" -f $stage, $size)

# 4. Installer
$iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    $iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
              "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) {
    Write-Warning "Inno Setup 6 not found - staged app only. Install it with: winget install JRSoftware.InnoSetup"
    exit 0
}
& $iscc /Q "/DAppVersion=$version" (Join-Path $root "packaging\WhisCriber.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Get-Item (Join-Path $root "dist\WhisCriber-Setup-$version.exe") | Select-Object FullName, @{n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }
