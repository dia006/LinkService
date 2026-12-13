
<#
.SYNOPSIS
    Recursively lists all files, excluding symbolic links and reparse points,
    sorted by file size in descending order.

.DESCRIPTION
    Scans the specified directory and all its subdirectories.
    Displays the full file path, file size in MB and file size in bytes.
    Directories and files marked as reparse points are excluded.

.USAGE
    1. Save this script as List-FilesBySize.ps1.
    2. Open PowerShell.
    3. Navigate to the directory you want to scan, or specify a path below.
    4. Run the script:

       .\List-FilesBySize.ps1

    To scan a specific directory, change $RootPath below.

.NOTES
    - Results are sorted from largest to smallest file.
    - File sizes are displayed in MB and bytes.
    - No files are modified or deleted.
    - Access-denied errors are silently ignored.
#>

# Root directory to scan (use "." for the current directory)
$RootPath = "."

Get-ChildItem -LiteralPath $RootPath -File -Recurse -Force -ErrorAction SilentlyContinue |
    Where-Object {
        -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint)
    } |
    Sort-Object Length -Descending |
    Select-Object FullName,
        @{Name="Size (MB)"; Expression={[math]::Round($_.Length / 1MB, 2)}},
        @{Name="Size (Bytes)"; Expression={$_.Length}} |
    Format-Table -AutoSize
