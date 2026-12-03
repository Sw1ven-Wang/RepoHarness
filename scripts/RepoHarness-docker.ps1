[CmdletBinding(PositionalBinding=$false)]
param(
    [string]$StateRoot,
    [Parameter(ValueFromRemainingArguments=$true)]
    [string[]]$RepoHarnessArguments
)
$ErrorActionPreference='Stop'
$projectRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$sandboxProfile=Get-Content -LiteralPath (Join-Path $projectRoot 'examples/sandbox/validation-config.json') -Raw | ConvertFrom-Json
if (-not $StateRoot) { $StateRoot=Join-Path $projectRoot '.RepoHarness/docker-runs' }
$pythonPath=Join-Path $projectRoot '.venv/Scripts/python.exe'
& $pythonPath -m RepoHarness --state-root $StateRoot --sandbox docker --image $sandboxProfile.image `
    --provider $sandboxProfile.provider --model $sandboxProfile.model --base-url $sandboxProfile.base_url `
    --api-key-env $sandboxProfile.api_key_env --reasoning-effort $sandboxProfile.reasoning_effort @RepoHarnessArguments
exit $LASTEXITCODE
