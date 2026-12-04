# 蓝羽 · 九阴资源包工具（Python 重构版）

对旧软件 **“蓝羽 Pack TooL v1.8”** 的完整解析与重写。

旧程序是 2013 年的 32 位 Windows 程序，用 **易语言** 编写、**ASProtect 加壳**，
在 Windows 10 / 11 上经常报错或被拦截。本项目用 **纯 Python 3 + Tkinter** 重新实现，
在 Windows 10 / 11 64 位系统上原生运行，**不需要任何 C++ 组件或第三方 DLL**。

> 真实客户端的多数 `.package` 索引区被流加密；解密函数在客户端自带的
> `bin64\fxpackage.dll` 里，工具会按需把它加载到自己的进程后调用，
> **不注入游戏、不修改 DLL**。找不到这个文件时，只能打开未加密索引的包。

> 仅供学习与个人娱乐使用，请勿用于商业用途。修改游戏客户端前请务必备份。

> 后续开发说明、真实客户端校验清单与未完成事项见仓库根目录 [`AGENT.md`](../AGENT.md)。

---

## 功能

### 资源包管理
- 打开 `.package` / `.patch` 资源包（PCK0 格式），秒读文件列表；
  自动处理真实客户端的加密索引（调用客户端自带 `fxpackage.dll`）
- 列表显示：名称、类型、修改时间、原始大小、压缩后大小、压缩率
- 按名称 / 大小 / 时间 / 压缩率排序，支持实时搜索过滤
- **一键解压**：解包到 `<文件名>.files`，自动生成 `.BAK` 备份与 `配置.LYS`
- **解压选中**：只导出选中的若干文件
- **打包文件夹**：把 `<文件名>.files` 重新压缩成 `.package`（沿用原时间戳与条目顺序）
- **另存为**：把当前资源包（含编辑结果）写入新文件，支持覆盖原文件
- 直接编辑资源包：**替换文件 / 添加文件 / 删除条目**，保存后生效
- 内置图片预览：DDS（DXT1/2/3/4/5）、PNG、GIF、JPG、BMP
- 右键菜单：预览、解压、替换、添加、删除、复制内部路径、定位文件

### 一键换装（真实客户端校准版）
还原旧版“换装伴侣”的流程，并按 2026-12 最新客户端的数据结构调整：
- 选择游戏 `res` 目录，自动从 `text.package` / `share.package`
  提取装备数据到 `res\PckData\`；加载前先校验包与数据文件是否齐全
- 数据链路：`equipment.ini` 的 `ArtPack` / `card.ini` 的 `ConfigID`
  → `itemartstatic.ini` 的 `MaleModel` / `FemaleModel` / `Photo`
  → 真实包内 `.xmod` / `.png` 路径
- 中文名优先取 `stringname.idres`（UTF-8 BOM），回退 `equipment.ini` /
  `card.ini` 的 `Name`；例如 `junzi01=清音衫`、`card_item_1693=烟柳任行`
- 筛选栏“性别”：`0=男、1=女、2=通用`，只在类型选为“服装”时显示并生效；
  身份装与风物志服装都只能替换相同性别的外观
- 风物志图标：统一取 `gui\special\card\<段号>.png`（服装/武器/坐骑/饰品都适用），
  极少数旧饰品缺失时回退 `gui\language\chineses\card\<段号>.png`；
  不再用 `itemartstatic` 的段号兜底，避免与武器美术 ID 撞号
- 详情里的“美术编号”显示 `ArtPack / ConfigID`，不是 `.dds` 贴图路径；
  坐骑和风物志服装的贴图在模型目录内按 `_d / _n / _s` 角色匹配，
  因此该栏为空是正常现象
- 详情里的“外观武技”显示该资源关联的外观风格（如“金顶绵掌·莲华”），
  只在“整套外观武技”特效模式下生效；没有映射时显示为空
- 预览图按预览区自适应缩放：小图标会放大，大图会缩小，保持原比例
- 类型筛选：`服装 / 武器 / 坐骑 / 饰品`，左右两侧共用同一套条件；暂不提供“全部”
  （等后续“自由搭配”模式再加入）。筛选栏顺序为“类型 → 性别 → 分类 → 细分”
  - 服装：普通身份装（宗派、势力、隐世、世家、帮会、生活、玩法）、
    特殊身份装与风物志服装
  - 普通身份装以 `ini\ui\attire\attire_origin.ini` 为白名单；不在白名单里的旧身份装
    （如小体型 `s_emei_1_g`）会被隐藏，避免显示成错误的旧名称/图标；
    “玩法”分类取 `ini\form\fashion_suit.ini` 的 `[activity]`
  - 特殊身份装：商城/商店在售、但不属于普通门派/帮会/生活成长线的身份装。
    数据来源为 `share\trade\shop.ini`、`shopsingle*.ini`、
    `share\rule\attributemall\attributemall.ini`、情侣佣兵商店与婚礼喜服表；
    星垂城校服、门派 N 级封武装、帮会等级装、生活职业装仍归普通身份装。
    特殊身份装不受 `attire_origin.ini` 白名单限制，例如冰晖裳、遁入永夜、
    桃花岛、花舞羽衣、青衣阁、刑天身份装、春月柳等都会保留
  - 身份装二级分组：按 `attire_origin.ini` 的段名（`school_* / force_* /
    newschool_* / shijia_*`）区分少林、武当、峨眉、移花宫、西山古墓、慕容世家等；
    中文分组名优先取 `text.package` 的 `interface.idres / phrase.idres`
  - 星垂城宗派校服：从 `fashion_suit.ini` 的宗派段补入 `newXX01..03`
    （少林/武当/峨眉/丐帮/君子堂/唐门/锦衣卫/极乐谷，每派低/中/高 3 套，
    共 24 套），与 `share\trade\shop.ini` 的“星垂城商店”数据一致
  - 身份装列表按“大类 → 门派/势力/世家 → 服装名”排序；同一门派的衣服连续显示，
    三档校服按低→中→高排列，避免不同门派按服装名混排
  - 武器：仅风物志武器，细分单剑、双剑、单刀、双刀、短棍、长棍、匕首、双刺、弓、琴、长斧
  - 坐骑：风物志战马 + 普通坐骑（战马 / 珍兽 / 机关 / 趣味，含鹿、牛、骆驼、
    雕、獒、龟、鲨、虾、轿子、轮椅等）
  - 饰品：风物志饰品（`card.ini` 的 `MainType=5`，`SubType=1..5` 对应
    手部、腰部、背部、披风、面具）；模型位于 `obj_other.package` 的
    `obj\part\part_waist_*`，`...\composite` 入口按同目录 `composite.ini`
    的 `Model=` 解析；背部 / 手部只写逻辑键（如 `back_37`、`arm_6c`）时，
    再按 `ini\card\<键>.ini` 的 `Model=` 解析。面具没有模型，外观由
    `FaceBuffEffectID` 面部特效实现，界面标注“面部特效”而不是“模型缺失”
- 额外战斗特效：例如冰晶莲华（card 649）的 `light_move_1395` 莲花特效，
  同时来自 `composite.ini -> EffectModel` 和 `actioneffect.xml` 的
  `<EffectItem Name="card649">`。点击“确认修改 / 应用 N 项修改”时会弹窗，
  按每一件资源实际拥有的能力选择处理方式：
  - **跟随卡牌动作**：把 `composite.ini` / `effectmodel.ini` 与
    `card<卡牌ID>` 动作特效一起对齐；需要游戏内启用对应“外观武技书”。
  - **常驻饰品**：只写模型自带的 `EffectModel`，不改 `actioneffect.xml`，
    不依赖外观武技书；特效常驻在饰品骨骼上，不跟战斗动作走，且仅本机可见。
    只有模型目录确实带 `EffectModel` 的资源才提供这一项。
  - **整套外观武技**：把默认技能特效替换成外观武技书的一整套特效。
    风格列表从 `wuji.ini [wuji_skill_waiguan]` 自动发现，外观块按
    `fwz_` 前缀、去门派前缀、数字前补下划线等真实命名习惯匹配；
    弹窗会显示“匹配技能数 / 技能总数 / 特效块数”，部分匹配会标注。
    金顶绵掌·莲华（2005）与谪仙剑法·春翠（2021）已进游戏确认；
    其余自动发现的风格均标注“待验证”。
    该模式允许“当前物品 → 同一物品”，只应用技能特效、不改变当前外观。
    替换仅本机可见，其他玩家 / NPC 使用同一招式时也会变化。
- 外观书与卡牌的绑定优先从客户端数据解析：
  `tool_item.ini` 的 `book_fwz_*` → `WuJiIndex` / `UseCondition`，
  再由 `condition.ini` 的 `CardRec` 取 `Para1` 卡牌 ID；
  例如 `book_fwz_CS_em_jdmz01` → 条件 201790 → `CardRec 649`。
  解析失败时才退回内置映射。
- 注意：冰晶莲华对应“金顶绵掌”的莲华风格还需要游戏内启用“外观武技书”
  （`book_fwz_CS_em_jdmz01` → `WuJiIndex=2005`）。武技启用是角色/服务器状态，
  本工具只修改客户端资源，不能代替在游戏内学习或激活武技。
  常驻饰品与整套外观武技都只能影响本机客户端，不能绕过服务器技能状态。
- 替换规则在界面和批量规划两层校验：身份装不能和风物志服装互转；
  武器必须同类型（单剑不能换成双剑）；服装必须同性别；饰品只与同部位饰品互换
- 风物志服装支持部件选择：`整套 / 仅衣服（衣/裤/鞋） / 仅头部`；
  同一目录里用 `_h / _hs` 区分的头部文件不会在“仅衣服”时被误写入
- 风物志服装可能缺少头部；缺少的部件不会被写入，保留当前头部外观
- 左右两侧分别选择“当前物品”和“改为外观”，带图标缩略图预览
- **重复替换保护**：如果当前物品已经替换成 B，现在要改成 C，工具会提示先恢复
  A（推荐），再执行 A→C。优先加载覆盖层不允许在旧文件替换上直接叠加，
  必须先恢复，保证回滚后回到游戏原始外观。
- **确认修改**：优先加载模式下，所有修改写入 `res\lypack_override.package`，
  原始 `obj_char_*.package` / `ini.package` 等完全不动。按模型部件的文件角色
  收集需要覆盖的文件：`.xmod`、漫反射 / 法线 / 高光贴图（`_d/_n/_s` 与旧版
  `base/s/_h` 互认）、可选 `.mtl`（贴图引用会自动重写，`_h.mtl` 头部材质分别处理）、
  `_physx.chb/.cth`
- 贴图名与模型名不一致时（如 `b_card001` 目录里的 `b_cdcloth001_*.dds`），
  按 mtl 角色 + 部件标记（cloth / pants / helmet）匹配并覆盖；
  目标目录确实没有的贴图按源文件名写入覆盖层
- 武器 `.xmod` 内部直接写贴图文件名（如 `zither_card_003_d.dds`）。
  目标目录没有的文件会按源文件名写进覆盖层；恢复时自动删除这些条目
- 模型可能位于 `obj_char_b.package` / `obj_char_g.package` / `obj_weapon.package` /
  `obj_other.package` / `obj_npc.package`；覆盖层用完整包内路径区分，不再按包
  重写 2~3GB 文件
- **批量修改**：左右选择后点“加入待修改”，可连续加入多件，最后“应用 N 项修改”；
  清单是底部抽屉，点“待修改 N 项”浮出，不挤压主界面
- **已替换记录**：记录并显示哪些装备已被替换成什么（`✓` 标记 + 时间/资源数），
  与待修改清单共用底部抽屉样式，可双击定位、清空记录；记录按 `res` 目录保存在配置文件里
- **恢复这一项**：在替换记录里选中一条，只从 `res\lypack_override.package`
  删除这条记录涉及的条目，其他装备的覆盖内容保持不变；原包不参与写入
- **改回原来 / 恢复到最初状态**：新版覆盖层单独显示为一行，可一键撤销全部覆盖；
  旧版原始备份仍按“服装男 / 服装女 / 武器 / 坐骑 / 模型指向”归类，
  用于恢复 2.2.x 及更早版本留下的文件替换
- **游戏更新检测**：覆盖层不修改官方资源包；游戏更新后原始包保持官方版本，
  覆盖层仍可单独删除或重建。旧版原始备份带版本指纹，检测到更新后需先重建基线
- **运行游戏**：调用客户端 `fxlaunch.exe`
- **游戏运行保护**：确认修改 / 恢复到最初状态前检测游戏进程（`fxgame.exe` / `fxlaunch.exe`
  或游戏根目录下的进程），游戏未完全退出时禁止改写文件

#### 优先加载覆盖层（override）
客户端 `bin64\packages.ini` 按书写顺序加载资源包；实测客户端 `fxpackage.dll`
的 `PackFileSys::LoadConfig` 遇到同名条目时会记录 `file already exists` 并跳过
后面的包，也就是**先加载的包优先**。工具据此把覆盖包放到 `packages.ini` 最前面：

```ini
[lypack_override]
File=res\lypack_override.package

[obj_char_g]
File=res\obj_char_g.package
```

- 覆盖包只包含本次换装需要改变的文件，通常只有几 MB；
- 原始 `obj_char_g.package` / `ini.package` / `share.package` 不会被写入；
- 恢复一条记录 = 从覆盖包删除对应条目；删除全部条目后同时移除
  `packages.ini` 里的 `[lypack_override]` 节；
- `packages.ini` 首次修改前保存 `packages.ini.lypack_bak`，写入使用临时文件 +
  原子替换；覆盖包先写临时文件并校验内容，失败回滚到上一份；
- 覆盖层按完整包内路径匹配，不区分原来在哪个 `.package`；
- 风物志服装、武器、坐骑、饰品、身份装都走同一套覆盖逻辑，不再按类型分流。

> 从 2.2.x 升级时，客户端里可能还有旧版文件替换。请先在“恢复到最初状态”
> 恢复旧记录，再使用覆盖层，避免旧外观被当成新的“原始状态”。

所有覆盖写入前仍会检查磁盘空间；覆盖包和 `packages.ini` 都采用原子替换，
异常退出不会留下半截文件。旧版整包替换与事务逻辑保留，仅用于恢复历史记录。

#### 大包与写入量
覆盖层启用后，换装不再重写 `obj_char_b/g`、`obj_weapon` 等大包。实测覆盖包
只包含被替换的 xmod / dds / ini / xml，写入耗时主要取决于来源文件的读取速度，
通常在 1~3 秒内完成。旧版整包替换路径仍保留：只压缩被替换条目，其余 zlib 流
原样搬运，用于兼容历史记录和测试。

#### 备份策略
- 覆盖层换装：原始资源包不修改，因此不需要 `orig_bak`；
- `packages.ini` 首次修改前保存 `packages.ini.lypack_bak`，撤销覆盖层时删除；
- 覆盖包每次重写前覆盖保存 `<覆盖包>.restore_bak`，用于撤销最近一次覆盖写入；
- 旧版文件替换记录仍使用 `<包名>.orig_bak` 和 `<包名>.restore_bak`；
- 原始备份指纹记录在 `%APPDATA%\LYPackTool\backup_meta.json`；
  检测到游戏更新后需先“重建原始基线”，旧版记录标记为“待重新应用”；
- 旧版本留下的 `*.bak_时间戳` 可在还原窗口“清理旧版快照”中删除。

> 2.1.0 起默认使用优先加载覆盖层，原始资源包不再被修改，因此不需要新的
> `orig_bak`。如果之前用 2.0.x 及更早版本改过 `obj_char.package`，那份
> “原始备份”代表升级时的状态；请先恢复旧记录，再使用覆盖层。

> 换装数据格式已按 2026-12 客户端校准；客户端大版本更新后仍需按 `AGENT.md`
> 第 6 节重新核对字段与包名。**衣服风物志与武器风物志已进游戏确认生效**；
> 坐骑、饰品、身份装等类型仍建议先用副本 + 小号验证。

---

## 运行

要求：Windows 10 / 11（64 位），Python 3.10+（已在 3.14 上测试）。

```bat
cd lypack
python main.py
```

或者双击 `启动.bat`（使用 `pythonw`，不弹控制台）。

推荐安装界面美化包（ttkbootstrap 扁平化主题，未安装时自动回退到 clam + 同一套配色）：

```bat
pip install ttkbootstrap
```

> 早期版本用的是 sv-ttk。它在 Windows 上属于“PNG 贴图”主题，每个控件重绘都要做
> alpha 合成，切换页签 / 开关底部抽屉会明显掉帧，因此已换成纯色绘制的 ttkbootstrap。

可选安装（更完整的图片预览、拖拽打开）：

```bat
pip install Pillow
pip install tkinterdnd2
```

核心解包 / 打包 / 换装功能**只依赖 Python 标准库**（`tkinter` + `zlib`）。

> 资源索引、装备目录解析结果和预览图缓存在
> `%LOCALAPPDATA%\LYPackTool\cache`。页头“清理缓存”可一键删除，
> 不会动配置、备份或游戏资源；清理后首次打开资源包会重新建立索引。

---

## 打包（可选）

如果想发给没有 Python 环境的玩家，可以打包成免安装的 `--onedir` 版本：

```bat
python -m pip install pyinstaller ttkbootstrap
build.bat
```

`build.bat` 会调用 `LYPackTool.spec`，固定使用 `--onedir --windowed --noupx`，
并自动嵌入 `version_info.txt`、`app.manifest`（`asInvoker`，不请求管理员权限）
和 `assets\app.ico`。也可以直接执行：

```bat
python -m PyInstaller --noconfirm --clean LYPackTool.spec
```

spec 只从 `main.py` 分析依赖，不会把 `tools/`、`tests/`、`demo/` 打进发布包；
同时排除了 numpy / pandas / Qt / AVIF 插件等未使用依赖，以及 Tcl/Tk 自带的
示例、本地化消息和时区数据。当前产物文件夹约 29 MB，压缩成 zip 约 14 MB。

产物在 `dist\LYPackTool-win64\`，请**整个文件夹一起分发**，不要只拷贝 EXE。

> 本项目未购买数字证书，Windows SmartScreen 在首次下载运行时可能提示
> “未知发布者”。请从可信来源下载，并核对发布页提供的 SHA256。

### 发布与更新

界面上的“更新说明 → 下载最新版”入口只负责打开 GitHub Release 页面和下载线路，
不在程序内自动下载；发布地址和国内加速线路都集中在 `ly/links.py`：

- `OWNER` / `REPO`：GitHub 发布仓库。源码仓库可以保持私有，另建一个只放
  Release 的公开仓库即可；
- `ASSET_NAME`：固定为 `LYPackTool-win64.zip`，这样
  `releases/latest/download/<名称>` 才能长期指向最新版；
- `ACCELERATORS`：国内加速线路，第三方公益服务，**每次发版前逐条实测**；
- `QQ_GROUP`：可选，填写后“全部线路失效”时界面会显示。

发版时建议同时上传两个文件：固定名 `LYPackTool-win64.zip` 和带版本号的
`LYPackTool-<版本>-win64.zip`。Release 正文里写更新说明、SHA256、加速链接和
覆盖更新步骤；用户可以在“更新说明 → 下载最新版 → 校验下载文件”里本地核对哈希。

---

## 使用说明

### 解包
1. 点击“打开资源包”，选择 `.package` 文件；
2. 点击“一键解压”，选择输出目录；
3. 工具会生成 `<包名>.files\` 目录、`<包名>.BAK` 备份和 `配置.LYS`。

### 重新打包
1. 修改 `<包名>.files\` 里的文件（不要删除或改名）；
2. 点击“打包文件夹”，选择该 `.files` 目录；
3. 保存为 `.package` 即可（会自动读取 `.BAK` 保留时间戳与顺序）。

### 直接编辑
在文件列表中右键，可替换 / 添加 / 删除条目，然后“另存为”。

### 批量修改（一次改多件）
1. 左侧选择“当前装备”，右侧选择“改为装备”；
2. 点击“＋ 加入待修改”（或双击右侧装备），把这一组加入待修改清单；
3. 重复第 1～2 步，直到清单里有全部要改的项目；
4. 点击“应用 N 项修改”，确认后一次性写入条目所在的模型包
   （`obj_char_b` / `obj_char_g` / `obj_weapon` / `obj_npc` 等）。

待修改清单是底部抽屉：点“待修改 N 项”从底部浮出，覆盖在当前页面上层，
不会压缩左右列表和预览；点“收起”或“关闭”即可隐藏。
抽屉打开时主区域会加一层很淡的遮罩，遮罩不拦截鼠标，仍可继续操作列表。
清单中的项目可删除、清空，双击可重新定位到左右两侧。
整批修改每个包只写一次；首次修改时生成原始备份。如果两件装备共用同一个
模型/贴图条目却要改成不同外观，工具会提示冲突并拒绝整批执行。

### 只恢复其中一件（按记录恢复）
批量修改后如果只想恢复其中一件，不需要整包恢复：

1. 打开“替换记录”抽屉，选中要恢复的那条记录；
2. 点击“恢复这一项”；
3. 确认后，工具自动判断条目位于哪个包，只从该包的原始备份 `*.orig_bak`
   写回，其他装备的修改保持不变。

恢复前会覆盖保存一份 `<包名>.restore_bak` 安全快照；完成后该装备的记录会被清除。
如果这些条目同时被其他装备的换装记录占用，工具会列出冲突并拒绝恢复，避免破坏对方外观。

---

## 目录结构

```
lypack/
├─ main.py                # 入口（带控制台）
├─ main.pyw               # 入口（无控制台，可双击）
├─ 启动.bat               # Windows 启动脚本
├─ build.bat              # PyInstaller 打包脚本（调用 spec）
├─ LYPackTool.spec        # PyInstaller 打包配置（精简依赖与无用数据）
├─ CHANGELOG.md           # 内部详细更新日志（由 ly/changelog.py 生成）
├─ 更新说明.md            # 客户版简版更新说明（同一数据源生成）
├─ version_info.txt       # EXE 版本信息
├─ app.manifest           # asInvoker + 高 DPI 感知
├─ assets/                # 图标（app.ico / app.png）
├─ requirements.txt
├─ ly/
│  ├─ version.py
│  ├─ changelog.py        # 版本日志数据源（客户版 + 内部版 + 暂存区）
│  ├─ core/
│  │  ├─ pck.py           # PCK0 资源包读写（含加密索引 / 增量写回）
│  │  ├─ respaths.py      # 包内路径索引、模型路径解析、文本解码
│  │  ├─ catalog.py       # 装备 / 风物志数据提取与目录构建
│  │  ├─ modelplan.py     # 模型部件的文件角色映射（xmod/dds/mtl）
│  │  ├─ config.py        # 配置持久化
│  │  ├─ cache.py         # 索引 / 目录 / 预览缓存与清理
│  │  ├─ dds.py           # 纯 Python DDS/DXT 解码
│  │  ├─ imaging.py       # 图片预览（转 PNG）
│  │  ├─ swapper.py       # 换装配对、冲突检查、按包写回
│  │  ├─ gameproc.py      # 检测游戏进程是否正在运行
│  │  ├─ history.py       # 已替换装备记录（按 res 目录保存）
│  │  ├─ backup.py        # 原始备份 + restore_bak + 分组还原
│  │  ├─ backupmeta.py    # 原始备份版本指纹 / 游戏更新检测
│  │  ├─ recover.py       # 按记录从原始备份恢复单个资源
│  │  └─ worker.py        # 后台任务 / 进度 / 取消
│  └─ ui/
│     ├─ app.py           # 主窗口
│     ├─ theme.py         # ttkbootstrap / clam 主题（含 DPI 换算）
│     ├─ widgets.py       # 卡片 / 预览 / 状态栏
│     ├─ archive_tab.py   # 资源包管理页
│     └─ swap_tab.py      # 一键换装页
├─ tools/
│  ├─ make_demo.py        # 生成演示包与演示 res 目录
│  └─ make_changelog.py   # 生成根目录 CHANGELOG.md 与 更新说明.md
├─ tests/
│  ├─ test_pck.py         # 格式读写闭环测试
│  └─ test_features.py    # DDS / 换装 / 备份 / 记录 / 按记录恢复测试
└─ demo/                  # 运行 make_demo.py 后生成
```

---

## PCK0 资源包格式（解析结果）

旧程序用 `zlibwapi.dll` 的 `compress2` / `uncompress`，
包方式为 **zlib 流**，文件头魔数为 `PCK0`。结构（小端）：

| 偏移 | 类型 | 说明 |
| --- | --- | --- |
| 0 | char[4] | `PCK0` |
| 4 | uint16 | 首条目 name 长度字段（通常 `0x000F`） |
| 6 | uint32 | 保留（通常 0） |
| 10 | uint32 | 条目数量 |
| 14 | uint32 | 头部总长度 |
| 18 | uint8 | 保留 |

每个条目头（`28 + 文件名长度` 字节）：

| 偏移 | 类型 | 说明 |
| --- | --- | --- |
| 0 | uint16 | `name_size = 文件名长度 + 28` |
| 2 | uint32 | 数据区偏移 |
| 6 | uint32 | 保留 |
| 10 | uint32 | 解压后大小 |
| 14 | uint32 | 压缩后大小 |
| 18 | uint8[9] | 时间戳：年(u16) 月 日 时 分 秒 毫秒(u16) |
| 27 | char[] | 文件名（GBK，可能含 `\0` 分隔的补丁目标名） |
| … | uint8 | 结尾 0 |

数据区紧跟在条目表后，每个条目是一段独立的 zlib 流。

`.LYS` 配置用于记录每个文件的 9 字节时间戳，格式为：

```
[资源配置]
file = <内部路径> = DC 07 07 1F 06 38 23 00 00
```

`.BAK` 是解包时对原包的备份，重新打包时用来沿用条目顺序与时间戳。

> 该格式与开源项目 `AOWPackageExtractor`（Age of Wushu package extractor）一致，
> 本项目另外兼容了旧工具的 `配置.LYS` 与 `.BAK` 工作流。

---

## 更新日志

版本变化记录在根目录 [`CHANGELOG.md`](CHANGELOG.md)（内部详细版）与
[`更新说明.md`](更新说明.md)（客户简版，程序内右上角“更新说明”展示同一份内容）。
两份文件都从 `ly/changelog.py` 生成，修改后运行：

```bat
python tools\make_changelog.py
```

日常功能更新 / bug 修复先写进 `ly/changelog.py` 的 `PENDING` 暂存区；
收到明确的发版指令后再合并成一个 `Release`，并同步 `ly\version.py` 与
`version_info.txt` 的版本号。客户版只写新增 / 修复，不出现文件名和字段名。

---

## 自测

```bat
python tools\make_demo.py      :: 生成演示数据
python tests\test_pck.py       :: 格式读写闭环
python tests\test_features.py  :: DDS / 换装
```

`tests/test_pck.py` 会验证：写入 → 读取 → 解包 → 重打包 → 再读取的完整闭环，
以及中文路径、空文件、损坏文件头、截断文件、惰性加载与就地覆盖等场景。

---

## 与旧版的差异

- **不再需要 32 位运行环境**，不依赖 `zlibwapi.dll`（使用 Python 内置 `zlib`）。
- 不写注册表、不修改文件关联、不联网检查更新。
- 大文件处理改为逐条目流式压缩，避免整包占用内存。
- 写入采用“临时文件 + 原子替换”，中途失败不会破坏原包。
- 支持批量换装：多个目标包各写一次；首次修改生成原始备份，不再为每次应用
  复制滚动快照，可按换装记录恢复单个外观。
- 界面基于 **ttkbootstrap** 扁平主题（纯色绘制，切页 / 抽屉动画流畅），
  支持高 DPI、搜索、排序、图片预览；未安装 ttkbootstrap 时自动回退到内置 clam 配色。
- 换装数据链路与模型文件角色已按 2026-12 客户端校准；客户端大版本更新后
  仍需按 `AGENT.md` 第 6 节重新核对包名与字段。
