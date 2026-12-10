$adb = "$env:LOCALAPPDATA\scrcpy\adb.exe"
$devLines = & $adb devices | Select-String -Pattern "\s+device$"
$target = if ($devLines) { ($devLines[0] -split "\s+")[0].Trim() } else { $null }

if ($args.Count -eq 0 -and $target) {
    & "$env:LOCALAPPDATA\scrcpy\scrcpy.exe" -s $target
} else {
    & "$env:LOCALAPPDATA\scrcpy\scrcpy.exe" @args
}
