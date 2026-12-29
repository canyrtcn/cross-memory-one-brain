; Inno Setup 6 user-level installer for CM1B (Cross Memory One Brain)
; Requires no Administrator privileges (installs to %LOCALAPPDATA%\Programs\CM1B)
; and keeps user Obsidian vaults and %LOCALAPPDATA%\CM1B state intact across upgrades/uninstalls.

#ifndef MyAppVersion
  #error "Pass /DMyAppVersion=<release version>"
#endif
#ifndef MySourceDir
  #error "Pass /DMySourceDir=<path to extracted CM1B-X.Y.Z-Windows-x64 folder>"
#endif
#ifndef MyBuildId
  #error "Pass /DMyBuildId=<first 16 lowercase hex digits of the launcher SHA-256>"
#endif
#define VersionDir "{app}\versions\" + MyAppVersion + "-" + MyBuildId
#ifndef MyOutputDir
  #define MyOutputDir "Output"
#endif

[Setup]
AppId={{8C3A3D96-8779-4706-AFF9-3F25C1B00001}
AppName=Cross Memory One Brain (CM1B)
AppVerName=CM1B {#MyAppVersion}
AppVersion={#MyAppVersion}
AppPublisher=canyrtcn
AppPublisherURL=https://github.com/canyrtcn/cross-memory-one-brain
AppSupportURL=https://github.com/canyrtcn/cross-memory-one-brain/issues
AppUpdatesURL=https://github.com/canyrtcn/cross-memory-one-brain/releases
DefaultDirName={autopf}\CM1B
DefaultGroupName=CM1B
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#MyOutputDir}
OutputBaseFilename=CM1B-Setup-x64
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={#VersionDir}\CM1B.exe
UninstallDisplayName=CM1B — Cross Memory One Brain
; Never let Restart Manager close a client or a worker, including silent installs.
CloseApplications=no
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[CustomMessages]
english.BusyPackage=This exact build is already in use. You can keep working. Reinstall it later if needed.
turkish.BusyPackage=Bu sürüm zaten kullanımda. İşinize devam edebilirsiniz. Gerekirse aynı sürümü daha sonra yeniden kurun.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

; Only replace files supplied by this package. Never recursively delete an
; existing installation tree that might also contain user-managed files.
[Files]
Source: "{#MySourceDir}\*"; DestDir: "{#VersionDir}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Keep a direct launch path for old pins when free. Shortcuts always open the new build.
Source: "{#MySourceDir}\CM1B.exe"; DestDir: "{app}"; Flags: ignoreversion; Check: CanRefreshLauncher

[Icons]
Name: "{autoprograms}\CM1B"; Filename: "{#VersionDir}\CM1B.exe"; WorkingDir: "{#VersionDir}"; AppUserModelID: "com.cm1b.desktop"; Comment: "Cross Memory One Brain"
Name: "{autodesktop}\CM1B"; Filename: "{#VersionDir}\CM1B.exe"; WorkingDir: "{#VersionDir}"; Tasks: desktopicon; AppUserModelID: "com.cm1b.desktop"; Comment: "Cross Memory One Brain"

[Run]
Filename: "{#VersionDir}\CM1B.exe"; Description: "{cm:LaunchProgram,CM1B}"; Flags: nowait postinstall skipifsilent unchecked

[Code]
function InUse(const FileName: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(FileName) then Exit;
  try
    Stream := TFileStream.Create(FileName, fmOpenReadWrite or fmShareDenyNone);
    Stream.Free;
  except
    Result := True;
  end;
end;

function CanRefreshLauncher: Boolean;
begin
  Result := not InUse(ExpandConstant('{app}\CM1B.exe'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if InUse(ExpandConstant('{#VersionDir}\CM1B.exe')) or
     InUse(ExpandConstant('{#VersionDir}\runtime\python.exe')) or
     InUse(ExpandConstant('{#VersionDir}\runtime\pythonw.exe')) then
    Result := CustomMessage('BusyPackage');
end;
