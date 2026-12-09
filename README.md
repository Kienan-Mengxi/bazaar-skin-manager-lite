# 大巴扎Mod皮肤管理器

轻量级独立便携版《The Bazaar》皮肤管理器，提供**在线皮肤库一键下载**、**拖拽自定义替换角色**、**分场景动态立绘与 3D 动态头像实时预览调节**、**语音自由编排**、**极速增量安装**与**一键还原**。

> - **管理器下载**：[GitHub Releases（最新版 v2.7.4）](https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases)
> - **在线皮肤库仓库**：[Kienan-Mengxi/bazaar-skin-packs](https://github.com/Kienan-Mengxi/bazaar-skin-packs)（[查看全部 25 款明日方舟动态皮肤包 `skins-v2`](https://github.com/Kienan-Mengxi/bazaar-skin-packs/releases/tag/skins-v2) — 管理器内可直接一键加速下载，也支持手动下载 `.zip` 拖入导入）

## 核心特性

- **内置「在线皮肤库」（国内加速 + 一键下载导入）**：顶部点击「在线皮肤库」即可直接浏览、搜索并排队批量下载来自 [bazaar-skin-packs](https://github.com/Kienan-Mengxi/bazaar-skin-packs) 的最新社区全动态皮肤包（默认开启国内多节点镜像加速，失败自动回退 GitHub 直连，全程强制 SHA-256 哈希校验），支持一键更新已有皮肤并保留个人坐标/语音配置，也支持自定义皮肤源 URL。
- **1/4 角色栏 + 3/4 皮肤库拖拽主界面**：左侧纵向陈列 8 位英雄圆角角色格（含嵌套空置槽位与一键安装/还原按钮），右侧以圆角卡片网格展示皮肤库；支持将右侧皮肤直接拖入左侧角色格绑定（拖入已有皮肤的角色格自动替换并将旧皮肤退回右侧），也支持将已绑定皮肤拖回右侧取消绑定或拖至其他角色格换位。
- **60fps 流畅动效与右键快捷管理**：内置组件池零重建复用、惯性平滑滚轮滚动、卡片悬停上浮光晕、拖拽弹簧跟随与落位飞入动画；右键任意皮肤卡片或已绑定角色槽即可快速打开「设置（立绘 / 语音）」「导出皮肤包 (.zip)」「取消角色绑定」「删除皮肤」。
- **局内 3D 动态头像（实时预览 + 一键生成 + 自由换背景）**：
  - 内置 `BazaarSpineTrigger v1.6.2` 运行时插件，支持 `256×256` 超采样透明破框精灵表在游戏内流畅循环播放，并在游戏启动时后台异步预热贴图、自动 LRU 释放闲置英雄显存（最多常驻 2 套动画贴图，兼顾秒开与低显存占用），同时自动防止马克/猪猪/黑妹/卡洛克等角色在 PvP 场景下皮肤左右镜像。
  - 在「设置 → 局内头像」中可直接**实时动画预览**动态头像与顶部 3D 破框效果（支持 ⏸ 暂停 / ▶ 播放、自定义更换背景图）。
  - 内置**「从 Spine 生成 3D 动态头像」**一键生成器：任意导入的第三方 Spine 动态皮肤均可自动分离前景人物与背景图层，一键渲染 `1024×1024` 破框静态头像、景深场景背景与 `256×256` 循环动态精灵表。
- **自动消除 Spine 合模线（单次 PMA 校验修复）**：安装时自动检测并修复重复预乘（`a²/a³`）贴图，确保动态立绘接缝边缘完全平滑无黑线。
- **全场景实机坐标标定 + 分场景独立热更新**：
  - 全部 5 个展示场景（**主界面 / 对战开始(PvP) / 进入下一日 / 旅程结算 / 收藏图鉴**）预览锚点与右下角「开始 / PLAY」按钮位置均从实机游戏包精确提取标定。
  - 默认自动拉平游戏在「对战开始(PvP)」「进入下一日」等场景强行放大的原版倍率（仅作用于己方已装 Mod 角色，对手不受影响），各场景均可分别微调偏移与缩放，点击「热更新到游戏」免重装、免重启游戏实时生效。
  - 支持自定义 PvP 开战演出动作（含 `Interact / Special` 随机播放）及一键开关「PvP 仅己方显示」。
- **增量缓存极速多角色安装**：内置内容寻址 Spine Bundle 本地缓存（`data/manager/spine-bundle-cache/`），同时安装多位英雄或修改单个皮肤时，未变更的英雄直接秒级复用已构建缓存，无需重复编解码 UnityFS 资源包。
- **皮肤语音槽位自由配置**：自动扫描皮肤包携带的全部语音文件（含未默认绑定的全量语音库与台词目录），支持为 19 个游戏语音槽位自由单选/多选语音（多选随机播放）、一键试听、清空还原游戏原版及跨角色自动重映射。
- **一键导出诊断日志与安全还原**：顶部支持一键「导出诊断」，自动打包管理器日志、`BepInEx/LogOutput.log`、`BepInEx.cfg`、Unity `Player.log`、触发器配置与环境摘要 `.zip` 方便排查问题；内置 `BazaarSkinManager.Runtime v1.5.8` 安全扫描与 NTFS 权限自动修复（即使以管理员身份运行管理器也不再导致普通权限游戏读取头像/语音受阻）；首次安装自动配置内置官方 `BepInEx 5.4.23.5`，随时可「一键还原」恢复游戏原版。
- **完全独立便携目录**：所有皮肤库、配置、缓存与原版备份全部存放在 `BazaarSkinManagerLite-v<版本号>.exe` 同级的 `data/` 目录中，不与原版 `%LOCALAPPDATA%\BazaarSkinManager` 混用。

## 使用方法

1. 从 [GitHub Releases](https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases) 下载最新版 `BazaarSkinManagerLite-v<版本号>.exe`（或自行打包获取 `dist/BazaarSkinManagerLite-v<版本号>.exe`），放到任意独立文件夹中双击运行。
2. 确认顶部自动识别的《The Bazaar》Steam 游戏目录（如未识别可点击「更改目录」手动选择）。
3. 点击顶部 **「在线皮肤库」** 直接选择下载并导入皮肤（或从 [在线皮肤库仓库](https://github.com/Kienan-Mengxi/bazaar-skin-packs/releases/tag/skins-v2) 手动下载 `.zip` 后直接拖入窗口任意位置完成导入）。
4. 将右侧皮肤卡片拖动至左侧目标角色格完成绑定（拖回右侧可取消绑定，右键卡片可打开设置、导出或删除）。
5. 完全关闭《The Bazaar》游戏后，点击左侧底部的 **「一键安装」** 即可安装所有已绑定的角色皮肤；如需恢复原版点击 **「一键还原」**。

## 从源码开发与打包

```powershell
# 运行自动化测试
.\.venv\Scripts\python.exe -m unittest discover -s .\tests -v

# 编译内置 BepInEx 运行时插件 (BazaarSkinManager.Runtime.dll / BazaarSpineTrigger.dll)
.\build_runtime_plugin.ps1
.\build_trigger_plugin.ps1

# 源码直接启动
.\.venv\Scripts\python.exe .\app.py

# 重新打包单文件 EXE（输出至 dist\BazaarSkinManagerLite-v<版本号>.exe）
.\build_exe.ps1
```
