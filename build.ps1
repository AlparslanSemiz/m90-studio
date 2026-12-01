# Builds dist\M90Studio.exe (single file, no console) with PyInstaller.
#   pip install -r requirements.txt pyinstaller
#   .\build.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force build | Out-Null
# render the app icon to an .ico for the executable
python -c "import sys; sys.argv=['x']; from PySide6.QtWidgets import QApplication; app=QApplication(sys.argv); import importlib.util as u; s=u.spec_from_file_location('m','app.pyw'); m=u.module_from_spec(s); s.loader.exec_module(m); m.draw_icon(256).save(r'build\m90studio.ico','ICO')"
python -m PyInstaller --noconfirm --onefile --windowed --name M90Studio `
    --icon build\m90studio.ico `
    --exclude-module tkinter `
    app.pyw
Write-Host "Built dist\M90Studio.exe"
