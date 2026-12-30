# Sova on Windows. Use Docker Desktop with Linux containers.
# Requires Windows PowerShell 5.1 or PowerShell 7. No elevation or WSL shell.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('start','open','status','stop','doctor','backup','restore','update','rollback','uninstall')]
    [string] $Action = 'start',
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?\z')]
    [string] $ImageVersion = '0.1.0',
    [string] $LocalImage,
    [string] $Archive,
    [string] $RecoveryKey
)

& {
    $ErrorActionPreference = 'Stop'
    $version = $ImageVersion
    $windowsHost = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
    $project = if ($env:SOVA_INSTANCE) { $env:SOVA_INSTANCE } else { 'sova' }
    if ($project -cnotmatch '^sova(-[a-z0-9][a-z0-9-]{0,30})?\z') {
        throw 'Use sova or sova-<name> for SOVA_INSTANCE.'
    }
    $root = Join-Path $HOME ".$project-docker"
    $docker = (Get-Command docker -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $state = @{ Image = ''; Config = ''; Helper = ''; Locked = $false }
    $stage = Join-Path $root ('.stage.' + [guid]::NewGuid().ToString('N'))
    $lock = Join-Path $root '.operation'
    $saved = @{}
    $portsFile = Join-Path $root 'ports.env'

    function Invoke-SovaDocker {
        & $docker @args
        if ($LASTEXITCODE -ne 0) { throw "Docker $($args[0]) failed (exit $LASTEXITCODE)." }
    }
    function Invoke-SovaCompose {
        Invoke-SovaDocker compose --env-file $portsFile -p $project -f $state.Config @args
    }
    function New-SovaPrivateFolder([string] $Folder) {
        if (-not (Test-Path -LiteralPath $Folder)) {
            New-Item -ItemType Directory -Path $Folder -Force | Out-Null
        }
        $item = Get-Item -Force -LiteralPath $Folder
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Sova needs a private directory, not a link.'
        }
        if ($windowsHost) {
            $owner = [Security.Principal.WindowsIdentity]::GetCurrent().User
            $acl = Get-Acl -LiteralPath $Folder
            if ($acl.GetOwner([Security.Principal.SecurityIdentifier]) -ne $owner) {
                throw 'Choose a personal folder owned by your Windows user.'
            }
            $acl.SetAccessRuleProtection($true, $false)
            $rule = [Security.AccessControl.FileSystemAccessRule]::new(
                $owner, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
            $acl.SetAccessRule($rule)
            Set-Acl -LiteralPath $Folder -AclObject $acl
        } else {
            & chmod 700 $Folder
            if ($LASTEXITCODE -ne 0) { throw 'Cannot restrict the Sova directory.' }
        }
    }
    function Set-SovaState([string] $Name, [string] $Value) {
        $path = Join-Path $root $Name
        $tmp = Join-Path $stage 'state'
        [IO.File]::WriteAllText($tmp, $Value + [Environment]::NewLine, [Text.Encoding]::ASCII)
        if ([IO.File]::Exists($path)) { [IO.File]::Replace($tmp, $path, (Join-Path $stage ($Name + ".old"))) }
        else { [IO.File]::Move($tmp,$path) }
    }
    function Get-SovaId([string] $Name) {
        $value = [IO.File]::ReadAllText((Join-Path $root $Name)).Trim()
        if ($value -cnotmatch '^sha256:[0-9a-f]{64}\z') { throw 'Invalid stored image ID.' }
        return $value
    }
    function Select-SovaImage([string] $Id) {
        $hash = $Id.Substring(7)
        $env:SOVA_IMAGE = "sova-local:$hash"
        $state.Config = Join-Path (Join-Path $root $hash) 'compose.yaml'
        $state.Image = $Id
        if (-not (Test-Path -LiteralPath $state.Config -PathType Leaf)) { throw 'Missing Compose configuration.' }
        $actual = & $docker image inspect --format '{{.Id}}' $env:SOVA_IMAGE 2>$null
        if ($LASTEXITCODE -ne 0 -or $actual -ne $Id) {
            $available = & $docker image inspect --format '{{.Id}}' $Id 2>$null
            if ($LASTEXITCODE -ne 0 -or $available -ne $Id) { throw 'Local image unavailable. Restore the matching image first.' }
            Invoke-SovaDocker image tag $Id $env:SOVA_IMAGE
        }
    }
    function Get-SovaImage {
        $ref = $LocalImage
        if (-not $ref) {
            $ref = "ghcr.io/stixhub/sova:$version"
            Invoke-SovaDocker pull $ref | Out-Host
        }
        if ($ref.StartsWith('-')) { throw 'Invalid local image.' }
        $image = @(Invoke-SovaDocker image inspect $ref | ConvertFrom-Json)[0]
        if ($image.Id -cnotmatch '^sha256:[0-9a-f]{64}\z' -or $image.Os -ne 'linux' -or
            $image.Architecture -ne $arch -or $image.Config.Labels.'am.sova.storage' -ne '1' -or
            (-not $LocalImage -and $image.Config.Labels.'org.opencontainers.image.version' -ne $version)) {
            throw 'Image architecture, version or archive format does not match.'
        }
        $hash = $image.Id.Substring(7)
        $bundle = Join-Path $root $hash
        if (-not (Test-Path -LiteralPath $bundle -PathType Container)) {
            $files = Join-Path $stage 'files'
            New-Item -ItemType Directory -Path $files | Out-Null
            $state.Helper = Invoke-SovaDocker create --network none --pull=never $image.Id
            Invoke-SovaDocker cp "$($state.Helper):/opt/sova/." $files
            Invoke-SovaDocker rm -v $state.Helper | Out-Null
            $state.Helper = ''
            foreach ($part in 'compose.yaml','install.sh','install.ps1') {
                $item = Get-Item -LiteralPath (Join-Path $files $part)
                if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    throw 'Invalid image files.'
                }
            }
            [IO.Directory]::Move($files, $bundle)
        }
        Invoke-SovaDocker image tag $image.Id "sova-local:$hash"
        Select-SovaImage $image.Id
        Invoke-SovaCompose config -q
    }
    function Start-SovaStack {
        Invoke-SovaCompose up -d --pull never --no-build --wait --wait-timeout 90 setup reader web jobs
        Invoke-SovaCompose up -d --pull never --no-build writer bot
    }
    function Open-SovaPage {
        $cid = Invoke-SovaCompose ps --status running -q setup
        if (-not $cid) { throw 'Start Sova first.' }
        $temporaryPage = Join-Path $stage 'Sova.html'
        $page = Join-Path $root 'Sova.html'
        Invoke-SovaDocker cp "$($cid):/launch/Sova.html" $temporaryPage
        Move-Item -LiteralPath $temporaryPage -Destination $page -Force
        Write-Host "Private sign-in file: $page"
        Write-Host ('To open again: & "' + (Join-Path $root 'sova.ps1') + '" open')
        if ($env:SOVA_NO_OPEN -ne '1') { Start-Process -FilePath $page }
    }
    function Save-SovaBackup([string] $Mode) {
        $name = $project + '-export-' + [guid]::NewGuid().ToString('N')
        try {
            $result = Invoke-SovaCompose run -T --pull never --no-deps --name $name tools $Mode
        } catch {
            $failedProject = & $docker inspect --format '{{json .Config.Labels}}' $name 2>$null
            if ($LASTEXITCODE -eq 0 -and ($failedProject | ConvertFrom-Json).'com.docker.compose.project' -eq $project) {
                $state.Helper = $name
            }
            throw
        }
        $state.Helper = $name
        if ($result -ne 'empty') {
            if ($result -cnotmatch '^sova-[0-9]{8}-[0-9]{6}Z-[a-f0-9]{8}\.age\z') { throw 'Unexpected backup name.' }
            $copies = Join-Path $root 'copies'
            $keys = Join-Path (Join-Path $HOME '.sova-recovery') $project
            New-SovaPrivateFolder $copies
            New-SovaPrivateFolder $keys
            $copy = Join-Path $copies $result
            $key = Join-Path $keys ($result + '.key')
            Invoke-SovaDocker cp "$($name):/copies/$result" $copy
            Invoke-SovaDocker cp "$($name):/recovery/owner.agekey" $key
            Write-Host "Backup: $copy"
            Write-Host "Keep the key separately: $key"
        }
        Invoke-SovaDocker rm -v $name | Out-Null
        $state.Helper = ''
    }
    function Restore-SovaArchive {
        if (-not $Archive -or -not $RecoveryKey) { throw 'Supply -Archive and -RecoveryKey.' }
        $staging = Join-Path $stage 'input'
        New-Item -ItemType Directory -Path $staging | Out-Null
        foreach ($src in $Archive,$RecoveryKey) {
            $item = Get-Item -LiteralPath $src
            if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Select regular backup and key files.'
            }
        }
        Copy-Item -LiteralPath $Archive -Destination (Join-Path $staging 'archive.age')
        Copy-Item -LiteralPath $RecoveryKey -Destination (Join-Path $staging 'key')
        if (-not $windowsHost) {
            & chmod 755 $staging
            & chmod 644 (Join-Path $staging 'archive.age') (Join-Path $staging 'key')
        }
        Invoke-SovaCompose run --rm -T --pull never --no-deps -v "$($staging):/input:ro" tools restore
    }
    try {
        $setup = if ($env:SOVA_SETUP_PORT) { $env:SOVA_SETUP_PORT } else { '8777' }
        $web = if ($env:SOVA_WEB_PORT) { $env:SOVA_WEB_PORT } else { '8778' }
        foreach ($port in $setup,$web) {
            if ($port -cnotmatch '^[1-9][0-9]{3,4}\z' -or [int]$port -lt 1024 -or [int]$port -gt 65535) {
                throw 'Choose two different ports from 1024 to 65535.'
            }
        }
        if ($setup -eq $web) { throw 'The two ports must differ.' }
        foreach ($key in 'COMPOSE_FILE','COMPOSE_PROFILES','COMPOSE_ENV_FILES','COMPOSE_PROJECT_NAME',
                    'COMPOSE_DISABLE_ENV_FILE','DOCKER_DEFAULT_PLATFORM','SOVA_IMAGE','SOVA_SETUP_PORT','SOVA_WEB_PORT') {
            $saved[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
            Remove-Item -LiteralPath ('Env:' + $key) -ErrorAction SilentlyContinue
        }
        $env:COMPOSE_DISABLE_ENV_FILE = '1'
        $address = if ($env:DOCKER_HOST -and -not $env:DOCKER_CONTEXT) { $env:DOCKER_HOST }
            else { Invoke-SovaDocker context inspect --format '{{.Endpoints.docker.Host}}' }
        if (($windowsHost -and $address -notmatch '^npipe:/{2,4}\./pipe/[^/\\]+\z') -or
            (-not $windowsHost -and $address -notmatch '^unix://')) {
            throw 'Select a local Docker Desktop context.'
        }
        $engine = Invoke-SovaDocker info --format '{{.OSType}}/{{.Architecture}} {{.ServerVersion}}'
        if ($engine -notmatch '^linux/(amd64|x86_64|arm64|aarch64) ([0-9]+)\.' -or [int]$Matches[2] -lt 28) {
            throw 'Use Docker Engine 28+ with Linux containers on x86-64 or ARM64.'
        }
        $arch = if ($Matches[1] -in 'amd64','x86_64') { 'amd64' } else { 'arm64' }
        $compose = Invoke-SovaDocker compose version --short
        if ($compose -notmatch '^v?(\d+)\.(\d+)' -or [int]$Matches[1] -lt 2 -or
            ([int]$Matches[1] -eq 2 -and [int]$Matches[2] -lt 24)) { throw 'Docker Compose 2.24+ required.' }
        $current = Join-Path $root 'active'
        $installed = Test-Path -LiteralPath $current -PathType Leaf
        if (-not $installed -and $Action -notin 'start','restore') { throw 'Install Sova first.' }
        if ($installed -and $Action -eq 'restore') { throw 'Restore requires a new SOVA_INSTANCE.' }
        if (-not $installed -and $Action -eq 'start' -and $project -eq 'sova' -and
            (Test-Path -LiteralPath (Join-Path $HOME '.sova/installation'))) {
            throw 'Existing file-based installation found. Use its launcher or restore into a new instance.'
        }
        New-SovaPrivateFolder $root
        New-Item -ItemType Directory -Path $lock -ErrorAction Stop | Out-Null
        $state.Locked = $true
        New-Item -ItemType Directory -Path $stage | Out-Null
        $members = @(Invoke-SovaDocker ps -a --filter "label=com.docker.compose.project=$project" -q)
        foreach ($member in $members) {
            $labels = Invoke-SovaDocker inspect --format '{{json .Config.Labels}}' $member | ConvertFrom-Json
            if ($labels.'am.sova.installation' -ne 'portable-v1') { throw 'Docker project name is in use.' }
        }
        if ($installed) {
            Invoke-SovaDocker volume inspect "$($project)_db" | Out-Null
            $old = Get-SovaId 'active'
            Select-SovaImage $old
        } else {
            [IO.File]::WriteAllText($portsFile,"SOVA_SETUP_PORT=$setup`nSOVA_WEB_PORT=$web`n",[Text.Encoding]::ASCII)
            Get-SovaImage
        }
        switch ($Action) {
            'open' { Open-SovaPage; return }
            'status' { Invoke-SovaCompose ps -a; return }
            'stop' { Invoke-SovaCompose stop; return }
            'uninstall' { Invoke-SovaCompose down; Write-Host 'Containers removed. Data volumes retained.'; return }
            'doctor' {
                Invoke-SovaCompose ps -a
                $live = @(Invoke-SovaCompose ps --format '{{.Service}} {{.State}} {{.Health}}' |
                    Where-Object { $_ -match ' running healthy$' } |
                    ForEach-Object { ($_ -split ' ')[0] })
                Invoke-SovaCompose run --rm -T --pull never --no-deps -e ("SOVA_HEALTHY_SERVICES=" + ($live -join ' ')) tools doctor
                foreach ($role in 'setup','reader','web','jobs') {
                    if ($role -notin $live) { throw "$role is not ready. Start Sova and retry." }
                }
                return
            }
            'backup' { Save-SovaBackup 'backup'; return }
            'restore' { Restore-SovaArchive }
        }
        if ($Action -in 'update','rollback') {
            if ($Action -eq 'update') { Get-SovaImage }
            else { Select-SovaImage (Get-SovaId 'previous') }
            $target = $state.Image
            if ($target -eq $old) { Write-Host 'Already on this image.'; return }
            Invoke-SovaCompose run --rm -T --pull never --no-deps tools check
            Select-SovaImage $old
            Invoke-SovaCompose stop
            try {
                Save-SovaBackup 'before-update'
                Select-SovaImage $target
                Start-SovaStack
            } catch {
                Select-SovaImage $old
                Start-SovaStack
                throw
            }
            Set-SovaState 'previous' $old
        } else {
            Invoke-SovaCompose run --rm -T --pull never --no-deps tools check
            Start-SovaStack
        }
        Set-SovaState 'active' $state.Image
        Copy-Item -LiteralPath (Join-Path (Split-Path $state.Config) 'install.ps1') -Destination (Join-Path $root 'sova.ps1') -Force
        if ($Action -in 'start','restore') { Open-SovaPage }
    } finally {
        if ($state.Helper) { & $docker rm -v $state.Helper 2>$null | Out-Null }
        if ($state.Locked) {
            if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
            [IO.Directory]::Delete($lock)
        }
        foreach ($key in $saved.Keys) {
            if ($null -eq $saved[$key]) {
                Remove-Item -LiteralPath ('Env:' + $key) -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($key,$saved[$key],'Process')
            }
        }
    }
}
