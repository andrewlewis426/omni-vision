# Run from the repository root with Python 3.12, requirements and PyInstaller 6.
$ErrorActionPreference = "Stop"
$version = python -c "from omni_vision import __version__; print(__version__)"
if (!$version -or ($env:GITHUB_REF_TYPE -eq 'tag' -and $env:GITHUB_REF_NAME -ne "v$version")) {
    throw "Tag must match the package version v$version"
}
python -m PyInstaller --noconfirm --clean --onedir --name OmniVision --paths . --icon omni_vision/static/icon.ico --add-data "omni_vision/static:omni_vision/static" tools/windows_entry.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

$folder = "dist/OmniVision"
Copy-Item LICENSE, README.md, CONTRIBUTORS, omni_vision.example.json $folder
Copy-Item docs $folder -Recurse -Force
'@echo off', 'cd /d "%~dp0"', 'OmniVision.exe run', 'pause' | Set-Content "$folder/Start Live.bat" -Encoding ascii
# Include the Python runtime and dependency license notices with the executable.
$runtime = python -c "import sys; print(sys.base_prefix)"
$site = python -c "import sysconfig; print(sysconfig.get_path('purelib'))"
$licenses = New-Item -ItemType Directory -Force "$folder/Licenses"
Copy-Item "$runtime/LICENSE.txt" "$licenses/Python.txt"
Get-ChildItem $site -Directory -Filter '*.dist-info' | ForEach-Object {
    $dest = New-Item -ItemType Directory -Force "$licenses/$($_.Name)"
    Get-ChildItem $_.FullName -Include 'LICENSE*','COPYING*','NOTICE*' -Recurse -File | ForEach-Object {
        $target = Join-Path $dest.FullName ($_.FullName.Substring($site.Length+1) -replace '[\\/]', '_')
        Copy-Item $_.FullName $target
    }
}
$zip = "OmniVision-$version-windows-x64.zip"
# tar includes hidden files that Compress-Archive may skip.
tar -a -cf "dist/$zip" -C dist OmniVision
if ($LASTEXITCODE) { throw "Archiving failed" }
$hash = (Get-FileHash -Algorithm SHA256 "dist/$zip").Hash.ToLower()
# Keep the checksum readable by both macOS shasum and GNU sha256sum.
"$hash  $zip`n" | Set-Content "dist/$zip.sha256" -Encoding ascii -NoNewline
Expand-Archive "dist/$zip" -DestinationPath build/smoke -Force
python tools/smoke_windows.py build/smoke/OmniVision/OmniVision.exe
if ($LASTEXITCODE) { throw "Packaged demo failed" }
