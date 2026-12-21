# Run in a fresh PowerShell process. Only the selected lab fixture is executable.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^T-[0-9a-f]{12}$')]
    [string]$TaskId
)
$ErrorActionPreference = 'Stop'
$base = Join-Path $PSScriptRoot 'output'
$run = Join-Path $base $TaskId
foreach ($path in @($base,$run,(Join-Path $run 'mean.py'),(Join-Path $run 'checks.py'))) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked lab files are not allowed.' }
}

$env:CONDA_NO_PLUGINS = 'true'
if (-not $env:CONDA_PREFIX -or (Split-Path -Leaf $env:CONDA_PREFIX) -ne 'Quantum') {
    $target = 'Quantum'
    $condaPython = $env:CONDA_PYTHON_EXE
    if (-not $condaPython -and $env:_CONDA_ROOT) { $condaPython = Join-Path $env:_CONDA_ROOT 'python.exe' }
    $registry = Join-Path $env:USERPROFILE '.conda\environments.txt'
    if (-not $condaPython -and (Test-Path -LiteralPath $registry -PathType Leaf)) {
        foreach ($location in Get-Content -LiteralPath $registry -Encoding UTF8) {
            if ($location -and (Test-Path -LiteralPath (Join-Path $location 'Scripts\conda.exe')) -and
                (Test-Path -LiteralPath (Join-Path $location 'conda-meta\history'))) {
                $condaPython = Join-Path $location 'python.exe'
                break
            }
        }
    }
    # Only a trusted local Conda installation produces the activation script.
    # No input from team messages or files is evaluated as shell code.
    if ($condaPython -and (Test-Path -LiteralPath $condaPython -PathType Leaf)) {
        $activation = & $condaPython -I -m conda shell.powershell activate $target
    } else {
        $conda = Get-Command -Name conda.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $activation = & $conda.Source shell.powershell activate $target
    }
    if ($LASTEXITCODE -ne 0 -or -not $activation) { throw 'Could not activate Quantum.' }
    $activation | Out-String | Invoke-Expression
}
if (-not $env:CONDA_PREFIX -or (Split-Path -Leaf $env:CONDA_PREFIX) -ne 'Quantum') {
    throw 'Expected the Quantum Conda environment.'
}
$interpreter = Join-Path $env:CONDA_PREFIX 'python.exe'
if (-not (Test-Path -LiteralPath (Join-Path $env:CONDA_PREFIX 'conda-meta\history')) -or
    (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source -ne $interpreter) {
    throw 'Quantum activation was incomplete.'
}
Write-Output "Active Conda environment: Quantum ($interpreter)"
Push-Location -LiteralPath $run
try {
    & $interpreter -B -E -s -X utf8 'checks.py'
    $result = $LASTEXITCODE
} finally { Pop-Location }
exit $result
