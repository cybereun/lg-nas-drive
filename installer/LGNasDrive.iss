; LG NAS Drive (NC5 / N2R5DD2) - Inno Setup 6 Installer Script
; Automatically installs WinFsp driver (if missing) + LGNasDrive.exe + bundled rclone.exe

#define MyAppName "LG NAS Drive (NC5)"
#define MyAppVersion "1.2.2"
#define MyAppPublisher "Lebi (cybereun)"
#define MyAppURL "https://github.com/cybereun/lg-nas-drive"
#define MyAppExeName "LGNasDrive.exe"

#ifndef StageDir
  #define StageDir "stage"
#endif
#ifndef OutputDir
  #define OutputDir "dist_release"
#endif
#ifndef WinFspMsiName
  #define WinFspMsiName "winfsp-2.2.26323.msi"
#endif

[Setup]
AppId={{9B7C1B2A-6C4E-4F29-9A81-5E8C0E2D45A1}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
DefaultDirName={autopf}\LGNasDrive
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
UsedUserAreasWarning=no
OutputDir={#OutputDir}
OutputBaseFilename=LG_NAS_Drive_Setup
SetupIconFile={#StageDir}\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕 화면에 바로 가기 만들기"; GroupDescription: "추가 아이콘:"
Name: "autostart"; Description: "윈도우 시작 시 자동 실행 (시스템 트레이 상주)"; GroupDescription: "자동 실행:"

[Files]
Source: "{#StageDir}\LGNasDrive\*"; Excludes: "vendor\*"; DestDir: "{app}"; Flags: ignoreversion restartreplace recursesubdirs createallsubdirs
Source: "{#StageDir}\LGNasDrive\vendor\*"; DestDir: "{app}\vendor"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "LGNasDrive"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
; Install WinFsp virtual drive driver silently ONLY if not already installed
Filename: "msiexec.exe"; Parameters: "/i ""{app}\vendor\{#WinFspMsiName}"" /qn /norestart"; StatusMsg: "가상 드라이브 드라이버(WinFsp)를 설치하고 있습니다..."; Check: NeedsWinFsp; Flags: waituntilterminated
; Interactive install: launch via explorer.exe to guarantee non-elevated Desktop user token
Filename: "{win}\explorer.exe"; Parameters: """{app}\{#MyAppExeName}"""; Description: "{#MyAppName} 지금 실행하기"; Flags: nowait postinstall skipifsilent
; Auto-update silent install (/RELAUNCH=1): launch via explorer.exe so network drives are visible in Explorer
Filename: "{win}\explorer.exe"; Parameters: """{app}\{#MyAppExeName}"""; Check: ShouldRelaunchAfterSilent; Flags: nowait

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/F /IM LGNasDrive.exe"; Flags: runhidden; RunOnceId: "KillLGNasApp"
Filename: "taskkill.exe"; Parameters: "/F /IM rclone.exe"; Flags: runhidden; RunOnceId: "KillRclone"

[Code]
function NeedsWinFsp(): Boolean;
begin
  Result := not (
    FileExists(ExpandConstant('{pf32}\WinFsp\bin\winfsp-x64.dll')) or
    FileExists(ExpandConstant('{pf64}\WinFsp\bin\winfsp-x64.dll')) or
    RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\WinFsp') or
    RegKeyExists(HKLM, 'SOFTWARE\WinFsp')
  );
end;

function ShouldRelaunchAfterSilent(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function InitializeSetup(): Boolean;
var
  ResultCode: Integer;
begin
  if ShouldRelaunchAfterSilent() or WizardSilent() then
  begin
    Sleep(350);
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM LGNasDrive.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM rclone.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Sleep(500);
  end;
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM LGNasDrive.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM rclone.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(500);
  Result := '';
end;
