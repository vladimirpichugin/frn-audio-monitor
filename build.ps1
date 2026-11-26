param([string]$Python = ".\.venv\Scripts\python.exe")
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot "build\cache"
    New-Item -ItemType Directory -Force -Path build | Out-Null
    & $Python -c "from frn.windows import icon_image; icon_image().save('build/monitor.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64)])"
    if ($LASTEXITCODE) { throw "Icon generation failed" }
    $icon = Join-Path $PSScriptRoot "build\monitor.ico"
    & $Python -m PyInstaller --noconfirm --onefile --windowed --noupx --name FRNAudioMonitor --icon $icon --specpath build --workpath build/work --distpath dist --hidden-import pystray._win32 monitor.py
    if ($LASTEXITCODE) { throw "PyInstaller failed" }
    Get-Item -LiteralPath dist/FRNAudioMonitor.exe | Select-Object FullName, Length
} finally {
    Pop-Location
}
