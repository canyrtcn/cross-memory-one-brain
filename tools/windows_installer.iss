; Inno Setup 6 user-level installer for CM1B (Cross Memory One Brain)
; Requires no Administrator privileges (installs to %LOCALAPPDATA%\Programs\CM1B)
; and keeps user Obsidian vaults and %LOCALAPPDATA%\CM1B state intact across upgrades/uninstalls.

#ifndef MyAppVersion
  #error "Pass /DMyAppVersion=<release version>"
#endif
#ifndef MySourceDir
  #error "Pass /DMySourceDir=<path to extracted CM1B-X.Y.Z-Windows-x64 folder>"
#endif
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
UninstallDisplayIcon={app}\CM1B.exe
UninstallDisplayName=CM1B — Cross Memory One Brain
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

; Only replace files supplied by this package. Never recursively delete an
; existing installation tree that might also contain user-managed files.
[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\CM1B"; Filename: "{app}\CM1B.exe"; WorkingDir: "{app}"; AppUserModelID: "com.cm1b.desktop"; Comment: "Cross Memory One Brain"
Name: "{autodesktop}\CM1B"; Filename: "{app}\CM1B.exe"; WorkingDir: "{app}"; Tasks: desktopicon; AppUserModelID: "com.cm1b.desktop"; Comment: "Cross Memory One Brain"

[Run]
Filename: "{app}\CM1B.exe"; Description: "{cm:LaunchProgram,CM1B}"; Flags: nowait postinstall skipifsilent
