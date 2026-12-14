function Test-PathWithin([string]$Path, [string]$Parent) {
  $parentPrefix = $Parent.TrimEnd(
    [System.IO.Path]::DirectorySeparatorChar,
    [System.IO.Path]::AltDirectorySeparatorChar
  ) + [System.IO.Path]::DirectorySeparatorChar
  return $Path.StartsWith($parentPrefix, [System.StringComparison]::OrdinalIgnoreCase)
}

# Shared Windows path helpers; safe to dot-source more than once.
if (-not ("FrameCompareNativeDirectory" -as [type])) {
  Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class FrameCompareNativeDirectory {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool CreateDirectory(string path, IntPtr securityAttributes);
}
"@
}

# Older helpers may already have loaded FrameCompareNativeDirectory.
if (-not ("FrameCompareNativePath" -as [type])) {
  Add-Type @"
using System.Runtime.InteropServices;
public static class FrameCompareNativePath {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    public static extern uint GetLongPathNameW(string path, System.Text.StringBuilder buffer, uint capacity);
}
"@
}

function Remove-WindowsExtendedPathPrefix([string]$Path) {
  if ($Path.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) {
    return '\\' + $Path.Substring(8)
  }
  if ($Path.StartsWith('\\?\', [StringComparison]::Ordinal)) {
    return $Path.Substring(4)
  }
  return $Path
}

function ConvertTo-WindowsComparisonPath([string]$Path) {
  $fullPath = [IO.Path]::GetFullPath((Remove-WindowsExtendedPathPrefix ($Path.Replace('/', '\'))))
  $nativePath = $fullPath
  if ($fullPath.Length -ge 260) {
    if ($fullPath.StartsWith('\\')) { $nativePath = '\\?\UNC\' + $fullPath.Substring(2) }
    else { $nativePath = '\\?\' + $fullPath }
  }
  $buffer = [Text.StringBuilder]::new(260)
  $count = [FrameCompareNativePath]::GetLongPathNameW($nativePath, $buffer, $buffer.Capacity)
  if ($count -ge $buffer.Capacity) {
    $buffer = [Text.StringBuilder]::new([int]$count)
    $count = [FrameCompareNativePath]::GetLongPathNameW($nativePath, $buffer, $buffer.Capacity)
  }
  if ($count -gt 0 -and $count -lt $buffer.Capacity) {
    return Remove-WindowsExtendedPathPrefix $buffer.ToString()
  }
  # A process can exit between enumeration and lookup, or its path may be unreadable.
  return $fullPath
}

function Test-WindowsImageWithinDirectory([string]$ImagePath, [string]$Directory) {
  return Test-PathWithin (ConvertTo-WindowsComparisonPath $ImagePath) (ConvertTo-WindowsComparisonPath $Directory)
}

function New-AtomicallyReservedDirectory([string]$Path, [string]$Label = "ExtractRoot") {
  Assert-NoReparsePointAncestor -Path $Path -Label $Label
  [System.IO.Directory]::CreateDirectory((Split-Path -Parent $Path)) | Out-Null
  if ([FrameCompareNativeDirectory]::CreateDirectory($Path, [IntPtr]::Zero)) {
    return $Path
  }
  $errorCode = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
  if ($errorCode -eq 183) {
    throw "$Label must not already exist; choose a fresh verification directory: $Path"
  }
  throw [System.ComponentModel.Win32Exception]::new(
    $errorCode,
    "Could not atomically reserve ${Label}: $Path"
  )
}

# Prefix comparisons are meaningful only when no existing ancestor redirects the
# path. Refuse junctions, symlinks, mount points, and unreadable ancestry rather
# than claiming containment from a lexical spelling.
function Assert-NoReparsePointAncestor([string]$Path, [string]$Label) {
  $ancestor = [IO.Path]::GetFullPath($Path)
  while (![string]::IsNullOrEmpty($ancestor)) {
    try {
      $item = Get-Item -LiteralPath $ancestor -Force -ErrorAction Stop
      if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "$Label has a reparse-point ancestor; choose a physical path: $Path (ancestor: $ancestor)"
      }
    } catch [System.Management.Automation.ItemNotFoundException] {
      # Missing suffixes are expected for fresh output paths. Continue through
      # their existing parents, where redirects or access errors still matter.
    }
    $parent = Split-Path -Parent $ancestor
    if ($parent -eq $ancestor) { break }
    $ancestor = $parent
  }
}
