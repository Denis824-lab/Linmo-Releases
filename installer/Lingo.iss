; Lingo Windows installer. Build it through "Собрать установщик beta.bat".
; The application build is directory-based, therefore every file from dist\Lingo is required.

#define AppName "Lingo"
#ifndef AppVersion
  #define AppVersion "0.1.0-beta.1"
#endif

[Setup]
AppId={{9AC9C5A3-7D13-44FE-AE5B-4DBF7665A316}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Lingo
DefaultDirName={localappdata}\Programs\Lingo
DefaultGroupName=Lingo
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=Lingo-Setup-{#AppVersion}
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\Lingo.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\Lingo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Lingo"; Filename: "{app}\Lingo.exe"
Name: "{autodesktop}\Lingo"; Filename: "{app}\Lingo.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Дополнительно:"; Flags: unchecked

[Run]
Filename: "{app}\Lingo.exe"; Description: "Запустить Lingo"; Flags: nowait postinstall skipifsilent
