param(
    [ValidateSet('server','test','live-check')][string]$Mode = 'server',
    [string]$PythonExe = ''
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not $PythonExe) {
    foreach ($versionFolder in @('Python313','Python312','Python311')) {
        $candidate = Join-Path $env:LOCALAPPDATA ('Programs\Python\' + $versionFolder + '\python.exe')
        if (Test-Path -LiteralPath $candidate) { $PythonExe = $candidate; break }
    }
}
if (-not $PythonExe) { $PythonExe = (Get-Command python -ErrorAction Stop).Source }
& $PythonExe -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
if ($LASTEXITCODE -ne 0) { throw 'Python 3.11+ required. Use -PythonExe to choose an interpreter.' }
$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    & $PythonExe -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
& $venvPython -m pip install -e '.[dev]'
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
switch ($Mode) {
    'test' { & $venvPython -m pytest tests -q }
    'live-check' { & $venvPython scripts\live_check.py }
    default { & $venvPython -m homefit.server }
}
exit $LASTEXITCODE
