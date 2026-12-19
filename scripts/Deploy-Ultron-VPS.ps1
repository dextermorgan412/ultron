# Deploy ULTRON to any always-on Ubuntu VPS (e.g. Oracle Cloud Always Free).
# Run from Windows PowerShell 5+:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\Deploy-Ultron-VPS.ps1 `
#       -SshHost <ip-or-host> -User ubuntu -KeyPath C:\path\key.key -Funnel
param(
    [Parameter(Mandatory = $true)][string]$SshHost,
    [string]$User = "ubuntu",
    [string]$KeyPath = "",
    [int]$SshPort = 22,
    [int]$HttpPort = 8000,
    [string]$Passkey = "",
    [switch]$Funnel,
    [switch]$SkipKeys
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$cloudDir = Join-Path $repo "deploy\cloud"

foreach ($tool in "git", "ssh", "scp") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Required tool '$tool' was not found on PATH."
    }
}
if ($KeyPath -and -not (Test-Path -LiteralPath $KeyPath)) {
    throw "SSH key not found: $KeyPath"
}
if (-not (Test-Path (Join-Path $cloudDir "install.sh"))) {
    throw "deploy/cloud/install.sh is missing. Run this script from the ULTRON repository."
}

# Only committed changes are bundled (git archive), so refuse a dirty tree.
$dirty = & git -C $repo status --porcelain
if ($dirty) {
    throw "Working tree has uncommitted changes. Commit them first, then re-run this script."
}

$sshArgs = @("-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15", "-p", "$SshPort")
$scpArgs = @("-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=15", "-P", "$SshPort")
if ($KeyPath) {
    $sshArgs += @("-i", $KeyPath)
    $scpArgs += @("-i", $KeyPath)
}
$target = "$User@$SshHost"

function Read-EnvFile([string]$Path) {
    $map = [ordered]@{}
    if (-not (Test-Path -LiteralPath $Path)) { return $map }
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        if ($trimmed -match '^export\s+(.+)$') { $trimmed = $Matches[1] }
        $idx = $trimmed.IndexOf("=")
        if ($idx -lt 1) { continue }
        $name = $trimmed.Substring(0, $idx).Trim()
        $value = $trimmed.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if ($name -match '^[A-Z][A-Z0-9_]*$' -and $value) { $map[$name] = $value }
    }
    return $map
}

Write-Host "==> Bundling repository..." -ForegroundColor Cyan
$work = Join-Path $env:TEMP ("ultron-deploy-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $work | Out-Null
$bundle = Join-Path $work "ultron-bundle.tar.gz"
& git -C $repo archive --format=tar.gz -o $bundle HEAD
if ($LASTEXITCODE -ne 0) { throw "git archive failed." }

# .env for the VPS: provider keys from local cloud-keys.env + generated API key.
$keysEnv = Join-Path $env:USERPROFILE ".openjarvis\cloud-keys.env"
$local = Read-EnvFile $keysEnv
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("ULTRON_PORT=$HttpPort")
$lines.Add("ULTRON_BIND=127.0.0.1")
if (-not $SkipKeys) {
    if ($local.Count -eq 0) {
        Write-Warning "No keys found at $keysEnv; edit /opt/ultron/deploy/cloud/.env on the server."
    }
    foreach ($name in $local.Keys) {
        if ($name -match '_API_KEY$') { $lines.Add("$name=$($local[$name])") }
    }
}
if ($Passkey) {
    # Plain passkey is hashed on first boot by the container and never stored.
    $lines.Add("ULTRON_PASSKEY=$Passkey")
}
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$raw = New-Object byte[] 32
$rng.GetBytes($raw)
$apiKey = "oj_sk_" + ([Convert]::ToBase64String($raw).Replace('+', '-').Replace('/', '_').TrimEnd('='))
$lines.Add("OPENJARVIS_API_KEY=$apiKey")
$envFile = Join-Path $work "ultron.env"
[System.IO.File]::WriteAllText($envFile, ($lines -join "`n") + "`n", (New-Object System.Text.UTF8Encoding($false)))

# Existing passkey hash (if any) so the server keeps the same login.
$passkeyFile = Join-Path $env:USERPROFILE ".openjarvis\passkey.json"
$uploadPasskey = (-not $Passkey) -and (Test-Path -LiteralPath $passkeyFile)

Write-Host "==> Preparing remote host..." -ForegroundColor Cyan
& ssh @sshArgs $target "mkdir -p /opt/ultron"
if ($LASTEXITCODE -ne 0) { throw "SSH connection to $target failed." }

Write-Host "==> Uploading bundle..." -ForegroundColor Cyan
& scp @scpArgs $bundle "${target}:/tmp/ultron-bundle.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "Uploading the bundle failed." }
& scp @scpArgs $envFile "${target}:/tmp/ultron.env"
if ($LASTEXITCODE -ne 0) { throw "Uploading .env failed." }
if ($uploadPasskey) {
    & scp @scpArgs $passkeyFile "${target}:/tmp/ultron-passkey.json"
    if ($LASTEXITCODE -ne 0) { throw "Uploading passkey.json failed." }
}

$passkeyMv = if ($uploadPasskey) {
    "if [ -f /tmp/ultron-passkey.json ]; then mv /tmp/ultron-passkey.json /opt/ultron/deploy/cloud/state/passkey.json; chown 10001:10001 /opt/ultron/deploy/cloud/state/passkey.json; fi"
} else { "true" }

$remoteScript = @"
set -euo pipefail
sudo mkdir -p /opt/ultron /opt/ultron/deploy/cloud/state
sudo tar xzf /tmp/ultron-bundle.tar.gz -C /opt/ultron
sudo mv /tmp/ultron.env /opt/ultron/deploy/cloud/.env
sudo chmod 600 /opt/ultron/deploy/cloud/.env
$passkeyMv
sudo chown -R 10001:10001 /opt/ultron/deploy/cloud/state
rm -f /tmp/ultron-bundle.tar.gz
sudo bash /opt/ultron/deploy/cloud/install.sh
"@

Write-Host "==> Installing Docker and starting ULTRON (first build takes several minutes)..." -ForegroundColor Cyan
$remoteScript | & ssh @sshArgs $target "bash -s"
if ($LASTEXITCODE -ne 0) { throw "Remote install failed. Check the output above." }

if ($Funnel) {
    Write-Host "==> Installing Tailscale and enabling Funnel..." -ForegroundColor Cyan
    & ssh @sshArgs $target "command -v tailscale >/dev/null 2>&1 || (curl -fsSL https://tailscale.com/install.sh | sudo sh)"
    if ($LASTEXITCODE -ne 0) { throw "Tailscale install failed." }
    Write-Host "If a login URL appears below, open it once in any browser to authorize this server." -ForegroundColor Yellow
    & ssh -t @sshArgs $target "sudo tailscale up --hostname=ultron-cloud --accept-routes=false"
    if ($LASTEXITCODE -ne 0) { throw "tailscale up failed." }
    & ssh @sshArgs $target "sudo tailscale funnel --bg $HttpPort && sudo tailscale funnel status"
    if ($LASTEXITCODE -ne 0) { throw "Enabling the Tailscale Funnel failed." }
}

Write-Host "==> Verifying local health..." -ForegroundColor Cyan
& ssh @sshArgs $target "curl -fsS http://127.0.0.1:$HttpPort/health && echo ''"
if ($LASTEXITCODE -ne 0) { throw "Health check failed. Run 'sudo docker logs ultron' on the server." }

if ($Funnel) {
    Write-Host ""
    Write-Host "ULTRON is live. Open the https://*.ts.net URL printed by 'tailscale funnel status' above" -ForegroundColor Green
    Write-Host "from any device and log in with your passkey." -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "ULTRON is running on the server at 127.0.0.1:$HttpPort." -ForegroundColor Green
    Write-Host "Re-run with -Funnel for a public HTTPS URL, or tunnel: ssh -L ${HttpPort}:127.0.0.1:${HttpPort} $target" -ForegroundColor Green
}
