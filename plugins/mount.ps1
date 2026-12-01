param(
  [string]$ConfigPath = (Join-Path $HOME '.gemini\config\plugins.json')
)

$ErrorActionPreference = 'Stop'
$target = $PSScriptRoot -replace '\\', '/'
$resolvedConfig = if ([IO.Path]::IsPathRooted($ConfigPath)) {
  [IO.Path]::GetFullPath($ConfigPath)
} else {
  [IO.Path]::GetFullPath((Join-Path (Get-Location).ProviderPath $ConfigPath))
}
$configDir = Split-Path -Parent $resolvedConfig
if ($configDir) {
  New-Item -ItemType Directory -Force $configDir | Out-Null
}
$raw = if (Test-Path -LiteralPath $resolvedConfig) { [IO.File]::ReadAllText($resolvedConfig).Trim() } else { '' }
$doc = if ($raw) { $raw | ConvertFrom-Json } else { [pscustomobject]@{} }
if (-not ($doc -is [pscustomobject])) {
  throw "Existing config root must be a JSON object: $resolvedConfig"
}
$entriesProp = $doc.PSObject.Properties['entries']
if ($entriesProp -and $null -ne $entriesProp.Value -and -not ($entriesProp.Value -is [System.Array])) {
  throw "Existing config 'entries' must be a JSON array: $resolvedConfig"
}
$entries = if ($entriesProp -and $entriesProp.Value) { @($entriesProp.Value | Where-Object { $_ }) } else { @() }
if (-not ($entries | Where-Object { $_ -is [pscustomobject] -and ("$($_.path)" -replace '\\', '/').TrimEnd('/') -eq $target })) {
  $entries += [pscustomobject]@{ path = $target }
}
$doc | Add-Member -Force entries @($entries)
$tmp = "$resolvedConfig.tmp.$PID"
try {
  [IO.File]::WriteAllText($tmp, ($doc | ConvertTo-Json -Depth 10) + "`n", [Text.UTF8Encoding]::new($false))
  Move-Item -Force -LiteralPath $tmp -Destination $resolvedConfig
} finally {
  if (Test-Path -LiteralPath $tmp) { Remove-Item -Force -LiteralPath $tmp -ErrorAction SilentlyContinue }
}
Write-Host "Mounted $target -> $resolvedConfig"
