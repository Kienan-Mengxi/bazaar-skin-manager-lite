<div align="center">

<img src="docs/images/logo.png" width="104" alt="Bazaar Skin Manager Lite Logo" />

# 大巴扎 Mod 皮肤管理器

### Bazaar Skin Manager Lite

轻量级独立便携版《The Bazaar》皮肤与语音管理工具  
**在线皮肤库国内加速 · 8 英雄多槽拖拽换肤 · 原生 Spine 动态立绘与 3D 破框头像 · 19 槽位按皮肤精准语音**

<p>
  <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/latest">
    <img src="https://img.shields.io/github/v/release/Kienan-Mengxi/bazaar-skin-manager-lite?style=flat-square&color=2f81f7&label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC" alt="Latest Release" />
  </a>
  <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases">
    <img src="https://img.shields.io/github/downloads/Kienan-Mengxi/bazaar-skin-manager-lite/total?style=flat-square&color=2ea44f&label=%E6%80%BB%E4%B8%8B%E8%BD%BD%E9%87%8F" alt="Downloads" />
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows-0078D6?style=flat-square&logo=windows" alt="Windows" />
  <a href="https://github.com/Kienan-Mengxi/bazaar-skin-packs">
    <img src="https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E7%9A%AE%E8%82%A4%E5%BA%93-40%2B%20%E5%8A%A8%E6%80%81%E7%9A%AE%E8%82%A4-e85d9e?style=flat-square" alt="Online Skin Packs" />
  </a>
  <a href="#community">
    <img src="https://img.shields.io/badge/QQ%E4%BA%A4%E6%B5%81%E7%BE%A4-1139572470-12B7F5?style=flat-square&logo=tencentqq&logoColor=white" alt="QQ 交流群 1139572470" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-MIT-f0b429?style=flat-square" alt="MIT License" />
  </a>
</p>

<p>
  <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/latest">
    <img src="https://img.shields.io/badge/%E2%AC%87_%E4%B8%8B%E8%BD%BD%E6%9C%80%E6%96%B0%E7%89%88%E7%AE%A1%E7%90%86%E5%99%A8-2ea44f?style=for-the-badge" alt="Download Manager" />
  </a>
  &nbsp;
  <a href="https://github.com/Kienan-Mengxi/bazaar-skin-packs">
    <img src="https://img.shields.io/badge/%F0%9F%8E%A8_%E6%B5%8F%E8%A7%88%E5%9C%A8%E7%BA%BF%E7%9A%AE%E8%82%A4%E5%BA%93-6f42c1?style=for-the-badge" alt="Browse Skin Packs" />
  </a>
  &nbsp;
  <a href="https://pan.quark.cn/s/f546f6fae84e">
    <img src="https://img.shields.io/badge/%E2%98%81%EF%B8%8F_%E5%A4%87%E7%94%A8%E5%A4%B8%E5%85%8B%E7%BD%91%E7%9B%98_(%E6%8F%90%E5%8F%96%E7%A0%81_KZKp)-0078D6?style=for-the-badge" alt="备用夸克网盘下载" />
  </a>
</p>

<p>
  <a href="#preview">效果预览</a> ·
  <a href="#features">核心亮点</a> ·
  <a href="#quick-start">快速上手</a> ·
  <a href="#faq">常见问题</a> ·
  <a href="#community">交流群与反馈</a> ·
  <a href="#development">源码开发</a>
</p>

</div>

> [!TIP]
> **备用网盘下载**：若通过 GitHub 下载软件或皮肤包缓慢，可使用备用夸克网盘链接：<https://pan.quark.cn/s/f546f6fae84e> ｜ 提取码：**`KZKp`**

---

<a id="preview"></a>
## 🖼️ 界面与效果预览

### 管理器软件界面

<p align="center">
  <img src="docs/images/ui-main.png" alt="大巴扎 Mod 皮肤管理器主界面" />
  <br />
  <b>🎨 1/4 英雄多槽列表 + 3/4 皮肤卡片网格，支持 60fps 丝滑拖拽绑定与复用</b>
</p>

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/ui-online-store.png" alt="内置在线皮肤库" />
      <br />
      <b>🌐 内置在线皮肤库（国内加速 · 40 款全动态皮肤一键下载）</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/ui-scene-editor.png" alt="5 场景实机坐标标定与皮肤设置" />
      <br />
      <b>🎯 5 场景实机坐标标定、PvP 开战演出与免重启热更新</b>
    </td>
  </tr>
</table>

### 局内 3D 破框动态头像

<p align="center">
  <img src="docs/images/avatar-3d-showcase.gif" alt="局内 3D 破框动态头像实时预览" />
</p>

### 实机全场景原生 Spine 动态效果

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/ingame-main-menu.jpg" alt="主界面动态立绘实机效果" />
      <br />
      <b>🏠 主界面原生 Spine 动态立绘</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/ingame-pvp-intro.jpg" alt="PvP 对战开场实机效果" />
      <br />
      <b>⚔️ PvP 对战开场演出（仅己方生效）</b>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/ingame-next-day.jpg" alt="进入下一日场景实机效果" />
      <br />
      <b>🌙 进入下一日分场景倍率自动归一化</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/ingame-hero-pepe.jpg" alt="8 英雄跨角色自由换肤效果" />
      <br />
      <b>🎭 8 位英雄跨角色 / 多原版皮肤槽自由换肤</b>
    </td>
  </tr>
</table>

---

<a id="features"></a>
## ✨ 核心亮点

| 功能模块 | 亮点说明 |
| :--- | :--- |
| 🌐 **内置在线皮肤库** | 直连 [bazaar-skin-packs](https://github.com/Kienan-Mengxi/bazaar-skin-packs)（`40+` 款动态皮肤，亦支持 [网页版图鉴](https://kienan-mengxi.github.io/bazaar-skin-packs/)），默认国内多节点镜像加速 + SHA-256 校验，支持搜索、排队批量下载、一键更新并保留个人配置及自定义皮肤源。 |
| 🧩 **多皮肤槽与跨角色复用** | 左侧 8 位英雄槽均支持点击「`+ 皮肤`」添加该英雄的其他原版皮肤子槽（自动同步账号**已拥有皮肤**并置顶标记官方中文名与缩略图），单套皮肤可同时拖给多个角色或槽位复用，游戏衣柜随时切换。 |
| 🧊 **局内 3D 动态头像** | 支持实时动画预览（播放 / 暂停）与自定义换背景；内置「**从 Spine 生成 3D 动态头像**」一键生成器，自动分离前景人物与景深背景并渲染 `256×256` 循环破框精灵表。 |
| 🎬 **5 场景标定与热更新** | 精确标定主界面、对战开始（PvP）、进入下一日、旅程结算、收藏图鉴 5 大实机场景；自动拉平原版场景放大倍率、支持自定义 PvP 开战动作、防镜像修正与免重启游戏实时热更新。 |
| 🔊 **19 槽位语音自由编排** | 自动扫描皮肤包全量语音与台词库，支持 19 个游戏语音槽位单选 / 多选随机播放、一键试听、跨角色重映射与清空还原原版，且局内与衣柜切皮**严格按当前装备皮肤同步切换语音**。 |

<details>
<summary>🔧 <b>展开查看底层技术细节（PMA 合模线修复 / 显存 LRU / VFX 防残留 / NTFS 权限自愈等）</b></summary>
<br />

- **自动消除 Spine 合模线（单次 PMA 校验修复）**：安装时自动检测并修复重复预乘（`a²/a³`）贴图，确保动态立绘接缝边缘完全平滑无黑线。
- **全游戏 176 款原版皮肤深度兼容**：安装时自动测量目标皮肤 `MainMenu` 完整缩放链并归一化补偿，统一改写 `idle` 动画循环，同时深度停用原版皮肤自带 VFX 粒子子树并在运行时拦截 `SkinEdit.SetVFX`，避免换肤后出现体积异常、静止不动或原版粒子残留。
- **低显存动态贴图引擎（`BazaarSpineTrigger v1.6.6`）**：游戏启动时后台异步预热贴图，内置自动 LRU 显存释放（最多常驻 2 套动画贴图，兼顾秒开与低显存占用），同时自动修正马克 / 猪猪 / 黑妹 / 卡洛克等角色在 PvP 场景下的立绘镜像反转。
- **按皮肤精准语音路由与权限自愈（`BazaarSkinManager.Runtime v1.6.3` + `BepInEx 5.4.23.5`）**：严格按当前装备的原版皮肤匹配语音包并拦截衣柜 `VOEquipSkin` 换装语音；自动导出账号已拥有皮肤清单；自动修复管理员运行导致的 NTFS 权限异常，并自动检测旧版 Mod 残留引导 Steam 校验。
- **增量缓存与全链路诊断**：基于 `data/manager/spine-bundle-cache/` 复用未变更角色的 UnityFS 构建结果；顶部「导出诊断」一键打包管理器日志、`BepInEx/LogOutput.log`、`BepInEx.cfg`、Unity `Player.log` 与触发器配置 `.zip`。

</details>

---

<a id="quick-start"></a>
## 🚀 快速上手

1. **下载运行** — 前往 [GitHub Releases](https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/latest) 下载最新版 `BazaarSkinManagerLite-v<版本号>.exe`（若下载缓慢可使用 [备用夸克网盘](https://pan.quark.cn/s/f546f6fae84e)，提取码：`KZKp`），放入任意独立文件夹双击运行。
2. **确认路径** — 核对顶部自动识别的《The Bazaar》Steam 游戏目录（若未识别可点击「更改目录」手动指定）。
3. **获取皮肤** — 点击顶部 **「在线皮肤库」** 一键加速下载并导入，或从 [bazaar-skin-packs](https://github.com/Kienan-Mengxi/bazaar-skin-packs)（或 [最新 Release](https://github.com/Kienan-Mengxi/bazaar-skin-packs/releases/latest)）手动下载 `.zip` 皮肤包直接拖入窗口任意位置导入。
4. **拖拽配置** — 将右侧皮肤卡片拖至左侧目标英雄槽完成绑定（点击「`+ 皮肤`」可为同一英雄扩展更多原版皮肤子槽）；右键卡片可进入立绘 / 3D 头像 / 语音高级设置。
5. **一键安装** — 点击左侧底部 **「一键安装」** 即可生效；如需恢复游戏原版，点击 **「一键还原」** 即可完整回退。

> [!WARNING]
> 点击 **「一键安装」** 或 **「一键还原」** 前，请确保已**完全关闭《The Bazaar》游戏进程**；安装完成后若仅微调各场景立绘坐标与缩放，可直接使用 **「热更新到游戏」** 免重装、免重启实时生效。

> [!TIP]
> 首次安装并进入一次游戏后，内置运行时插件会自动同步你当前账号**已拥有的全部英雄皮肤**。之后在管理器内点击英雄卡片的「`+ 皮肤`」，即可直接勾选「仅显示已拥有」快速添加子槽位，在游戏衣柜内随时切换多套自定义皮肤！

---

<a id="faq"></a>
## ❓ 常见问题

<details>
<summary><b>1. 下载运行 EXE 时遇到 Windows SmartScreen 或杀毒软件提示怎么办？</b></summary>
<br />
本项目为开源免费的 PyInstaller 单文件便携打包程序，未购买商业代码签名证书，部分安全软件可能出现误报。请核对下载地址确为本仓库 <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases">GitHub Releases</a>，必要时点击「更多信息 → 仍要运行」或将程序目录加入白名单；也可直接参考下方「源码开发」自行运行或打包。
</details>

<details>
<summary><b>2. 游戏版本更新后皮肤失效，或安装时提示旧版 Mod 残留怎么办？</b></summary>
<br />
《The Bazaar》大版本更新可能会覆盖部分游戏资源包。此时在 Steam 中右键游戏执行「属性 → 已安装文件 → 验证游戏文件的完整性」，待校验完成后重新打开管理器点击 <b>「一键安装」</b> 即可恢复全部皮肤与配置（原有绑定与坐标不会丢失）。
</details>

<details>
<summary><b>3. 安装后游戏中没有生效或遇到异常怎么反馈？</b></summary>
<br />
请点击管理器顶部的 <b>「导出诊断」</b>，程序会自动收集管理器日志、BepInEx 日志、Unity 日志与当前配置生成 <code>.zip</code> 诊断包，将其附在 <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/issues">GitHub Issues</a> 中并简述复现步骤即可快速定位。
</details>

<details>
<summary><b>4. 所有数据都存在哪里？会污染系统目录吗？</b></summary>
<br />
完全绿色便携。所有皮肤库、个人配置、构建缓存与游戏原版备份均存放在 <code>BazaarSkinManagerLite-v&lt;版本号&gt;.exe</code> 同级的 <code>data/</code> 目录中，不写入注册表，也不与 <code>%LOCALAPPDATA%\BazaarSkinManager</code> 混用。
</details>

---

<a id="community"></a>
## 💬 交流群与问题反馈

使用过程中遇到任何安装、换肤、语音异常，或有使用咨询与皮肤许愿，欢迎直接加入官方软件 QQ 群交流：

<table>
  <tr>
    <td align="center" width="210">
      <img src="docs/images/qq-group-qr.png" width="180" alt="大巴扎 Mod 皮肤管理器 QQ 交流群二维码（1139572470）" />
    </td>
    <td>
      <b>📌 软件官方 QQ 交流群：<code>1139572470</code></b><br /><br />
      <ul>
        <li>🛠️ <b>使用答疑与故障排查</b>：安装报错、游戏更新失效、权限或路径问题实时协助</li>
        <li>🎨 <b>皮肤许愿与更新通知</b>：第一时间获取新皮肤发布与管理器版本动态</li>
        <li>🐛 <b>复杂 Bug 长期追踪</b>：若需附带「导出诊断」压缩包，也欢迎提交至 <a href="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/issues">GitHub Issues</a></li>
      </ul>
      <sub>使用手机 QQ 扫描左侧二维码，或直接搜索群号 <b>1139572470</b> 即可加入</sub>
    </td>
  </tr>
</table>

---

<a id="development"></a>
## 🛠️ 源码开发与构建

<details>
<summary><b>展开查看本地运行、自动化测试与单文件 EXE 打包命令</b></summary>
<br />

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

</details>

---

## 📄 开源协议

本项目基于 [MIT License](LICENSE) 开源发布。内置第三方组件（`BepInEx`、`SpineSkeletonDataConverter`）遵循其各自原有许可协议（详见 `resources/` 下对应声明文件）。
