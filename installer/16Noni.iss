; Inno Setup script for 16Nøni. Built by .github/workflows/build.yml (or scripts/crea_installer.bat):
;   iscc /DAppVersion=0.1.0 installer\16Noni.iss
; It packs dist\16Noni (made by PyInstaller) into installer\Output\16Noni-<version>-setup.exe.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{F8BFB885-EEAE-4A68-BD8D-8B3ECEB64DFE}
AppName=16Nøni
AppVersion={#AppVersion}
AppVerName=16Nøni {#AppVersion}
AppPublisher=16Nøni contributors
AppPublisherURL=https://github.com/arrandom/16Noni
AppSupportURL=https://github.com/arrandom/16Noni/issues
AppUpdatesURL=https://github.com/arrandom/16Noni/releases
; per user by default (no administrator rights needed); the first page offers "all users"
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\16Noni
DefaultGroupName=16Nøni
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir=Output
OutputBaseFilename=16Noni-{#AppVersion}-setup
SetupIconFile=..\assets\16noni.ico
UninstallDisplayIcon={app}\16Noni.exe
UninstallDisplayName=16Nøni {#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\16Noni\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; DestName: "THIRD_PARTY_NOTICES.txt"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; DestName: "README.txt"; Flags: ignoreversion

[InstallDelete]
; files of an older version that a new one no longer has
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\16Nøni"; Filename: "{app}\16Noni.exe"
Name: "{autodesktop}\16Nøni"; Filename: "{app}\16Noni.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\16Noni.exe"; Description: "{cm:LaunchProgram,16Nøni}"; Flags: nowait postinstall skipifsilent
