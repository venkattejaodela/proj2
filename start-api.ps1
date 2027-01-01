param([switch]$Live)
$ErrorActionPreference = 'Stop'
$oldToken = $env:REVIEW_API_TOKEN
$oldKey = $env:GEMINI_API_KEY
Push-Location $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { throw 'Run uv sync --locked --extra api --extra test first.' }
    $env:REVIEW_API_TOKEN = & $python -c 'import secrets; print(secrets.token_urlsafe(32))'
    if ($LASTEXITCODE) { throw 'Token generation failed.' }
    if ($Live) {
        $secret = Read-Host 'Gemini API key from a project with billing disabled' -AsSecureString
        try {
            $env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', $secret).Password
        } finally {
            $secret.Dispose()
        }
        if (!$env:GEMINI_API_KEY) { throw 'Missing Gemini key.' }
    } else {
        Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
        Write-Host 'Dashboard preview and history only. Use -Live to enable Gemini reviews.'
    }
    Write-Host 'Open http://127.0.0.1:8000/ for the dashboard.'
    if (!$env:SUPABASE_URL) {
        Write-Host 'Keep this temporary login token private.'
        Write-Host $env:REVIEW_API_TOKEN
    }
    & $python -m uvicorn reviewer.api:app --host 127.0.0.1 --port 8000
} finally {
    $env:REVIEW_API_TOKEN = $oldToken
    $env:GEMINI_API_KEY = $oldKey
    Pop-Location
}
