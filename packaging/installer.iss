#ifdef TestBuild
#define MyAppName "FootageFinderTest"
#define FaceDir "{localappdata}\FootageFinderTest\buffalo_l"
#else
#define MyAppName "FootageFinder"
#define FaceDir "{%USERPROFILE}\.insightface\models\buffalo_l"
#endif
#define MyStageDir "..\build\installer"
#define AppIcon "..\assets\FootageFinder-icon-light.ico"
#define Launcher "{localappdata}\" + MyAppName + "\venv\Scripts\pythonw.exe"

[Setup]
AppId={#MyAppName}.Desktop
AppName={#MyAppName}
AppVersion={#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
AppPublisher=electblake
AppPublisherURL=https://github.com/electblake/FootageFinder
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
UsePreviousTasks=no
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

[Files]
Source: "{#AppIcon}"; DestDir: "{app}"; DestName: "FootageFinder.ico"; Flags: ignoreversion
Source: "https://api.nuget.org/v3-flatcontainer/python/3.12.10/python.3.12.10.nupkg"; DestDir: "{app}\runtime"; DestName: "python.zip"; ExternalSize: 39200793; Hash: "0eb85c2dfccccf1b17352de4c397f69194035b7d37149eacc16f1147d93de3b8"; Flags: external download extractarchive ignoreversion recursesubdirs createallsubdirs
Source: "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"; DestDir: "{#FaceDir}"; DestName: "buffalo_l.zip"; ExternalSize: 341268726; Hash: "80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f"; Excludes: "genderage.onnx,2d106det.onnx,1k3d68.onnx"; Flags: external download extractarchive ignoreversion recursesubdirs createallsubdirs uninsneveruninstall; Check: NeedFaces
Source: "{#MyStageDir}\bootstrap.pyz"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\app-wheel.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "*.lock"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MyStageDir}\{#MyWheelName}"; DestDir: "{app}"; Flags: ignoreversion; AfterInstall: InstallPackages

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startmenuicon"; Description: "Create a &Start Menu shortcut"; GroupDescription: "Shortcuts:"

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; WorkingDir: "{app}"; IconFilename: "{app}\FootageFinder.ico"; AppUserModelID: "electblake.{#MyAppName}"; Tasks: startmenuicon; Check: Installed
Name: "{autodesktop}\{#MyAppName}"; Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; WorkingDir: "{app}"; IconFilename: "{app}\FootageFinder.ico"; AppUserModelID: "electblake.{#MyAppName}"; Tasks: desktopicon; Check: Installed

[Run]
Filename: "{#Launcher}"; Parameters: "-I -m footagefinder"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent; Check: Installed

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\venv"
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\model-runtime"
Type: filesandordirs; Name: "{app}\runtime"

[Code]
var
  Backend: TInputOptionWizardPage;
  Builds: array[0..4] of String;
  BootstrapExitCode: Integer;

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
  if ((ExtractFileName(Home) = 'v' + Version) and FileExists(Home + '\bin\nvcc.exe')) or
     ((ExtractFileName(Path) = 'v' + Version) and FileExists(Path + '\bin\nvcc.exe')) or
     ((Toolkit <> '') and FileExists(Toolkit + '\bin\nvcc.exe')) then
    Caption := Caption + ' (toolkit detected)';
  Builds[Backend.Add(Caption)] := Build;
end;

procedure InitializeWizard;
begin
  Backend := CreateInputOptionPage(wpSelectDir, 'PyTorch for YOLO export',
    'Choose one Windows x64 build. Media analysis uses ONNX Runtime on CPU.',
    'Setup downloads Python, packages and InsightFace models for non-commercial research.' + #13#10 +
    'CUDA builds require a compatible NVIDIA driver and several GB of disk space.', True, False);
  Builds[Backend.Add('CPU')] := 'cpu';
  AddCuda('11.8', 'cu118');
  AddCuda('12.6', 'cu126');
  AddCuda('12.8', 'cu128');
  AddCuda('13.0', 'cu130');
  Backend.SelectedValueIndex := 0;
end;

function NeedFaces: Boolean;
begin
  Result := not (FileExists(ExpandConstant('{#FaceDir}\det_10g.onnx')) and
                 FileExists(ExpandConstant('{#FaceDir}\w600k_r50.onnx')));
end;

procedure InstallPackages;
begin
  WizardForm.StatusLabel.Caption := 'Installing application packages and PyTorch. This can take several minutes.';
  ExecAndLogOutput(ExpandConstant('{app}\runtime\tools\python.exe'),
    '-I "' + ExpandConstant('{app}\bootstrap.pyz') + '" {#MyAppName} ' + Builds[Backend.SelectedValueIndex],
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, BootstrapExitCode, nil);
end;

function Installed: Boolean;
begin
  Result := BootstrapExitCode = 0;
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := BootstrapExitCode;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and not Installed then
  begin
    WizardForm.FinishedHeadingLabel.Caption := 'Installation failed';
    WizardForm.FinishedLabel.Caption := 'Python exit code: ' + IntToStr(BootstrapExitCode) + #13#10 + ExpandConstant('{log}');
  end;
end;
