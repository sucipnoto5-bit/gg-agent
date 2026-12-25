## Unity XUnity 安装计划与安全装卸（SAFETY）

- 新增 `m3_translator/xunity.py`：Unity 后端/位数判定与 BepInEx+XUnity 选包计划；本地官方包安装经 `guarded_write` 备份校验与回滚、卸载按清单 `recycle` 软删并恢复覆盖文件；引擎接口透出只读计划与前端说明行（GUI 一键安装按钮后续切片）。
