Add-Type -AssemblyName System.Windows.Forms
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class W {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
}
"@
$form = New-Object Windows.Forms.Form
$form.Text = "SouthbridgeTypeTarget"
$form.Width = 500
$form.Height = 200
$box = New-Object Windows.Forms.TextBox
$box.Dock = 'Fill'
$form.Add_Shown({ [W]::SetForegroundWindow($form.Handle) | Out-Null })
$form.Controls.Add($box)
[Windows.Forms.Application]::Run($form)
