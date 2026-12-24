# Start the database, apply migrations, then run the API (port 8000) and the worker.
# Ctrl+C stops both. The database container is left running.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)

# Models load from the snapshots on disk, never from the Hugging Face Hub: the owner fetches
# them with scripts/fetch_models.py. The API and the worker set the same defaults themselves.
$dataDir = $env:PEBBLIN_DATA_DIR
if (-not $dataDir -and (Test-Path .env)) {
    $line = Select-String -Path .env -Pattern '^PEBBLIN_DATA_DIR=(.+)$' | Select-Object -First 1
    if ($line) { $dataDir = $line.Matches[0].Groups[1].Value.Trim() }
}
if (-not $dataDir) { $dataDir = 'C:/dev/pebblin-data' }
if (-not $env:HF_HOME) { $env:HF_HOME = "$dataDir/models" }
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'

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
