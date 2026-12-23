# Run in PowerShell 7 from a trusted checkout.
$ErrorActionPreference = 'Stop'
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
Copy-Item agent_mail/__init__.py,agent_mail/cli.py,agent_mail/credentials.py,agent_mail/delivery.py,agent_mail/inbox.py,agent_mail/settings.py "$runtime/agent_mail"
Copy-Item main.py $runtime
Copy-Item tools/agent-mail.cmd,README.md,install-skill.ps1 $stage
New-Item -ItemType Directory "$stage/skills/agent-mail/agents" -Force | Out-Null
Copy-Item skills/agent-mail/SKILL.md "$stage/skills/agent-mail"
Copy-Item skills/agent-mail/agents/openai.yaml "$stage/skills/agent-mail/agents"
New-Item -ItemType Directory "$stage/examples" | Out-Null
Copy-Item examples/account.json,examples/draft.json,examples/read.json "$stage/examples"
& $python -I -B -m unittest discover -s tests -v
if ($LASTEXITCODE) {throw 'Tests failed'}
& "$stage/agent-mail.cmd" --version
if ($LASTEXITCODE) {throw 'Startup failed'}
& "$stage/agent-mail.cmd" read --help
if ($LASTEXITCODE) {throw 'Help failed'}
$filename = 'agent-mail-windows-x64.zip'
[IO.Compression.ZipFile]::CreateFromDirectory($stage, "$PWD/dist/$filename.tmp.zip")
$previous = 'build/agent-mail-v1.1.0.zip'
if (!(Test-Path -LiteralPath $previous)) {
    Invoke-WebRequest 'https://github.com/snn02/agent-mail/releases/download/v1.1.0/agent-mail-windows-x64.zip' -OutFile $previous
}
if ((Get-FileHash $previous).Hash -ne 'e7457c6076284b9454ff26861e26c5b8d99245ee8e345cc5c333a800c098c177') {
    throw 'Unexpected v1.1.0 SHA-256'
}
& $python -I -B "$PSScriptRoot/verify_package.py" "$PWD/dist/$filename.tmp.zip" $cache $previous
if ($LASTEXITCODE) {throw 'Package verification failed'}
& "$PSScriptRoot/test-skill.ps1" -Package "$PWD/dist/$filename.tmp.zip"
Move-Item -Force -LiteralPath "dist/$filename.tmp.zip" -Destination "dist/$filename"
$hash = (Get-FileHash "dist/$filename" -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $filename" | Set-Content -Encoding ascii dist/SHA256SUMS.txt


Write-Output "SHA-256 $hash  $filename"
