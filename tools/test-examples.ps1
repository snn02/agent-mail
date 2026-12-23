# Only this reviewed script runs. README content is never evaluated.
$ErrorActionPreference = 'Stop'
if ($env:LOCALAPPDATA -ne $PWD.Path -or (Test-Path .\agent-mail)) {throw 'Expected isolated user folder'}
$env:PATH = "$PWD;$env:SystemRoot\System32"
Set-Content -LiteralPath 'agent-mail.cmd' -Encoding ascii -Value '@exit /b 99'
# BEGIN EXAMPLE
if ((Get-FileHash .\agent-mail-windows-x64.zip).Hash -ne (Get-Content .\SHA256SUMS.txt).Split(' ')[0]) { throw 'Проверьте архив' }
$dir = "$env:LOCALAPPDATA\agent-mail"
Expand-Archive .\agent-mail-windows-x64.zip "$dir\bin"
New-Item -ItemType Directory -Force "$dir\accounts"
if (!(Test-Path "$dir\accounts\work.json")) {
    Copy-Item "$dir\bin\examples\account.json" "$dir\accounts\work.json"
}
$mail = "$dir\bin\agent-mail.cmd"
& $mail --version
# END EXAMPLE
if ($LASTEXITCODE -ne 0) {throw 'Version failed'}
$profilePath = "$dir\accounts\work.json"
$original = (Get-FileHash "$dir\bin\examples\account.json").Hash
if ((Get-FileHash $profilePath).Hash -ne $original) {throw 'Profile differs'}
$rights = & {
# BEGIN EXAMPLE
$mail = Join-Path $env:LOCALAPPDATA 'agent-mail\bin\agent-mail.cmd'
& $mail doctor --account work --history
# END EXAMPLE
}
if ($LASTEXITCODE -ne 0 -or ($rights | ConvertFrom-Json).history -ne $false) {throw 'Doctor failed'}
Copy-Item "$dir\bin\examples\draft.json" .\draft.local.json
$draft = & {
# BEGIN EXAMPLE
& $mail send --account work --draft .\draft.local.json
# END EXAMPLE
}
if ($LASTEXITCODE -ne 0 -or ($draft | ConvertFrom-Json).sent -ne $false) {throw 'Preview failed'}
if ((Get-FileHash $profilePath).Hash -ne $original -or (Get-ChildItem $dir -Filter *.sqlite3)) {throw 'Local examples changed state'}
