# Delete every piece of PEBBLIN data on this laptop (spec 7): the database volume and the
# photo folder. It asks you to type WIPE first; anything else stops it with nothing deleted.
#
#   powershell -File scripts/wipe.ps1            # asks, then deletes
#   powershell -File scripts/wipe.ps1 -WhatIf    # asks, then only prints what it would run
#
# `docker compose down -v` removes the database container and its volume, which holds every
# account, profile, date and message, and the generated AI personas. It cannot be undone.
[CmdletBinding()]
param(
    # Print the commands instead of running them. Nothing is deleted.
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'

$Photos = 'C:\dev\pebblin-data\photos'
$Compose = Join-Path (Split-Path $PSScriptRoot -Parent) 'docker\compose.yml'

Write-Output 'This deletes the PEBBLIN database (its Docker volume) and every photo in'
Write-Output "$Photos. It cannot be undone."
$answer = Read-Host 'Type WIPE to delete everything'
# -cne: case-sensitive, and the whole answer must be WIPE, with nothing before or after.
if ($answer -cne 'WIPE') {
    Write-Output 'Nothing was deleted.'
    exit 1
}

if ($WhatIf) {
    Write-Output "What if: docker compose -f `"$Compose`" down -v"
    Write-Output "What if: delete everything inside $Photos"
    Write-Output 'Nothing was deleted (-WhatIf).'
    exit 0
}

docker compose -f $Compose down -v
if ($LASTEXITCODE -ne 0) { throw 'docker compose down -v failed. Is Docker Desktop running?' }

if (Test-Path -LiteralPath $Photos) {
    Get-ChildItem -LiteralPath $Photos -Force | Remove-Item -Recurse -Force
}
Write-Output 'The database volume and the photos are deleted.'
