$ErrorActionPreference = 'Stop'

function Resolve-OkspPython {
    param([string]$Root)

    $bundled = Join-Path $Root 'python\python.exe'
    if (Test-Path -LiteralPath $bundled) {
        return @{ Exe = $bundled; Prefix = @() }
    }

    $venv = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) {
        return @{ Exe = $venv; Prefix = @() }
    }

    $pyLauncher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $null = & $pyLauncher.Source -3.12 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            return @{ Exe = $pyLauncher.Source; Prefix = @('-3.12') }
        }
    }

    foreach ($name in @('python.exe', 'python')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like '*\WindowsApps\*') { continue }
        $ver = & $cmd.Source -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and ($ver -join '').Trim() -eq '3.12') {
            return @{ Exe = $cmd.Source; Prefix = @() }
        }
    }

    throw "Python 3.12 not found. Expected python\python.exe, .venv\Scripts\python.exe, py -3.12, or Python 3.12 on PATH."
}

$runner = Join-Path $PSScriptRoot 'src\agent_bridge\runner.py'
if (-not (Test-Path -LiteralPath $runner)) {
    throw "Runner script not found: $runner"
}
$pyInfo = Resolve-OkspPython -Root $PSScriptRoot
$pyExe = $pyInfo.Exe
$pyPrefix = $pyInfo.Prefix

$prevEnc = $global:OutputEncoding
$global:OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$ErrorActionPreference = 'Continue'
try {
    $cliArgs = @()
    foreach ($a in $args) {
        if ($a -is [System.Array]) {
            $cliArgs += ($a -join ',')
        } else {
            $cliArgs += $a
        }
    }
    $wantsStdin = [bool]($cliArgs | Where-Object { $_ -eq '--stdin' -or $_ -eq '-' -or $_ -eq '--json=-' })
    if ($MyInvocation.ExpectingInput -and $wantsStdin) {
        $input | & $pyExe @pyPrefix -X utf8 $runner @cliArgs
    } else {
        & $pyExe @pyPrefix -X utf8 $runner @cliArgs
    }
    exit $LASTEXITCODE
} finally {
    $global:OutputEncoding = $prevEnc
}
