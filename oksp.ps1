$ErrorActionPreference = 'Stop'
$py = Join-Path $PSScriptRoot 'python\python.exe'
$runner = Join-Path $PSScriptRoot 'src\agent_bridge\runner.py'
if (-not (Test-Path $py)) {
    throw "Embedded Python not found: $py"
}
if (-not (Test-Path $runner)) {
    throw "Runner script not found: $runner"
}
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
        $input | & $py -X utf8 $runner @cliArgs
    } else {
        & $py -X utf8 $runner @cliArgs
    }
    exit $LASTEXITCODE
} finally {
    $global:OutputEncoding = $prevEnc
}
