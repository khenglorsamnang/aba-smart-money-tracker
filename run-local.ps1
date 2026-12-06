$ErrorActionPreference = "Stop"

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example. Add your MongoDB URI and Telegram bot token if needed."
} else {
    Write-Host "Using existing .env without changing it."
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating Python virtual environment..."
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create .venv. Install Python and try again."
    }
}

$python = (Resolve-Path ".venv\Scripts\python.exe").Path
& $python -c "import fastapi, motor, pydantic_settings, telegram" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing backend dependencies..."
    & $python -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw "Dependency installation failed."
    }
}

# Local development uses polling and never requires a public webhook URL.
$env:TELEGRAM_WEBHOOK_ENABLED = "false"
Write-Host "Starting API at http://127.0.0.1:8081 (Ctrl+C to stop)."
& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8081 --reload
