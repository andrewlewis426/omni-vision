# Put "Omni Vision" (and a demo shortcut) on the desktop and in the Start menu.
#   powershell -ExecutionPolicy Bypass -File scripts\make-shortcuts.ps1
$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$pyw = Join-Path $repo ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) { throw "Run scripts\setup.ps1 first (no .venv yet)." }
$icon = Join-Path $repo "omni_vision\static\icon.ico"
$shell = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath("Desktop"), (Join-Path ([Environment]::GetFolderPath("Programs")) ""))
foreach ($dir in $places) {
    foreach ($s in @(@{Name="Omni Vision"; Args="-m omni_vision run --window"},
                     @{Name="Omni Vision (demo)"; Args="-m omni_vision demo --window"})) {
        $lnk = $shell.CreateShortcut((Join-Path $dir ($s.Name + ".lnk")))
        $lnk.TargetPath = $pyw
        $lnk.Arguments = $s.Args
        $lnk.WorkingDirectory = $repo
        if (Test-Path $icon) { $lnk.IconLocation = $icon }
        $lnk.Description = "Impact replay next to every Omni shot metric"
        $lnk.Save()
    }
}
Write-Host "Shortcuts added to the desktop and Start menu: Omni Vision, Omni Vision (demo)."
