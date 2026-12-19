; (Saved as UTF-8 with a byte order mark: Inno Setup needs it for the translated messages.)
; Inno Setup script for Voxling-Setup-<version>.exe. Build it with packaging\build.ps1, which passes:
;   /DAppVersion=0.5.0  /DSourceDir=<the PyInstaller folder>  /DOutputDir=<where Setup goes>
; and, when a certificate is configured, /DSignSetup plus /Svoxlingsign=... (see docs/code-signing.md).
;
; Per user, no administrator rights: Voxling goes to %LOCALAPPDATA%\Programs\Voxling. The user's settings,
; history and memory live elsewhere (%APPDATA%\Voxling and %LOCALAPPDATA%\Voxling), so installing a new
; version over an old one never touches them, and uninstalling asks whether to keep them.
;
; Voxling was called Vayke up to 0.4.0. Installing it over Vayke is an upgrade (the same AppId, below): the
; Vayke entry in Apps & features becomes Voxling's, the program moves from %LOCALAPPDATA%\Programs\Vayke to
; ...\Programs\Voxling (the old folder is removed), the Vayke Start menu, desktop and startup entries are
; replaced by Voxling's, and Voxling moves the user's own folders and keys to the new name on its first start.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Voxling"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

[Setup]
; Never change AppId: it is how a new version finds and replaces the old one. It is still Vayke's: Voxling
; is the same app under a new name, so it upgrades an installed Vayke in place instead of sitting beside it.
AppId={{5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8}
AppName=Voxling
AppVersion={#AppVersion}
AppVerName=Voxling {#AppVersion}
AppPublisher=Voxling contributors
AppPublisherURL=https://github.com/zeyadmothafar/Voxling
AppSupportURL=https://github.com/zeyadmothafar/Voxling/issues
AppUpdatesURL=https://github.com/zeyadmothafar/Voxling/releases
AppCopyright=MIT License
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Voxling
VersionInfoDescription=Voxling Setup
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\Voxling
DisableDirPage=yes
DisableProgramGroupPage=yes
; There is no Start menu page, but /NOICONS (scripted installs, packaging\smoke_test.ps1) must still work.
AllowNoIcons=yes
DefaultGroupName=Voxling
; Not the folder of the version before: an installed Vayke sits in ...\Programs\Vayke, and Voxling goes to
; ...\Programs\Voxling (MoveFromOldFolder below removes the old one).
UsePreviousAppDir=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 version 2004 or later, like Voxling itself
MinVersion=10.0.19041
OutputDir={#OutputDir}
OutputBaseFilename=Voxling-Setup-{#AppVersion}
SetupIconFile=..\src\voxling\ui\assets\voxling-app.ico
UninstallDisplayIcon={app}\Voxling.exe
UninstallDisplayName=Voxling
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
; A running Voxling holds this mutex (voxling/app.py, _MUTEX_NAME), a running Vayke the second one: Setup
; and the uninstaller ask the user to quit it first instead of failing to replace files that are in use.
AppMutex=Local\VoxlingSingleInstance,Local\VaykeSingleInstance
CloseApplications=yes
RestartApplications=no
#ifdef SignSetup
SignTool=voxlingsign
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
en.StartWithWindows=Start Voxling when I sign in to Windows
es.StartWithWindows=Iniciar Voxling al iniciar sesión en Windows
fr.StartWithWindows=Démarrer Voxling à l'ouverture de ma session Windows
nl.StartWithWindows=Voxling starten wanneer ik me aanmeld bij Windows
en.KeepDataQuestion=Keep your Voxling settings, history and memory?%n%nChoose Yes to keep them, for example to install Voxling again later.%nChoose No to delete them, together with the keys you saved in Voxling.
es.KeepDataQuestion=¿Conservar tu configuración, historial y memoria de Voxling?%n%nElige Sí para conservarlos, por ejemplo para instalar Voxling de nuevo más adelante.%nElige No para borrarlos, junto con las claves que guardaste en Voxling.
fr.KeepDataQuestion=Conserver vos réglages, votre historique et la mémoire de Voxling ?%n%nChoisissez Oui pour les garder, par exemple pour réinstaller Voxling plus tard.%nChoisissez Non pour les supprimer, ainsi que les clés enregistrées dans Voxling.
nl.KeepDataQuestion=Je Voxling-instellingen, geschiedenis en geheugen bewaren?%n%nKies Ja om ze te bewaren, bijvoorbeeld om Voxling later opnieuw te installeren.%nKies Nee om ze te verwijderen, samen met de sleutels die je in Voxling hebt bewaard.
#if FileExists(AddBackslash(CompilerPath) + "Languages\Arabic.isl")
ar.StartWithWindows=تشغيل فوكسلينغ عند تسجيل الدخول إلى Windows
ar.KeepDataQuestion=هل تريد الاحتفاظ بإعدادات فوكسلينغ وسجله وذاكرته؟%n%nاختر «نعم» للاحتفاظ بها، مثلًا لتثبيت فوكسلينغ مرة أخرى لاحقًا.%nاختر «لا» لحذفها مع المفاتيح التي حفظتها في فوكسلينغ.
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
Name: "{autoprograms}\Voxling"; Filename: "{app}\Voxling.exe"; WorkingDir: "{app}"; Comment: "Voxling: say it, and it is done."; Check: not WizardNoIcons
Name: "{autodesktop}\Voxling"; Filename: "{app}\Voxling.exe"; WorkingDir: "{app}"; Comment: "Voxling: say it, and it is done."; Tasks: desktopicon

[Registry]
; The same value name and command line Voxling writes itself (voxling/ui/autostart.py), so the
; "Start with Windows" switch in Settings agrees with what was chosen here.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Voxling"; ValueData: """{app}\Voxling.exe"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
; Not after a silent install: scripted installs and tests start nothing.
Filename: "{app}\Voxling.exe"; Description: "{cm:LaunchProgram,Voxling}"; Flags: nowait postinstall skipifsilent

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  UninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8}_is1';

var
  RemoveUserData: Boolean;
  OldAppDir: String;

function HasParam(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then
      Result := True;
end;

// Vayke, the app's old name: its program folder, desktop shortcut and "start with Windows" entry become
// Voxling's. The user's settings, history, memory and keys are moved by Voxling itself (core/rename.py).
// Only when this upgrades an installed Vayke: never a folder or an entry of anything else.
procedure MoveFromOldFolder();
var
  Command: String;
begin
  if (OldAppDir = '') or (CompareText(RemoveBackslash(OldAppDir), RemoveBackslash(ExpandConstant('{app}'))) = 0)
     or not FileExists(AddBackslash(OldAppDir) + 'Vayke.exe') then
    Exit;
  DeleteFile(ExpandConstant('{autoprograms}\Vayke.lnk'));  // the [Icons] above made Voxling's
  if FileExists(ExpandConstant('{autodesktop}\Vayke.lnk')) then
  begin
    DeleteFile(ExpandConstant('{autodesktop}\Vayke.lnk'));
    if not WizardIsTaskSelected('desktopicon') then
      CreateShellLink(ExpandConstant('{autodesktop}\Voxling.lnk'), 'Voxling: say it, and it is done.',
        ExpandConstant('{app}\Voxling.exe'), '', ExpandConstant('{app}'), '', 0, SW_SHOWNORMAL);
  end;
  if RegQueryStringValue(HKCU, RunKey, 'Vayke', Command)
     and (Pos(Lowercase(AddBackslash(OldAppDir)), Lowercase(Command)) > 0) then
  begin
    RegDeleteValue(HKCU, RunKey, 'Vayke');
    if not RegValueExists(HKCU, RunKey, 'Voxling') then
      RegWriteStringValue(HKCU, RunKey, 'Voxling', '"' + ExpandConstant('{app}\Voxling.exe') + '"');
  end;
  DelTree(OldAppDir, True, True, True);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
  begin
    // Where the version before was installed, read before this install writes its own entry
    if not RegQueryStringValue(HKCU, UninstallKey, 'Inno Setup: App Path', OldAppDir) then
      OldAppDir := '';
  end
  else if CurStep = ssPostInstall then
    MoveFromOldFolder();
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
  // Voxling may have turned "start with Windows" on itself (Settings > General): take it away when it
  // starts this installation, leave it alone when it starts another copy of Voxling.
  if RegQueryStringValue(HKCU, RunKey, 'Voxling', Command) then
    if Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Command)) > 0 then
      RegDeleteValue(HKCU, RunKey, 'Voxling');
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
      // Voxling removes its saved keys (Windows Credential Manager) and its folders itself...
      Exec(ExpandConstant('{app}\voxling-cli.exe'), '--remove-user-data', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      // ...and whatever it could not, goes here.
      DelTree(ExpandConstant('{userappdata}\Voxling'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\Voxling'), True, True, True);
      // A folder of the app's old name that the move to Voxling left behind
      DelTree(ExpandConstant('{userappdata}\Vayke'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\Vayke'), True, True, True);
    end;
  end;
end;
