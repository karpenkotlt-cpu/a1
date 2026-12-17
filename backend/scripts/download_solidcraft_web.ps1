param([string]$Version)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Сборки, контрольная сумма которых закреплена в проекте. Для остальных версий сумма
# берётся из SHA256SUMS.txt того же релиза, поэтому -Version принимает любой выпуск.
$pinned = @{ '0.51.2' = '2e439f963afdbd138f4df10a01f674ef921963ceae7811549efee9855109744b' }
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$vendor = Join-Path $root 'backend\vendor'
$public = Join-Path $root 'frontend\public\cad-editor'
$release = 'https://github.com/tangency-labs/solidcraft/releases/download'

function Get-CliVersion {
    $configured = $null
    $envFile = Join-Path $root 'backend\.env'
    if (Test-Path -LiteralPath $envFile) {
        $line = Select-String -LiteralPath $envFile -Pattern '^APP_SOLIDCRAFT_CLI_BIN\s*=\s*(.+)$' | Select-Object -First 1
        if ($line) { $configured = $line.Matches[0].Groups[1].Value.Trim().Trim('"') }
    }
    $candidates = @(
        $configured,
        (Get-Command 'solidcraft-cli' -ErrorAction SilentlyContinue).Source,
        (Join-Path $env:ProgramFiles 'SolidCraft\solidcraft-cli.exe')
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            $reply = & $candidate --version 2>$null
            if ($LASTEXITCODE -eq 0 -and "$reply" -match 'solidcraft-cli\s+(\S+)') { return $Matches[1] }
        }
    }
    return $null
}

# Без -Version ставится сборка под установленный SolidCraft CLI: редактор той же версии
# читает документы, которые сохраняет CLI. Иначе берётся базовая версия из cad-editor.json.
$cliVersion = Get-CliVersion
$bundled = (Get-Content -LiteralPath (Join-Path $root 'frontend\cad-editor.json') -Raw | ConvertFrom-Json).version
if (-not $Version) { $Version = $cliVersion }
if (-not $Version) { $Version = $bundled }
if ($Version -notmatch '^\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?$') { throw "Unexpected SolidCraft version: '$Version'." }

$name = "solidcraft-web-$Version"
$archive = Join-Path $vendor "$name.zip"
$destination = Join-Path $public $name
$installed = Join-Path $destination '.installed'
$index = Join-Path $destination 'index.html'

$sha256 = $pinned[$Version]
if (-not $sha256) {
    $sums = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 -Uri "$release/v$Version/SHA256SUMS.txt").Content
    if ($sums -is [byte[]]) { $sums = [Text.Encoding]::UTF8.GetString($sums) }
    $line = @($sums -split "`n" | Where-Object { $_ -match "\s\*?$([regex]::Escape("$name.zip"))\s*$" })
    if ($line.Count -ne 1) { throw "$name.zip is not listed in SHA256SUMS.txt of v$Version." }
    $sha256 = ($line[0].Trim() -split '\s+')[0].ToLowerInvariant()
}

if (-not ((Test-Path -LiteralPath $installed -PathType Leaf) -and (Test-Path -LiteralPath $index -PathType Leaf))) {
    New-Item -ItemType Directory -Force -Path $vendor, $public | Out-Null
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        $partial = "$archive.tmp"
        try {
            $url = "$release/v$Version/$name.zip"
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 180 -Uri $url -OutFile $partial
            if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $sha256) {
                throw 'Unexpected SHA-256 for SolidCraft Web'
            }
            Move-Item -LiteralPath $partial -Destination $archive
        } finally {
            if (Test-Path -LiteralPath $partial -PathType Leaf) {
                Remove-Item -LiteralPath $partial
            }
        }
    }

    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha256) {
        throw "Archive checksum mismatch: $archive"
    }
    Expand-Archive -LiteralPath $archive -DestinationPath $public -Force
    Set-Content -LiteralPath $installed -Value $sha256 -Encoding Ascii
}

$original = [IO.File]::ReadAllText($index)
$startup = [regex]::Match($original, '(?s)<script type="module">.*?</script>')
$links = [regex]::Matches($original, '<link rel="(?:stylesheet|preload|modulepreload)"[^>]*>')
if (-not $startup.Success -or $links.Count -eq 0) {
    throw 'The editor bundle is missing its startup script or asset links'
}

# Use a separate entry point so the original index keeps its release checksum.
$assets = @($links | ForEach-Object Value) + $startup.Value
$template = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'editor.html'))
$editor = $template.Replace('<!-- EDITOR_ASSETS -->', ($assets -join [Environment]::NewLine))
[IO.File]::WriteAllText((Join-Path $destination 'editor.html'), $editor)

# The embedded editor uses HTTP caching, so retire the old standalone worker
# at its original URL. The bundle's dev mode releases its own cached builds.
$workerPath = Join-Path $destination 'sw.js'
$worker = [IO.File]::ReadAllText($workerPath)
$retired = $worker -replace '(?m)^(/\* @build \*/ const VERSION =) "[^"]+"', '$1 "dev"'
if ($retired -ne $worker) {
    [IO.File]::WriteAllText($workerPath, $retired)
}

Write-Output "SolidCraft Web $Version is installed in $destination"
if ($cliVersion -and $cliVersion -ne $Version) {
    Write-Output "Installed SolidCraft CLI is ${cliVersion}: its models open in the editor of the same version (-Version $cliVersion)."
}

# Список установленных сборок читает конструктор (frontend/src/lib/cad-editor.ts):
# базовая версия первая, за ней остальные по убыванию.
$found = @(Get-ChildItem -LiteralPath $public -Directory | Where-Object {
    Test-Path -LiteralPath (Join-Path $_.FullName 'editor.html') -PathType Leaf
} | ForEach-Object { $_.Name -replace '^solidcraft-web-', '' })
$ordered = @($bundled | Where-Object { $found -contains $_ }) + @($found | Where-Object { $_ -ne $bundled } | Sort-Object { [version]($_ -replace '([-+].*)$', '') } -Descending)
$json = '{ "installed": [' + (($ordered | ForEach-Object { '"' + $_ + '"' }) -join ', ') + '] }'
[IO.File]::WriteAllText((Join-Path $public 'editors.json'), $json, (New-Object Text.UTF8Encoding $false))
