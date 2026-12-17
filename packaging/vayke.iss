; (Saved as UTF-8 with a byte order mark: Inno Setup needs it for the translated messages.)
; Inno Setup script for Vayke-Setup-<version>.exe. Build it with packaging\build.ps1, which passes:
;   /DAppVersion=0.1.0  /DSourceDir=<the PyInstaller folder>  /DOutputDir=<where Setup goes>
; and, when a certificate is configured, /DSignSetup plus /Svaykesign=... (see docs/code-signing.md).
;
; Per user, no administrator rights: Vayke goes to %LOCALAPPDATA%\Programs\Vayke. The user's settings,
; history and memory live elsewhere (%APPDATA%\Vayke and %LOCALAPPDATA%\Vayke), so installing a new
; version over an old one never touches them, and uninstalling asks whether to keep them.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Vayke"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
; Never change AppId: it is how a new version finds and replaces the old one.
AppId={{5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8}
AppName=Vayke
AppVersion={#AppVersion}
AppVerName=Vayke {#AppVersion}
AppPublisher=Vayke contributors
AppPublisherURL=https://github.com/zeyadmothafar/Vayke
AppSupportURL=https://github.com/zeyadmothafar/Vayke/issues
AppUpdatesURL=https://github.com/zeyadmothafar/Vayke/releases
AppCopyright=MIT License
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Vayke
VersionInfoDescription=Vayke Setup
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Vayke
DisableDirPage=yes
DisableProgramGroupPage=yes
; There is no Start menu page, but /NOICONS (scripted installs, packaging\smoke_test.ps1) must still work.
AllowNoIcons=yes
DefaultGroupName=Vayke
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 version 2004 or later, like Vayke itself
MinVersion=10.0.19041
OutputDir={#OutputDir}
OutputBaseFilename=Vayke-Setup-{#AppVersion}
SetupIconFile=..\src\vayke\ui\assets\vayke-app.ico
UninstallDisplayIcon={app}\Vayke.exe
UninstallDisplayName=Vayke
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
; A running Vayke holds this mutex (vayke/app.py, _MUTEX_NAME): Setup and the uninstaller ask the
; user to quit it first instead of failing to replace files that are in use.
AppMutex=Local\VaykeSingleInstance
CloseApplications=yes
RestartApplications=no
#ifdef SignSetup
SignTool=vaykesign
SignedUninstaller=yes
#endif

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"
Name: "nl"; MessagesFile: "compiler:Languages\Dutch.isl"
#if FileExists(AddBackslash(CompilerPath) + "Languages\Arabic.isl")
Name: "ar"; MessagesFile: "compiler:Languages\Arabic.isl"
#endif

[CustomMessages]
en.StartWithWindows=Start Vayke when I sign in to Windows
es.StartWithWindows=Iniciar Vayke al iniciar sesión en Windows
fr.StartWithWindows=Démarrer Vayke à l'ouverture de ma session Windows
nl.StartWithWindows=Vayke starten wanneer ik me aanmeld bij Windows
en.KeepDataQuestion=Keep your Vayke settings, history and memory?%n%nChoose Yes to keep them, for example to install Vayke again later.%nChoose No to delete them, together with the keys you saved in Vayke.
es.KeepDataQuestion=¿Conservar tu configuración, historial y memoria de Vayke?%n%nElige Sí para conservarlos, por ejemplo para instalar Vayke de nuevo más adelante.%nElige No para borrarlos, junto con las claves que guardaste en Vayke.
fr.KeepDataQuestion=Conserver vos réglages, votre historique et la mémoire de Vayke ?%n%nChoisissez Oui pour les garder, par exemple pour réinstaller Vayke plus tard.%nChoisissez Non pour les supprimer, ainsi que les clés enregistrées dans Vayke.
nl.KeepDataQuestion=Je Vayke-instellingen, geschiedenis en geheugen bewaren?%n%nKies Ja om ze te bewaren, bijvoorbeeld om Vayke later opnieuw te installeren.%nKies Nee om ze te verwijderen, samen met de sleutels die je in Vayke hebt bewaard.
#if FileExists(AddBackslash(CompilerPath) + "Languages\Arabic.isl")
ar.StartWithWindows=تشغيل Vayke عند تسجيل الدخول إلى Windows
ar.KeepDataQuestion=هل تريد الاحتفاظ بإعدادات Vayke وسجله وذاكرته؟%n%nاختر «نعم» للاحتفاظ بها، مثلًا لتثبيت Vayke مرة أخرى لاحقًا.%nاختر «لا» لحذفها مع المفاتيح التي حفظتها في Vayke.
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "{cm:StartWithWindows}"; Flags: unchecked

[InstallDelete]
; A new version replaces the old program files completely (never the user's data, which is elsewhere):
; a file the new version no longer has must not be picked up by it.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Straight in the Start menu, no folder of its own. /NOICONS (or "Don't create a Start menu folder") skips it.
Name: "{autoprograms}\Vayke"; Filename: "{app}\Vayke.exe"; WorkingDir: "{app}"; Comment: "Vayke: say it, and it is done."; Check: not WizardNoIcons
Name: "{autodesktop}\Vayke"; Filename: "{app}\Vayke.exe"; WorkingDir: "{app}"; Comment: "Vayke: say it, and it is done."; Tasks: desktopicon

[Registry]
; The same value name and command line Vayke writes itself (vayke/ui/autostart.py), so the
; "Start with Windows" switch in Settings agrees with what was chosen here.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Vayke"; ValueData: """{app}\Vayke.exe"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
; Not after a silent install: scripted installs and tests start nothing.
Filename: "{app}\Vayke.exe"; Description: "{cm:LaunchProgram,Vayke}"; Flags: nowait postinstall skipifsilent

[Code]
var
  RemoveUserData: Boolean;

function HasParam(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then
      Result := True;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  // Keeping is the default: a silent uninstall keeps everything unless /REMOVEUSERDATA is given.
  if UninstallSilent then
    RemoveUserData := HasParam('/REMOVEUSERDATA')
  else
    RemoveUserData := MsgBox(CustomMessage('KeepDataQuestion'), mbConfirmation, MB_YESNO) = IDNO;
end;

procedure RemoveOwnAutostart();
var
  Command: String;
begin
  // Vayke may have turned "start with Windows" on itself (Settings > General): take it away when it
  // starts this installation, leave it alone when it starts another copy of Vayke.
  if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Vayke', Command) then
    if Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'Vayke');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    RemoveOwnAutostart();
    if RemoveUserData then
    begin
      // Vayke removes its saved keys (Windows Credential Manager) and its folders itself...
      Exec(ExpandConstant('{app}\vayke-cli.exe'), '--remove-user-data', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      // ...and whatever it could not, goes here.
      DelTree(ExpandConstant('{userappdata}\Vayke'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\Vayke'), True, True, True);
    end;
  end;
end;
