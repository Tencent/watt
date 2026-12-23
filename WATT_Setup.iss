; WATT Community per-user installation. Compiled from the same directory as the ZIP.
; See build_distribution.py for values supplied to ISCC.
#ifndef WattVersion
  #error Build with build_tool.py --cli --mode installer
#endif

[Setup]
AppId={{EF85C1E2-A605-4125-AE7E-3F5E7D49E2DA}
AppName=WATT Community
AppVersion={#WattVersion}
AppPublisher=Tencent
VersionInfoVersion={#WattNumericVersion}
DefaultDirName={localappdata}\Programs\WATT Community
DefaultGroupName=WATT Community
AllowNoIcons=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile={#WattIcon}
UninstallDisplayIcon={app}\WATT.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
CloseApplications=no
RestartApplications=no
Uninstallable=not PortableMode
DisableProgramGroupPage=yes
ChangesEnvironment=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked; Check: not PortableMode
Name: "addtopath"; Description: "Add WATT to user &PATH (recommended for CLI and AI Agents)"; Check: not PortableMode
Name: "agentskill"; Description: "Register universal AI Agent skill (SKILL.md) for detected local agents"; Check: not PortableMode

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"; Check: not PortableMode

[Files]
Source: "{#WattSource}\NOTICE"; DestDir: "{app}"; DestName: "WATT_COMMUNITY_INSTALL"; Flags: ignoreversion; Check: not PortableMode
Source: "{#WattSource}\NOTICE"; DestDir: "{app}"; DestName: "WATT_COMMUNITY_SKILL"; Flags: ignoreversion; Tasks: agentskill; Check: not PortableMode
Source: "{#WattSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\WATT"; Filename: "{app}\WATT.exe"; Check: not PortableMode
Name: "{userdesktop}\WATT Community"; Filename: "{app}\WATT.exe"; Tasks: desktopicon; Check: not PortableMode

[Run]
Filename: "{app}\WATT.exe"; Parameters: "integrate --install"; Tasks: agentskill; Flags: runhidden waituntilterminated; Check: not PortableMode
Filename: "{app}\WATT.exe"; Description: "Launch WATT"; Flags: nowait postinstall skipifsilent; Check: not PortableMode

[UninstallRun]
Filename: "{app}\WATT.exe"; Parameters: "integrate --remove"; RunOnceId: "RemoveWattAgentSkills"; Check: HasAgentSkill; Flags: runhidden waituntilterminated

[Code]
function HasAgentSkill: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\WATT_COMMUNITY_SKILL'));
end;

function IsFileInUse(const FileName: string): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if not FileExists(FileName) then Exit;
  try
    Stream := TFileStream.Create(FileName, fmOpenReadWrite or fmShareDenyWrite);
    try
      Result := False;
    finally
      Stream.Free;
    end;
  except
    Result := True;
  end;
end;

function PortableMode: Boolean;
begin
  Result := ExpandConstant('{param:PORTABLE|0}') = '1';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Target: String;
begin
  Target := ExpandConstant('{app}');
  if PortableMode and (ExpandConstant('{param:DIR|}') = '') then
    Result := 'Specify a new folder with /DIR when using /PORTABLE=1.'
  else if FileExists(Target + '\WATT_INSTALLER_MODE') then
    Result := 'Legacy WATT data found. Select a different folder and retain the old data.'
  else if PortableMode and DirExists(Target) then
    Result := 'Portable extraction requires a new folder.'
  else if (not PortableMode) and (FileExists(Target + '\WATT.exe') or DirExists(Target + '\_internal'))
    and (not FileExists(Target + '\WATT_COMMUNITY_INSTALL')) then
    Result := 'Existing files do not belong to this WATT Community installation. Select a new folder.'
  else if (not PortableMode) and IsFileInUse(Target + '\WATT.exe') then
    Result := 'WATT.exe is currently running in this folder. Close WATT and finish any active tasks before upgrading.';
end;

function NormalizePathEntry(const Value: String): String;
begin
  Result := Trim(Value);
  while (Length(Result) > 3) and (Result[Length(Result)] = '\') do
    Delete(Result, Length(Result), 1);
  Result := Lowercase(Result);
end;

procedure AddDirToUserPath(const Dir: String);
var
  CurrentPath, Remaining, Entry, NormDir, NewPath: String;
  SepPos: Integer;
  Found: Boolean;
begin
  NormDir := NormalizePathEntry(Dir);
  if NormDir = '' then Exit;
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', CurrentPath) then
    CurrentPath := '';
  Found := False;
  Remaining := CurrentPath;
  while Remaining <> '' do
  begin
    SepPos := Pos(';', Remaining);
    if SepPos > 0 then
    begin
      Entry := Copy(Remaining, 1, SepPos - 1);
      Delete(Remaining, 1, SepPos);
    end
    else
    begin
      Entry := Remaining;
      Remaining := '';
    end;
    if NormalizePathEntry(Entry) = NormDir then
    begin
      Found := True;
      Break;
    end;
  end;
  if not Found then
  begin
    NewPath := Trim(CurrentPath);
    if (NewPath <> '') and (NewPath[Length(NewPath)] <> ';') then
      NewPath := NewPath + ';';
    NewPath := NewPath + Dir;
    if RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath) then
      SaveStringToFile(ExpandConstant('{app}\WATT_COMMUNITY_PATH'), '1', False);
  end;
end;

procedure RemoveDirFromUserPath(const Dir: String);
var
  CurrentPath, Remaining, Entry, NormDir, NewPath: String;
  SepPos: Integer;
  Changed: Boolean;
begin
  NormDir := NormalizePathEntry(Dir);
  if NormDir = '' then Exit;
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', CurrentPath) then
    Exit;
  NewPath := '';
  Changed := False;
  Remaining := CurrentPath;
  while Remaining <> '' do
  begin
    SepPos := Pos(';', Remaining);
    if SepPos > 0 then
    begin
      Entry := Copy(Remaining, 1, SepPos - 1);
      Delete(Remaining, 1, SepPos);
    end
    else
    begin
      Entry := Remaining;
      Remaining := '';
    end;
    if NormalizePathEntry(Entry) = NormDir then
    begin
      Changed := True;
    end
    else if Trim(Entry) <> '' then
    begin
      if NewPath <> '' then
        NewPath := NewPath + ';';
      NewPath := NewPath + Entry;
    end;
  end;
  if Changed then
    RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', NewPath);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and (not PortableMode) and WizardIsTaskSelected('addtopath') then
    AddDirToUserPath(ExpandConstant('{app}'));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) and FileExists(ExpandConstant('{app}\WATT_COMMUNITY_PATH')) then
  begin
    RemoveDirFromUserPath(ExpandConstant('{app}'));
    DeleteFile(ExpandConstant('{app}\WATT_COMMUNITY_PATH'));
  end;
end;
