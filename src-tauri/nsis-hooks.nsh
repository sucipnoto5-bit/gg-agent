; GG-Agent NSIS 安装钩子（Tauri bundle.windows.nsis.installerHooks 引用）
; 问题：覆盖安装更新 exe 内嵌图标后，Windows 按路径缓存快捷方式图标，
; 桌面/开始菜单快捷方式仍显示旧图标（2026-12-24 真机发现）。
; 方案：安装完成后广播 SHCNE_ASSOCCHANGED 强制 shell 重建图标缓存。

!macro NSIS_HOOK_POSTINSTALL
  ; SHChangeNotify(SHCNE_ASSOCCHANGED=0x08000000, 0, NULL, NULL)
  System::Call "shell32::SHChangeNotify(i 0x08000000, i 0, i 0, i 0)"
  ; 双保险：ie4uinit 刷新用户级图标缓存
  Exec 'ie4uinit.exe -show'
!macroend
