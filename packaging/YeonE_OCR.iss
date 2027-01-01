#ifndef AppVersion
#define AppVersion "1.2.106"
#endif
#ifndef SourceDir
  #define SourceDir "..\work\windows-release\dist\YeonE_OCR"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif
; Use the bundled ICO instead of the shell's cached icon for the old executable.
#define InstalledIcon "{app}\_internal\yeone_ocr\assets\YeonE_OCR.ico"

[Setup]
AppId={{CDCDCE06-51D4-4AB5-B44D-B48133508FD9}
AppName=YeonE OCR · 연어OCR
AppVersion={#AppVersion}
AppVerName=연어OCR {#AppVersion}
AppPublisher=YeonE OCR
AppPublisherURL=https://github.com/kyengilam-coder/YeonE_OCR_release
AppSupportURL=https://github.com/kyengilam-coder/YeonE_OCR_release/issues
AppUpdatesURL=https://github.com/kyengilam-coder/YeonE_OCR_release/releases/latest
DefaultDirName={localappdata}\Programs\YeonE_OCR
DefaultGroupName=연어OCR
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17134
OutputDir={#OutputDir}
OutputBaseFilename=YeonE_OCR-{#AppVersion}-Setup-x64
SetupIconFile=..\yeone_ocr\assets\YeonE_OCR.ico
UninstallDisplayIcon={#InstalledIcon}
UninstallDisplayName=연어OCR {#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
CloseApplications=yes
CloseApplicationsFilter=YeonE_OCR.exe
RestartApplications=no
SetupMutex=YeonE.OCR.Setup
VersionInfoVersion={#AppVersion}.0
VersionInfoProductName=YeonE OCR
VersionInfoDescription=YeonE OCR Windows Installer

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕 화면에 바로가기 만들기"; GroupDescription: "바로가기:"; Flags: unchecked
Name: "enginemanager"; Description: "설치 뒤 엔진 관리 열기 (GPU 점검 · 추가 OCR 엔진 내려받기)"; GroupDescription: "OCR 엔진:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Public upstream OTF, installed for the current Windows user without elevation.
; Keep the shared font after uninstall so existing HWP/PDF documents still work.
Source: "..\yeone_ocr\assets\fonts\SourceHanSerifK-Medium.otf"; DestDir: "{autofonts}"; FontInstall: "Source Han Serif K Medium"; Flags: onlyifdoesntexist uninsneveruninstall fontisnttruetype
Source: "..\yeone_ocr\assets\fonts\LICENSE.txt"; DestDir: "{autofonts}"; DestName: "SourceHanSerifK-Medium-LICENSE.txt"; Flags: onlyifdoesntexist uninsneveruninstall
#ifdef PPOCRv6Dir
Source: "{#PPOCRv6Dir}\*"; DestDir: "{app}\tools\ppocrv6"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif

[Icons]
Name: "{group}\연어OCR"; Filename: "{app}\YeonE_OCR.exe"; IconFilename: "{#InstalledIcon}"; WorkingDir: "{userdocs}"; AppUserModelID: "YeonE.OCR.Desktop"
Name: "{autodesktop}\연어OCR"; Filename: "{app}\YeonE_OCR.exe"; IconFilename: "{#InstalledIcon}"; WorkingDir: "{userdocs}"; Tasks: desktopicon; AppUserModelID: "YeonE.OCR.Desktop"

[Run]
; 큰 엔진·가중치는 설치파일에 넣지 않는다. 고르면 앱의 [엔진 관리] 창이 열려 사용자가 직접 내려받는다.
Filename: "{app}\YeonE_OCR.exe"; Description: "연어OCR 실행"; Flags: nowait postinstall skipifsilent; Tasks: not enginemanager
Filename: "{app}\YeonE_OCR.exe"; Parameters: "--open-engine-manager"; Description: "연어OCR 실행 · 엔진 관리 열기"; Flags: nowait postinstall skipifsilent; Tasks: enginemanager
