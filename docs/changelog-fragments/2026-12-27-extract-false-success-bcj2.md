## 解压假成功修复：BCJ2 解不开如实失败，隔离区不入库

- BCJ2 .7z 在没有外部 7-Zip 时清单列得出、内容解不出，以前解压任务报 done、files=[]，带部署还误报目标目录不存在；现在任务如实 failed，错误带诊断码（unsupported_method）、人话原因和下一步（装官方 7-Zip），不部署。空包（解出零文件）和内层包失败同样不再报 done。
- extracted/.quarantine（解压失败残留）不能再被部署为游戏（quarantine_not_deployable），空目录/只有隔离区残留的目录也不能入库；游戏目录里嵌的隔离区部署时不再跟着复制进游戏区。
- BCJ2 是否随包带 7zzs 仍等 Sato 拍板，本次没有打包外部工具。
