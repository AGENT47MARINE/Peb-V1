# Start the database, apply migrations, then run the API (port 8000) and the worker.
# Ctrl+C stops both. The database container is left running.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

docker compose -f docker/compose.yml up -d --wait db
if ($LASTEXITCODE -ne 0) { throw 'The database did not start. Is Docker Desktop running?' }

uv run python -m pebblin_api.main --migrate-only
if ($LASTEXITCODE -ne 0) { throw 'Migrations failed.' }

$worker = Start-Process uv -ArgumentList 'run', 'python', '-m', 'pebblin_worker.main' -NoNewWindow -PassThru
try {
    uv run python -m pebblin_api.main --host 0.0.0.0 --port 8000
}
finally {
    # /T: uv runs Python as a child process, which has to stop too.
    if (-not $worker.HasExited) { taskkill /T /F /PID $worker.Id | Out-Null }
}
