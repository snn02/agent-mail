#requires -Version 7.0
[CmdletBinding()]
param(
    [switch]$ClaudeCode,
    [switch]$OpenCode,
    [string]$UserRoot = $HOME
)
$ErrorActionPreference = 'Stop'
if (!$IsWindows) { throw 'Windows is required.' }
$UserRoot = (Get-Item -LiteralPath $UserRoot).FullName
$source = Join-Path $PSScriptRoot 'skills/agent-mail'
$target = Join-Path $UserRoot '.agents/skills/agent-mail'
$files = @('SKILL.md', 'agents/openai.yaml')
$links = @()
if ($ClaudeCode) { $links += Join-Path $UserRoot '.claude/skills/agent-mail' }
if ($OpenCode) { $links += Join-Path $UserRoot '.config/opencode/skills/agent-mail' }

# Check every requested destination before writing. Never merge with a different skill.
foreach ($link in $links) {
    $item = Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.LinkType -ne 'Junction' -or $item.Target -ne $target)) {
        throw "Destination already in use: $link"
    }
}
$existing = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
if ($existing -and (!$existing.PSIsContainer -or $existing.LinkType)) {
    throw "Expected a regular directory: $target"
}
foreach ($name in $files) {
    $file = Get-Item -LiteralPath (Join-Path $source $name)
    if ($file.LinkType -or $file.PSIsContainer) { throw "Invalid source: $name" }
    if ($existing) {
        $copy = Get-Item -LiteralPath (Join-Path $target $name)
        if ($copy.LinkType -or (Get-FileHash -LiteralPath $copy.FullName).Hash -ne
            (Get-FileHash -LiteralPath $file.FullName).Hash) {
            throw "Existing skill differs. Back it up outside skills before installing: $target"
        }
    }
}
if (!$existing) {
    $parent = Split-Path -Parent $target
    $stage = Join-Path $parent ('.agent-mail-' + [guid]::NewGuid())
    [IO.Directory]::CreateDirectory((Join-Path $stage 'agents')) | Out-Null
    foreach ($name in $files) {
        [IO.File]::Copy((Join-Path $source $name), (Join-Path $stage $name))
    }
    [IO.Directory]::Move($stage, $target)
}
foreach ($link in $links) {
    if (!(Test-Path -LiteralPath $link)) {
        [IO.Directory]::CreateDirectory((Split-Path -Parent $link)) | Out-Null
        New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    }
}
[pscustomobject]@{ Skill = $target; Installed = !$existing; Links = $links }
