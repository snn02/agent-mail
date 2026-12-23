#requires -Version 7.0
param([Parameter(Mandatory)][string]$Package)
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ('agent-mail-test-' + [guid]::NewGuid())
$bin = Join-Path $root 'client'
$user = Join-Path $root 'test user'
$skill = Join-Path $user '.agents/skills/agent-mail'
$install = Join-Path $bin 'install-skill.ps1'
try {
    [IO.Directory]::CreateDirectory($user) | Out-Null
    Expand-Archive -LiteralPath $Package -DestinationPath $bin
    & "$bin/agent-mail.cmd" --version
    if ($LASTEXITCODE -or (Test-Path $skill)) { throw 'CLI startup failed' }
    $first = & $install -UserRoot $user
    if (!$first.Installed -or $first.Links.Count -or (Test-Path "$user/.claude") -or
        (Test-Path "$user/.config")) { throw 'Unexpected default installation' }
    foreach ($file in 'SKILL.md','agents/openai.yaml') {
        $original = Get-FileHash -LiteralPath "$PSScriptRoot/../skills/agent-mail/$file"
        if ($original.Hash -ne (Get-FileHash -LiteralPath "$skill/$file").Hash) {
            throw "Skill mismatch: $file"
        }
    }
    $repeat = & $install -UserRoot $user -ClaudeCode -OpenCode
    if ($repeat.Installed -or $repeat.Links.Count -ne 2) { throw 'Repeat install failed' }
    foreach ($link in $repeat.Links) {
        $item = Get-Item -LiteralPath $link
        if ($item.LinkType -ne 'Junction' -or $item.Target -ne $skill) { throw 'Wrong junction' }
    }
    & $install -UserRoot $user -ClaudeCode -OpenCode | Out-Null
    Set-Content -LiteralPath "$skill/SKILL.md" -Value 'local edit'
    $refused = $false
    try { & $install -UserRoot $user | Out-Null } catch { $refused = $true }
    if (!$refused -or (Get-Content -LiteralPath "$skill/SKILL.md") -ne 'local edit') {
        throw 'Overwrote a local skill'
    }
    $other = Join-Path $root 'conflict'
    [IO.Directory]::CreateDirectory("$other/.claude/skills/agent-mail") | Out-Null
    $refused = $false
    try { & $install -UserRoot $other -ClaudeCode | Out-Null } catch { $refused = $true }
    if (!$refused -or (Test-Path "$other/.agents")) { throw 'Link conflict ignored' }
    Write-Output 'Optional skill installation, links, repeat and collision tests passed.'
} finally {
    $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    $actual = [IO.Path]::GetFullPath($root)
    if ((Split-Path -Parent $actual) -eq $temp -and
        (Split-Path -Leaf $actual) -match '^agent-mail-test-[0-9a-f-]{36}$' -and
        (Test-Path -LiteralPath $actual)) {
        # Unlink only our two junctions before recursive cleanup on Windows runners.
        foreach ($client in '.claude', '.config/opencode') {
            $junction = Join-Path $user "$client/skills/agent-mail"
            if (Test-Path -LiteralPath $junction) {
                $item = Get-Item -LiteralPath $junction
                if ($item.LinkType -ne 'Junction' -or $item.Target -ne $skill) {
                    throw 'Unexpected test link'
                }
                Remove-Item -LiteralPath $junction -Force
            }
        }
        [IO.Directory]::Delete($actual, $true)
    }
}
