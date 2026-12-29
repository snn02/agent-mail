param([ValidateNotNullOrEmpty()][string]$StableTag)
# Run in PowerShell 7 from a trusted checkout.
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($StableTag)) {throw 'Expected -StableTag from the previous release'}
Set-Location (Split-Path -Parent $PSScriptRoot)
if (!$IsWindows -or !$env:LOCALAPPDATA) {throw 'Expected Windows'}
$cache = 'build/python-embed.zip'
$expected = '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'
New-Item -ItemType Directory -Force -Path build,dist | Out-Null
if (!(Test-Path $cache)) {
    Invoke-WebRequest 'https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip' -OutFile $cache
}
if ((Get-FileHash $cache).Hash -ne $expected) {throw 'Unexpected CPython SHA-256'}
$stage = Join-Path (Resolve-Path build) ([guid]::NewGuid().ToString())
$runtime = Join-Path $stage runtime
Expand-Archive $cache $runtime
$python = Join-Path $runtime python.exe
$sign = Get-AuthenticodeSignature $python
if ($sign.Status -ne 'Valid' -or $sign.SignerCertificate.Subject -notlike 'CN=Python Software Foundation,*') {throw 'Invalid Python signature'}
New-Item -ItemType Directory "$runtime/agent_mail" | Out-Null
Copy-Item agent_mail/__init__.py,agent_mail/cli.py,agent_mail/credentials.py,agent_mail/delivery.py,agent_mail/history.py,agent_mail/drafts.py,agent_mail/operations.py,agent_mail/inbox.py,agent_mail/settings.py,agent_mail/attachments.py,agent_mail/setup_folders.py "$runtime/agent_mail"
New-Item -ItemType Directory "$stage/docs/user-guide" -Force | Out-Null
Copy-Item -LiteralPath "docs/user-guide/README.md" -Destination "$stage/docs/user-guide"
Copy-Item -LiteralPath "docs/user-guide/folders.md" -Destination "$stage/docs/user-guide"
Copy-Item -LiteralPath "docs/user-guide/profiles.md" -Destination "$stage/docs/user-guide"
Copy-Item -LiteralPath "docs/user-guide/scenarios.md" -Destination "$stage/docs/user-guide"
Copy-Item -LiteralPath "docs/user-guide/safety.md" -Destination "$stage/docs/user-guide"
New-Item -ItemType Directory "$stage/examples/profiles" -Force | Out-Null
Copy-Item -LiteralPath "examples/profiles/read-only.json" -Destination "$stage/examples/profiles"
Copy-Item -LiteralPath "examples/profiles/isolated-folder.json" -Destination "$stage/examples/profiles"
Copy-Item -LiteralPath "examples/profiles/reports.json" -Destination "$stage/examples/profiles"
Copy-Item -LiteralPath "examples/profiles/support.json" -Destination "$stage/examples/profiles"
Copy-Item -LiteralPath "examples/profiles/drafts-only.json" -Destination "$stage/examples/profiles"
Copy-Item -LiteralPath "examples/profiles/send-only.json" -Destination "$stage/examples/profiles"
New-Item -ItemType Directory "$stage/examples/requests" -Force | Out-Null
Copy-Item -LiteralPath "examples/requests/read-only.json" -Destination "$stage/examples/requests"
Copy-Item -LiteralPath "examples/requests/isolated-folder.json" -Destination "$stage/examples/requests"
Copy-Item -LiteralPath "examples/requests/reports.json" -Destination "$stage/examples/requests"
Copy-Item -LiteralPath "examples/requests/support.json" -Destination "$stage/examples/requests"
Copy-Item -LiteralPath "examples/requests/drafts-only.json" -Destination "$stage/examples/requests"
Copy-Item main.py $runtime
Copy-Item tools/agent-mail.cmd,README.md,CLI.md,install-skill.ps1 $stage
New-Item -ItemType Directory "$stage/skills/agent-mail/agents" -Force | Out-Null
Copy-Item skills/agent-mail/SKILL.md "$stage/skills/agent-mail"
Copy-Item skills/agent-mail/agents/openai.yaml "$stage/skills/agent-mail/agents"
New-Item -ItemType Directory "$stage/examples" -Force | Out-Null
Copy-Item examples/account.json,examples/draft.json,examples/draft-files.json,examples/read.json "$stage/examples"
& $python -I -B -m unittest discover -s tests -v
if ($LASTEXITCODE) {throw 'Tests failed'}
& "$stage/agent-mail.cmd" --version
if ($LASTEXITCODE) {throw 'Startup failed'}
& "$stage/agent-mail.cmd" read --help
if ($LASTEXITCODE) {throw 'Help failed'}
$filename = 'agent-mail-windows-x64.zip'
[IO.Compression.ZipFile]::CreateFromDirectory($stage, "$stage.zip")
& $python -I -B "$PSScriptRoot/verify_package.py" "$stage.zip" $cache --pwsh "$PSHOME/pwsh.exe" "--stable=$StableTag"
if ($LASTEXITCODE) {throw 'Package verification failed'}
& "$PSScriptRoot/test-skill.ps1" -Package "$stage.zip"
Move-Item -Force -LiteralPath "$stage.zip" -Destination "dist/$filename"
$hash = (Get-FileHash "dist/$filename" -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $filename" | Set-Content -Encoding ascii dist/SHA256SUMS.txt


Write-Output "SHA-256 $hash  $filename"
