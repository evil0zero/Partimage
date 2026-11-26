# Only attach the worker's newly created, private VHD. Resolve every Storage
# object from that attachment. No drive letter or user-supplied disk number.
$ErrorActionPreference = 'Stop'
$imagePath = $env:PARTIMAGE_VHD
$action = $env:PARTIMAGE_ACTION
$access = if ($action -eq 'apply') { 'ReadWrite' } else { 'ReadOnly' }
$image = Mount-DiskImage -ImagePath $imagePath -Access $access -NoDriveLetter -PassThru
try {
    $disk = $image | Get-Disk
    if ($disk.IsBoot -or $disk.IsSystem -or $disk.PartitionStyle -ne 'MBR') { throw 'Unexpected staging disk' }
    $parts = @($disk | Get-Partition)
    if ($parts.Count -ne 1 -or $parts[0].Offset -ne 1048576) { throw 'Unexpected staging partition' }
    $part = $parts[0]
    if ($action -eq 'apply') {
        $part | Format-Volume -FileSystem NTFS -AllocationUnitSize ([int]$env:PARTIMAGE_CLUSTER) -NewFileSystemLabel $env:PARTIMAGE_LABEL -Confirm:$false | Out-Null
    }
    $root = ($part | Get-Volume).Path
    if (!$root -or !$root.StartsWith('\\?\Volume{')) { throw 'Staging volume GUID unavailable' }
    switch ($action) {
        'capture' {
            $config = Join-Path (Split-Path $imagePath) 'capture.ini'
            Set-Content -LiteralPath $config -Value '[ExclusionList]' -Encoding ASCII
            & $env:PARTIMAGE_TOOL capture $root $env:PARTIMAGE_WIM Partition --compress=none --check "--config=$config" --strict-acls --norpfix
        }
        'apply' { & $env:PARTIMAGE_TOOL apply $env:PARTIMAGE_WIM 1 $root --strict-acls --norpfix --check }
        'fat' { & "$env:SystemRoot\System32\chkdsk.exe" $root.TrimEnd('\') }
        default { throw 'Invalid staging operation' }
    }
    if ($LASTEXITCODE -ne 0) { throw "Volume operation failed ($LASTEXITCODE)" }
} finally {
    Dismount-DiskImage -ImagePath $imagePath -ErrorAction Stop
}
