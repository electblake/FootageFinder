#ifdef TestBuild
#define MyAppName "FootageFinderTest"
#define FaceDir "{localappdata}\FootageFinderTest\buffalo_l"
#else
#define MyAppName "FootageFinder"
#define FaceDir "{%USERPROFILE}\.insightface\models\buffalo_l"
#endif
#define ClapURL "https://huggingface.co/Xenova/clap-htsat-unfused/resolve/c28f2883575e590e04d3146ff0713c2448d691ba"
#define ClapDir "{localappdata}\" + MyAppName + "\clap-c28f2883"
#define MyStageDir "..\build\installer"
#define AppIcon "..\assets\FootageFinder-icon-light.ico"
#define Launcher "{localappdata}\" + MyAppName + "\venv\Scripts\pythonw.exe"
#define SetupKey "Software\electblake\" + MyAppName + "\Setup"

[Setup]
AppId={#MyAppName}.Desktop
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
AppPublisher=electblake
AppPublisherURL=https://github.com/electblake/FootageFinder
DefaultDirName={reg:HKCU\{#SetupKey},Directory|{localappdata}\Programs\{#MyAppName}}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UsePreviousTasks=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
OutputDir=..\dist
OutputBaseFilename={#MyAppName}-Windows-x64-Setup-{#MyAppVersion}
SetupIconFile={#AppIcon}
UninstallDisplayIcon={app}\FootageFinder.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
SetupLogging=yes
ArchiveExtraction=full
ChangesAssociations=yes

[Files]
Source: "..\assets\overlays\*.zip"; DestDir: "{localappdata}\{#MyAppName}\assets\overlays"; Flags: ignoreversion
Source: "{#AppIcon}"; DestDir: "{app}"; DestName: "FootageFinder.ico"; Flags: ignoreversion
Source: "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"; DestDir: "{app}\runtime"; DestName: "python.zip"; ExternalSize: 39200793; Hash: "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"; Flags: external download extractarchive ignoreversion recursesubdirs createallsubdirs
Source: "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"; DestDir: "{#FaceDir}"; DestName: "buffalo_l.zip"; ExternalSize: 341268726; Hash: "80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f"; Excludes: "genderage.onnx,2d106det.onnx,1k3d68.onnx"; Flags: external download extractarchive ignoreversion recursesubdirs createallsubdirs uninsneveruninstall; Check: NeedFaces
Source: "{#ClapURL}/onnx/model_fp16.onnx"; DestDir: "{#ClapDir}"; DestName: "model_fp16.onnx"; ExternalSize: 311602756; Hash: "9ec27913c473d8ce6367cc40376c27b79899248009d8f6f2ad62110abdcf6124"; Flags: external download ignoreversion onlyifdoesntexist
Source: "{#ClapURL}/tokenizer.json"; DestDir: "{#ClapDir}"; DestName: "tokenizer.json"; ExternalSize: 2108774; Hash: "dc239041d98de27ffc3975473a1a23e3db4c937b23c138c38bbc66588bd247e5"; Flags: external download ignoreversion onlyifdoesntexist
Source: "{#MyStageDir}\bootstrap.pyz"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\app-wheel.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "*.lock"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\{#MyWheelName}"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: InstallPackages

[Tasks]
; Set the initial check state before Inno applies command-line task selections.
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"; Check: Preference('desktopicon', True)
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked; Check: not Preference('desktopicon', True)
Name: "startmenuicon"; Description: "Create a &Start Menu shortcut"; GroupDescription: "Shortcuts:"; Check: Preference('startmenuicon', True)
Name: "startmenuicon"; Description: "Create a &Start Menu shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked; Check: not Preference('startmenuicon', True)
Name: "explorer"; Description: "Install in File Explorer"; GroupDescription: "Context menus:"; Check: Preference('explorer', False)
Name: "explorer"; Description: "Install in File Explorer"; GroupDescription: "Context menus:"; Flags: unchecked; Check: not Preference('explorer', False)

[Registry]
; Also remove menus added later from Help, when Setup's checkbox was unchecked.
Root: HKCU; Subkey: "Software\Classes\Directory\shell\{#MyAppName}"; Flags: dontcreatekey uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\{#MyAppName}"; Flags: dontcreatekey uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Drive\shell\{#MyAppName}"; Flags: dontcreatekey uninsdeletekey
; End the argument with a dot so a drive root's trailing backslash cannot escape the closing quote.
Root: HKCU; Subkey: "Software\Classes\Directory\shell\{#MyAppName}"; ValueType: string; ValueData: "Open in {#MyAppName}"; Flags: uninsdeletekey; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Directory\shell\{#MyAppName}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\FootageFinder.ico"""; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Directory\shell\{#MyAppName}\command"; ValueType: string; ValueData: """{#Launcher}"" -I -m footagefinder ""%1\."""; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\{#MyAppName}"; ValueType: string; ValueData: "Open in {#MyAppName}"; Flags: uninsdeletekey; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\{#MyAppName}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\FootageFinder.ico"""; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\{#MyAppName}\command"; ValueType: string; ValueData: """{#Launcher}"" -I -m footagefinder ""%V\."""; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Drive\shell\{#MyAppName}"; ValueType: string; ValueData: "Open in {#MyAppName}"; Flags: uninsdeletekey; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Drive\shell\{#MyAppName}"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\FootageFinder.ico"""; Check: InstallExplorer
Root: HKCU; Subkey: "Software\Classes\Drive\shell\{#MyAppName}\command"; ValueType: string; ValueData: """{#Launcher}"" -I -m footagefinder ""%1\."""; Check: InstallExplorer

[Icons]
Name: "{app}\{#MyAppName}"; Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; WorkingDir: "{app}"; IconFilename: "{app}\FootageFinder.ico"; AppUserModelID: "electblake.{#MyAppName}"; Check: Installed
Name: "{autoprograms}\{#MyAppName}"; Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; WorkingDir: "{app}"; IconFilename: "{app}\FootageFinder.ico"; AppUserModelID: "electblake.{#MyAppName}"; Tasks: startmenuicon; Check: Installed
Name: "{autodesktop}\{#MyAppName}"; Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; WorkingDir: "{app}"; IconFilename: "{app}\FootageFinder.ico"; AppUserModelID: "electblake.{#MyAppName}"; Tasks: desktopicon; Check: Installed

[Run]
Filename: "{win}\explorer.exe"; Parameters: """{app}\{#MyAppName}.lnk"""; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent; Check: Installed

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\venv"
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\model-runtime"
Type: filesandordirs; Name: "{app}\runtime"

[Code]
const
  InstallingPrefix = 'Installing collected packages:';

var
  Backend: TInputOptionWizardPage;
  Builds: array[0..4] of String;
  BootstrapExitCode: Integer;
  ActivityLabel: TNewStaticText;
  PackageProgress: TNewProgressBar;
  DownloadName: String;
  Packages: TArrayOfString;

procedure AddCuda(const Version, Build: String);
var
  Home, Path, Suffix, Toolkit, Caption: String;
begin
  Home := RemoveBackslashUnlessRoot(GetEnv('CUDA_HOME'));
  Path := RemoveBackslashUnlessRoot(GetEnv('CUDA_PATH'));
  Suffix := Version;
  StringChangeEx(Suffix, '.', '_', True);
  Toolkit := GetEnv('CUDA_PATH_V' + Suffix);
  Caption := 'CUDA ' + Version;
  if Build = 'cu130' then
    Caption := Caption + ' (export and inference)'
  else
    Caption := Caption + ' (export only)';
  if ((ExtractFileName(Home) = 'v' + Version) and FileExists(Home + '\bin\nvcc.exe')) or
     ((ExtractFileName(Path) = 'v' + Version) and FileExists(Path + '\bin\nvcc.exe')) or
     ((Toolkit <> '') and FileExists(Toolkit + '\bin\nvcc.exe')) then
    Caption := Caption + ' (toolkit detected)';
  Builds[Backend.Add(Caption)] := Build;
end;

function Preference(Name: String; Initial: Boolean): Boolean;
var
  Value: Cardinal;
begin
  Result := Initial;
  if RegQueryDWordValue(HKCU, '{#SetupKey}', Name, Value) then
    Result := Value = 1;
end;

procedure InitializeWizard;
var
  Build: String;
  I: Integer;
begin
  Backend := CreateInputOptionPage(wpSelectDir, 'YOLO runtime',
    'Choose a Windows x64 build.',
    'Setup downloads Python, packages, CLAP and InsightFace models for non-commercial research.' + #13#10 +
    'CUDA builds require a compatible NVIDIA driver and several GB of disk space.', True, False);
  Builds[Backend.Add('CPU')] := 'cpu';
  AddCuda('11.8', 'cu118');
  AddCuda('12.6', 'cu126');
  AddCuda('12.8', 'cu128');
  AddCuda('13.0', 'cu130');
  Backend.SelectedValueIndex := 0;
  if RegQueryStringValue(HKCU, '{#SetupKey}', 'Backend', Build) then
    for I := 0 to High(Builds) do
      if Builds[I] = Build then
        Backend.SelectedValueIndex := I;
end;

function NeedFaces: Boolean;
begin
  Result := not (FileExists(ExpandConstant('{#FaceDir}\det_10g.onnx')) and
                 FileExists(ExpandConstant('{#FaceDir}\w600k_r50.onnx')));
end;

function DownloadSize(Bytes: Int64): String;
begin
  if Bytes < 1048576 then
    Result := IntToStr(Bytes div 1024) + ' KiB'
  else
    Result := IntToStr(Bytes div 1048576) + ' MiB';
end;

procedure ShowPackageProgress(Count: Integer);
var
  Total: Integer;
begin
  Total := GetArrayLength(Packages);
  PackageProgress.Style := npbstNormal;
  PackageProgress.Position := Count * 100 div Total;
  if Count < Total then
    WizardForm.FilenameLabel.Caption := Format('Installing %s - %d of %d packages complete', [Trim(Packages[Count]), Count, Total])
  else
    WizardForm.FilenameLabel.Caption := Format('Installed %d packages', [Total]);
end;

procedure PackageOutput(const S: String; const Error, FirstLine: Boolean);
var
  Line, Step, SizeText: String;
  Split, Count, Percent: Integer;
  Current, Total: Int64;
begin
  Log(S);
  Line := Trim(S);
  if Pos('@step ', Line) = 1 then
  begin
    Step := Copy(Line, 7, 1);
    WizardForm.StatusLabel.Caption := 'Step ' + Step + ' of 5 - ' + Copy(Line, 9, MaxInt);
    WizardForm.FilenameLabel.Caption := '';
    ActivityLabel.Caption := '';
    SetArrayLength(Packages, 0);
    PackageProgress.Style := npbstMarquee;
  end
  else if Pos('@activity ', Line) = 1 then
  begin
    Delete(Line, 1, 10);
    Split := Pos(' ', Line);
    Count := StrToInt(Copy(Line, 1, Split - 1));
    ActivityLabel.Caption := 'Elapsed time: ' + Copy(Line, Split + 1, MaxInt);
    if GetArrayLength(Packages) > 0 then
      ShowPackageProgress(Count);
  end
  else if Pos('Progress ', Line) = 1 then
  begin
    { A CUDA wheel can exceed 2 GiB. pip reports byte counts. }
    Split := Pos(' of ', Line);
    Current := StrToInt64(Copy(Line, 10, Split - 10));
    Total := StrToInt64(Copy(Line, Split + 4, MaxInt));
    SizeText := DownloadSize(Current);
    if Total > 0 then
    begin
      Percent := (Current * 100) div Total;
      PackageProgress.Style := npbstNormal;
      PackageProgress.Position := Percent;
      SizeText := SizeText + ' of ' + DownloadSize(Total) + ' (' + IntToStr(Percent) + '%)';
    end;
    WizardForm.FilenameLabel.Caption := DownloadName + ' - ' + SizeText;
  end
  else if Pos('Downloading ', Line) = 1 then
  begin
    StringChangeEx(Line, '/', '\', True);
    Line := ExtractFileName(Copy(Line, 13, MaxInt));
    DownloadName := 'Downloading ' + Copy(Line, 1, Pos('-', Line) - 1);
    WizardForm.FilenameLabel.Caption := DownloadName;
    PackageProgress.Style := npbstMarquee;
  end
  else if Pos(InstallingPrefix, Line) = 1 then
  begin
    Delete(Line, 1, Length(InstallingPrefix));
    Packages := StringSplit(Line, [','], stAll);
    ShowPackageProgress(0);
  end
  else if Pos('Successfully installed ', Line) = 1 then
    ShowPackageProgress(GetArrayLength(Packages))
  else if (Pos('Collecting ', Line) = 1) or (Pos('Using cached ', Line) = 1) or
          (Pos('Requirement already satisfied:', Line) = 1) then
  begin
    WizardForm.FilenameLabel.Caption := Line;
    PackageProgress.Style := npbstMarquee;
  end;
end;

procedure InstallPackages;
begin
  WizardForm.ProgressGauge.Hide;
  PackageProgress := TNewProgressBar.Create(WizardForm);
  PackageProgress.Parent := WizardForm.ProgressGauge.Parent;
  PackageProgress.SetBounds(WizardForm.ProgressGauge.Left, WizardForm.ProgressGauge.Top,
    WizardForm.ProgressGauge.Width, WizardForm.ProgressGauge.Height);
  PackageProgress.Max := 100;
  PackageProgress.Style := npbstMarquee;
  ActivityLabel := TNewStaticText.Create(WizardForm);
  ActivityLabel.Parent := PackageProgress.Parent;
  ActivityLabel.AutoSize := True;
  ActivityLabel.Left := PackageProgress.Left;
  ActivityLabel.Top := PackageProgress.Top + PackageProgress.Height + ScaleY(8);
  WizardForm.StatusLabel.Caption := 'Preparing application packages...';
  WizardForm.FilenameLabel.Caption := '';
  ExecAndLogOutput(ExpandConstant('{app}\runtime\tools\python.exe'),
    '-I "' + ExpandConstant('{app}\bootstrap.pyz') + '" {#MyAppName} ' + Builds[Backend.SelectedValueIndex],
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, BootstrapExitCode, @PackageOutput);
  ActivityLabel.Hide;
  PackageProgress.Hide;
  WizardForm.FilenameLabel.Caption := '';
  WizardForm.ProgressGauge.Show;
end;

function Installed: Boolean;
begin
  Result := BootstrapExitCode = 0;
end;

function InstallExplorer: Boolean;
begin
  Result := Installed and (WizardIsTaskSelected('explorer') or
    RegKeyExists(HKCU, 'Software\Classes\Directory\shell\{#MyAppName}\command'));
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := BootstrapExitCode;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssDone) and Installed then
  begin
    RegWriteStringValue(HKCU, '{#SetupKey}', 'Directory', ExpandConstant('{app}'));
    RegWriteStringValue(HKCU, '{#SetupKey}', 'Backend', Builds[Backend.SelectedValueIndex]);
    RegWriteDWordValue(HKCU, '{#SetupKey}', 'desktopicon', Ord(WizardIsTaskSelected('desktopicon')));
    RegWriteDWordValue(HKCU, '{#SetupKey}', 'startmenuicon', Ord(WizardIsTaskSelected('startmenuicon')));
    RegWriteDWordValue(HKCU, '{#SetupKey}', 'explorer', Ord(WizardIsTaskSelected('explorer')));
    if not WizardSilent and (WizardForm.RunList.Items.Count = 1) then
      RegWriteDWordValue(HKCU, '{#SetupKey}', 'Launch', Ord(WizardForm.RunList.Checked[0]));
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and Installed and not WizardSilent and
     (WizardForm.RunList.Items.Count = 1) then
    WizardForm.RunList.Checked[0] := Preference('Launch', True);
  if (CurPageID = wpFinished) and not Installed then
  begin
    WizardForm.FinishedHeadingLabel.Caption := 'Installation failed';
    WizardForm.FinishedLabel.Caption := 'Python exit code: ' + IntToStr(BootstrapExitCode) + #13#10 + ExpandConstant('{log}');
  end;
end;
