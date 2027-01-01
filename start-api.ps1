param([switch]$Live, [switch]$Supabase)
$ErrorActionPreference = 'Stop'
$oldToken = $env:REVIEW_API_TOKEN
$oldKey = $env:GEMINI_API_KEY
$oldUrl = $env:SUPABASE_URL
$oldPublishable = $env:SUPABASE_PUBLISHABLE_KEY
$oldOwner = $env:SUPABASE_OWNER_ID
Push-Location $PSScriptRoot
try {
    if ($Supabase) {
        $env:SUPABASE_URL = (Read-Host 'Supabase project URL (https://...supabase.co)').Trim()
        $env:SUPABASE_PUBLISHABLE_KEY = (Read-Host 'Publishable key (sb_publishable_ only)').Trim()
        $env:SUPABASE_OWNER_ID = (Read-Host 'User UUID from Authentication > Users').Trim()
        if (!$env:SUPABASE_URL -or !$env:SUPABASE_PUBLISHABLE_KEY -or !$env:SUPABASE_OWNER_ID) {
            throw 'All three Supabase values are required.'
        }
    }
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
    $env:SUPABASE_URL = $oldUrl
    $env:SUPABASE_PUBLISHABLE_KEY = $oldPublishable
    $env:SUPABASE_OWNER_ID = $oldOwner
    Pop-Location
}
