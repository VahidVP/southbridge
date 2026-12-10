; Southbridge Windows Installer (Inno Setup 6)
; Compiles into ..\export\SouthbridgeSetup.exe

#define AppName "Southbridge"
#define AppVersion "0.2.0"
#define AppPublisher "Southbridge"
#define AppExeName "southbridged.exe"

[Setup]
AppId={{9E8B2D40-5B3E-4C19-9A61-7D2E4B3F1201}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
AllowNoIcons=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
CloseApplications=force
RestartApplications=no
OutputDir=..\export
OutputBaseFilename=SouthbridgeSetup
SetupIconFile=..\desktop\southbridged\assets\southbridge.ico
UninstallDisplayIcon={app}\{#AppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "compact"; Description: "Standard installation (App + Built-in Camera & Mic + ADB + Telemetry)"
Name: "full"; Description: "Full installation (includes optional Second Monitor Virtual Display driver)"
Name: "custom"; Description: "Custom installation"; Flags: iscustom

[Components]
Name: "core"; Description: "Southbridge Desktop App, Built-in Virtual Camera, Built-in Unitra Virtual Mic, Self-Contained SensorHost, and ADB"; Types: compact full custom; Flags: fixed
Name: "vdd"; Description: "Virtual Display Driver for Second Monitor (optional — installs local SignPath driver certificate)"; Types: full custom

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startup"; Description: "Start Southbridge quietly in system tray at Windows sign-in"; GroupDescription: "Background service:"

[Files]
Source: "..\desktop\dist\southbridged\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\desktop\bin\cam\SouthbridgeCam64.dll"; DestDir: "{app}"; Flags: regserver 64bit restartreplace ignoreversion
Source: "..\desktop\bin\cam\SouthbridgeCam32.dll"; DestDir: "{app}"; Flags: regserver 32bit restartreplace ignoreversion
Source: "..\desktop\southbridged\drivers\vdd\*"; DestDir: "{app}\drivers\vdd"; Components: vdd; Flags: ignoreversion

[Registry]
Root: HKLM; Subkey: "Software\Southbridge"; ValueType: dword; ValueName: "VddInstalled"; ValueData: "1"; Components: vdd; Flags: uninsdeletevalue

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon
Name: "{commonstartup}\Southbridge Daemon"; Filename: "{app}\{#AppExeName}"; Parameters: "--tray-only"; WorkingDir: "{app}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExeName}"; Parameters: "--install-unitra-mic"; StatusMsg: "Installing built-in Unitra Virtual Audio Cable driver..."; Flags: runhidden waituntilterminated
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Southbridge TCP 8710"""; Flags: runhidden waituntilterminated
Filename: "netsh.exe"; Parameters: "advfirewall firewall add rule name=""Southbridge TCP 8710"" dir=in action=allow protocol=TCP localport=8710 profile=private,public"; Flags: runhidden waituntilterminated
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Southbridge UDP 8711"""; Flags: runhidden waituntilterminated
Filename: "netsh.exe"; Parameters: "advfirewall firewall add rule name=""Southbridge UDP 8711"" dir=in action=allow protocol=UDP localport=8711 profile=private,public"; Flags: runhidden waituntilterminated
Filename: "certutil.exe"; Parameters: "-addstore -f Root ""{app}\drivers\vdd\MttVDD.cer"""; Components: vdd; StatusMsg: "Trusting Virtual Display driver certificate..."; Flags: runhidden waituntilterminated
Filename: "certutil.exe"; Parameters: "-addstore -f TrustedPublisher ""{app}\drivers\vdd\MttVDD.cer"""; Components: vdd; Flags: runhidden waituntilterminated
Filename: "pnputil.exe"; Parameters: "/add-driver ""{app}\drivers\vdd\MttVDD.inf"" /install"; Components: vdd; StatusMsg: "Installing optional Virtual Display Driver..."; Flags: runhidden waituntilterminated
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(AppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM {#AppExeName}"; Flags: runhidden waituntilterminated; RunOnceId: "KillSouthbridge"
Filename: "{app}\{#AppExeName}"; Parameters: "--uninstall-unitra-mic"; Flags: runhidden waituntilterminated; RunOnceId: "UninstallUnitraMic"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Southbridge TCP 8710"""; Flags: runhidden waituntilterminated; RunOnceId: "DelFwTcp"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Southbridge UDP 8711"""; Flags: runhidden waituntilterminated; RunOnceId: "DelFwUdp"
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""$vdd = Get-ItemProperty 'HKLM:\Software\Southbridge' -Name VddInstalled -ErrorAction SilentlyContinue; if ($vdd -and $vdd.VddInstalled -eq 1) {{ $out = pnputil /enum-drivers | Out-String; foreach ($blk in ($out -split '\r?\n\r?\n')) {{ if ($blk -match 'MttVDD\.inf' -and $blk -match '(oem\d+\.inf)') {{ pnputil /delete-driver $matches[1] /uninstall /force | Out-Null }} }}; certutil -delstore Root 3CF8CF26D8BA266C3A483AB7D26D4A818E317D76 | Out-Null; certutil -delstore TrustedPublisher 3CF8CF26D8BA266C3A483AB7D26D4A818E317D76 | Out-Null }}"""; Flags: runhidden waituntilterminated; RunOnceId: "UninstallVDD"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec('taskkill.exe', '/F /IM {#AppExeName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
