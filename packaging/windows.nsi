Unicode true
!include x64.nsh
Name "Partimage Migration Preview"
OutFile "${OUTPUT}"
InstallDir "$PROGRAMFILES64\Partimage Migration Preview"
RequestExecutionLevel admin
SetCompressor /SOLID lzma
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK "This release requires x64 Windows."
    Abort
  ${EndIf}
FunctionEnd
Section "Partimage"
  SetShellVarContext all
  SetRegView 64
  SetOutPath "$INSTDIR"
  File /r "${PAYLOAD}/*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\Partimage Migration Preview.lnk" "$INSTDIR\partimage-desktop.exe"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PartimageMigrationPreview" "DisplayName" "Partimage Migration Preview"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PartimageMigrationPreview" "UninstallString" '"$INSTDIR\Uninstall.exe"'
SectionEnd
Section "Uninstall"
  SetShellVarContext all
  SetRegView 64
  Delete "$SMPROGRAMS\Partimage Migration Preview.lnk"
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\PartimageMigrationPreview"
  !include "${REMOVE_LIST}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
