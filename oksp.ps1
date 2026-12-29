$ErrorActionPreference = 'Stop'
$py = Join-Path $PSScriptRoot 'python\python.exe'
if (-not (Test-Path $py)) {
    throw "Embedded Python not found: $py"
}
$prevEnc = $global:OutputEncoding
$global:OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$ErrorActionPreference = 'Continue'
try {
    if ($MyInvocation.ExpectingInput) {
        $input | & $py -X utf8 -m src.agent_bridge.runner @args
    } else {
        & $py -X utf8 -m src.agent_bridge.runner @args
    }
    exit $LASTEXITCODE
} finally {
    $global:OutputEncoding = $prevEnc
}
