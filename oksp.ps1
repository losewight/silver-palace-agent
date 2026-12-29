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
    $wantsStdin = [bool]($args | Where-Object { $_ -eq '--stdin' -or $_ -eq '-' -or $_ -eq '--json=-' })
    if ($MyInvocation.ExpectingInput -and $wantsStdin) {
        $input | & $py -X utf8 $runner @args
    } else {
        & $py -X utf8 $runner @args
    }
    exit $LASTEXITCODE
} finally {
    $global:OutputEncoding = $prevEnc
}
