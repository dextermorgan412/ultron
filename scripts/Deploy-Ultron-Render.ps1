# Push the current ULTRON branch to your own GitHub repo and open the Render
# Blueprint page. Render's free web service then runs ULTRON 24/7 in the cloud.
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\Deploy-Ultron-Render.ps1 `
#       -RepoUrl https://github.com/<you>/<repo>.git
param(
    [Parameter(Mandatory = $true)][string]$RepoUrl,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "git was not found on PATH."
}
$dirty = & git -C $repo status --porcelain
if ($dirty) {
    throw "Working tree has uncommitted changes. Commit them first, then re-run."
}

Write-Host "==> Pushing ULTRON to $RepoUrl (branch main)..." -ForegroundColor Cyan
& git -C $repo push $RepoUrl "HEAD:refs/heads/main"
if ($LASTEXITCODE -ne 0) {
    throw "git push failed. Make sure the repository exists, is empty, and you are signed in to GitHub (Git Credential Manager will prompt)."
}

$web = $RepoUrl
if ($web -match '^git@github\.com:(.+?)(\.git)?$') { $web = "https://github.com/" + $Matches[1] }
$web = $web -replace '\.git$', ''
$blueprint = "https://dashboard.render.com/blueprint/new?repo=$web"

$keysPath = Join-Path $env:USERPROFILE ".openjarvis\cloud-keys.env"
Write-Host ""
Write-Host "Next: sign in to Render with GitHub and click Apply on the Blueprint page." -ForegroundColor Green
Write-Host "Render will ask for these environment variables:" -ForegroundColor Green
Write-Host "  GROQ_API_KEY      -> copy from $keysPath"
Write-Host "  GEMINI_API_KEY    -> copy from $keysPath"
Write-Host "  ULTRON_PASSKEY    -> the public login passkey you want (min 8 characters)"
Write-Host "  (OPENJARVIS_API_KEY is generated automatically)"
Write-Host ""
Write-Host "Blueprint page: $blueprint" -ForegroundColor Cyan
if (-not $NoOpen) {
    try { Start-Process $blueprint } catch { Write-Host "Open the URL above manually." }
}
