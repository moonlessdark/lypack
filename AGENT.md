# AGENT.md — 九阴资源包工具（Python 重构版）

> 给后续接手的 AI / 开发者的工作说明。最后更新：2026-12-04。
> 代码主体在 `lypack/`，本文件位于工作区根目录。

---

## 1. 项目定位

本项目是 2013 年易语言程序 **“蓝羽 Pack TooL v1.8”** 的 Python / Tkinter 重构版，
用于《九阴真经》（Age of Wushu）客户端的 `.package` 资源包解包、打包、编辑与换装。

- 运行环境：Windows 10 / 11 64 位，Python 3.10+（已在 3.14 上测试）。
- 核心功能只依赖标准库：`tkinter` + `zlib`。
- 参考旧程序位于 `OldSoftWareDll/`（EXE、`zlibwapi.dll`、说明截图），**仅作逆向参考，不是运行依赖，不要打包分发**。
- 仅供学习与个人娱乐，禁止商用。

---

## 2. 目录与入口

```
SoftWareReBuild/
├─ AGENT.md                     # 本文件
├─ OldSoftWareDll/              # 旧版程序与逆向参考资料
└─ lypack/                      # 当前工程
   ├─ main.py                   # 入口（带控制台）
   ├─ main.pyw                  # 入口（无控制台）
   ├─ 启动.bat                  # 双击启动
   ├─ build.bat                 # PyInstaller 打包（调用 LYPackTool.spec）
   ├─ LYPackTool.spec           # PyInstaller 配置：--onedir、窗口程序、精简依赖
   ├─ requirements.txt          # 可选依赖：ttkbootstrap / Pillow
   ├─ CHANGELOG.md              # 内部详细更新日志（由 ly/changelog.py 生成）
   ├─ 更新说明.md               # 客户版简版更新说明（同一数据源生成）
   ├─ ly/
   │  ├─ changelog.py           # 版本更新日志数据源（客户版 + 内部版 + 暂存区）
   │  ├─ core/
   │  │  ├─ pck.py              # PCK0 读写（核心格式，含加密索引 / 增量写回）
   │  │  ├─ respaths.py         # res 包内路径索引、模型路径解析、文本解码
   │  │  ├─ catalog.py          # 装备 / 风物志数据提取与目录构建
   │  │  ├─ modelplan.py        # 单个模型部件的文件角色映射（xmod/dds/mtl）
   │  │  ├─ overlay.py          # 优先加载覆盖包 + packages.ini 管理
   │  │  ├─ iniedit.py          # ini 行级补丁（保留编码 / 换行）
   │  │  ├─ transaction.py      # 多资源包事务提交 / 崩溃恢复
   │  │  ├─ swapper.py          # 换装配对、冲突检查、按包批量写回
   │  │  ├─ backup.py           # 原始备份 + restore_bak + 分组还原
   │  │  ├─ backupmeta.py       # 原始备份指纹 / 游戏更新检测
   │  │  ├─ recover.py          # 按换装记录从原始备份恢复单个资源
   │  │  ├─ history.py          # 已替换记录（按 res 目录保存）
   │  │  ├─ gameproc.py         # 检测游戏进程是否正在运行（新）
   │  │  ├─ dds.py              # DDS / DXT 解码
   │  │  ├─ imaging.py          # 图片预览转 PNG
   │  │  ├─ config.py           # %APPDATA%\LYPackTool\config.json
   │  │  ├─ cache.py            # %LOCALAPPDATA%\LYPackTool\cache 缓存与清理
   │  │  └─ worker.py           # 后台任务 / 进度 / 取消
   │  └─ ui/
   │     ├─ app.py              # 主窗口（原生菜单栏已移除）
   │     ├─ archive_tab.py      # 资源包管理页
   │     ├─ swap_tab.py         # 一键换装页
   │     ├─ theme.py            # ttkbootstrap / clam 回退主题（含 DPI 换算）
   │     └─ widgets.py          # 卡片 / 预览 / 状态栏 / 全屏加载遮罩
   ├─ tools/make_demo.py        # 生成演示包与演示 res
   ├─ tools/make_changelog.py   # 根据 ly/changelog.py 生成根目录 CHANGELOG.md
   ├─ tests/test_pck.py         # 格式读写闭环
   ├─ tests/test_features.py    # DDS / 换装 / 备份 / 记录 / 按记录恢复
   └─ demo/                     # 演示数据（可重新生成）
```

---

## 3. 常用命令

在 `lypack/` 目录下执行：

```bat
python main.py                 :: 启动（带控制台）
python tools\make_demo.py      :: 重新生成 demo/demo.package 与 demo/demo_res
python tools\make_changelog.py :: 生成根目录 CHANGELOG.md 与 更新说明.md
python tests\test_pck.py       :: PCK0 读写闭环
python tests\test_features.py  :: DDS / 换装 / 备份 / 记录
build.bat                      :: PyInstaller 打包到 dist\LYPackTool-win64
python -m PyInstaller --noconfirm --clean LYPackTool.spec
                               :: 等价于 build.bat（直接调用 spec）
```

所有测试必须保持通过；新增功能优先补 `tests/test_features.py` 或新建同风格脚本测试。

---

## 4. 不可破坏的约定

1. **写包采用“临时文件 + 原子替换”**，中途失败不能破坏原包
   （见 `pck.py::write_package` / `pck.py::rewrite_package`）。
2. **换装写文件前必须备份**：首次修改某个包前生成 `<包名>.orig_bak`；
   不再为每次应用生成滚动快照。
3. **还原前覆盖保存一份 `<包名>.restore_bak`**，用于撤销最近一次还原，不累积。
4. **批量修改只写一次、只备份一次**；不要退化成逐件写盘。
5. **不要在仓库里提交真实客户端资源**、备份文件、`demo/` 之外的大文件。
6. 界面文案、注释、文档统一使用中文；UI 风格与现有 `theme.py` / `widgets.py` 保持一致。
7. 换装写盘前必须调用 `gameproc.find_game_processes()` 检查游戏进程，
   当前入口在 `swap_tab._require_game_closed()`（“确认修改 / 应用修改”和“还原备份”均已接入）。
8. 资源包内部路径使用 Windows 反斜杠；比较时统一 `replace("/", "\\").lower()`。
9. **按记录恢复只从各个包自己的 `*.orig_bak` 取数据**，只写回该记录涉及的条目，
   其他修改保持不变；写盘前覆盖保存 `restore_bak`。同一条目被其他装备的当前记录
   占用时必须拒绝恢复；原始备份过期（游戏更新）时必须拒绝恢复。
10. 真实 PCK0 头部是 `u16 version + payload`（不是旧的 `u16 name_len + u32 reserved`）；
    索引记录偏移是 `u64`。`flags & 4` 表示索引区被流加密，需要调用客户端
    `bin64\fxpackage.dll`（本版本 RVA `0xD0A0`，可用环境变量覆盖）。
11. 写回时索引固定写成明文（`flags=0`）；未替换条目的 zlib 压缩流必须原样搬运，
    不能为了改 2~4 个文件把 3GB 的模型包整体解压重压。
12. 换装优先只改**目标目录中已存在的条目**；但 `.xmod` 内部直接写贴图文件名
    （武器、风物志、身份装都一样），目标目录没有的贴图必须按源文件名追加，
    否则模型换了、贴图仍显示旧的。追加条目会写进换装记录，按记录恢复时删除；
    模型可能分布在 `obj_char_b/g`、`obj_weapon`、`obj_other`、`obj_npc` 等包，
    写盘按目标包分组。还原窗口把 `obj_other` / `obj_npc` 都归入“坐骑”。
13. **版本更新日志只改 `ly/changelog.py`**，然后运行 `python tools\make_changelog.py`
    生成根目录 `CHANGELOG.md`（内部详细版）与 `更新说明.md`（客户简版）；
    不要把版本历史硬编码到界面里。日常功能更新 / bug 修复先写进 `PENDING`
    暂存区，收到明确的发版指令后再合并成一个 `Release`，并同步
    `ly/version.py` 与 `version_info.txt` 的版本号。客户版只写新增 / 修复，
    不出现文件名、字段名和内部实现。
14. **发布包用 `LYPackTool.spec`，不要再手写 PyInstaller 参数**。spec 里显式排除了
    开发目录、未使用的重型依赖和 Tcl/Tk 的示例 / 本地化 / 时区数据；新增运行时
    依赖时先确认它不会被 `EXCLUDES` 误伤，并检查 `dist\LYPackTool-win64\` 体积。
15. **可再生数据只能写 `%LOCALAPPDATA%\LYPackTool\cache`**；配置、备份和游戏资源
    不能放进缓存目录。索引 / 目录缓存必须带包大小 + mtime 签名，失效后自动重建；
    “清理缓存”只删缓存目录与旧版 `%TEMP%\lypack_preview`，并提示
    `%APPDATA%\LYPackTool\backup_meta.json` 不会被删除。
16. **原始备份版本指纹写在 `%APPDATA%\LYPackTool\backup_meta.json`**。每次工具写包
    后更新 `last_written`；发现当前包与 `last_written` 不一致时视为游戏更新 / 外部
    修改，禁止直接还原，必须先“重建原始基线”。
17. **重建基线会删除旧 `orig_bak`**，把当前包作为新基线，并把涉及该包的换装记录
    标记为 `pending`（待重新应用）；不要直接删除这些记录。
18. **新版换装默认写优先加载覆盖层**：不要退回修改 2~3GB 原始包。
    覆盖层读写必须走 `ly/core/overlay.py`；具体机制、备份与恢复流程见 4.1。
19. **多资源包写入必须走 `ly/core/transaction.py`**：先预检、生成
    `<包名>.lypack_new`，再统一改名提交；失败/取消自动回滚，崩溃后下次启动按
    `.lypack_txn.json` 恢复。不要退回“逐个包直接覆盖”的写法。
20. **alias（模型指向）模式已于 2026-12-05 废弃并移除代码**。该模式只在开发阶段
    存在、从未对外发布；实测只改 `itemartstatic.ini` / `card.ini` 的模型引用，
    客户端不会应用，游戏内外观不变。现在：
    - 已删除 `ly/core/aliasplan.py`，并移除 `MODE_ALIAS`、`model_patches`、
      `ArtItem.model_refs` 及历史 alias 恢复分支；
    - 新换装一律走文件替换（优先加载覆盖层），禁止再生成 alias 记录；
    - `iniedit.py` 保留为通用 ini 行级工具，但不再服务于 alias 模式；
    - xmod 内部引用的贴图仍必须按源文件名补进目标目录，不能改名成目标目录的
      旧贴图名，否则新 xmod 找不到贴图会显示全白。
21. **写盘前必须严格预检**：目标条目/来源条目缺失、磁盘空间不足时整批拒绝，
    不允许“跳过缺失项继续写”；写包前关闭资源包页已打开的同名包。

### 4.1 覆盖模式实现细节

覆盖模式的完整实现约定如下；README 只保留用户可见说明，修改覆盖逻辑时同步更新本节。

- 客户端 `bin64\packages.ini` 按书写顺序加载资源包；存在 `bin\packages.ini`
  时同步修改。实测 `fxpackage.dll` 的 `PackFileSys::LoadConfig` 遇到同名条目
  会记录 `file already exists` 并跳过后面的包，即**先加载的包优先**。
- 工具把覆盖包固定为 `res\lypack_override.package`，并在 `packages.ini`
  最前面写入 `[lypack_override]` 节：

  ```ini
  [lypack_override]
  File=res\lypack_override.package

  [obj_char_g]
  File=res\obj_char_g.package
  ```

- 覆盖包只收集换装实际改动的 `.xmod` / `.dds` / `.ini` / `.xml` 等文件；
  多次换装累积在同一个覆盖包里，通常只有几 MB。
- 原始 `obj_char_b/g`、`obj_weapon`、`ini`、`share` 等资源包不修改。
- 覆盖层按完整包内路径匹配，不依赖文件原本位于哪个 `.package`。
- 恢复一条记录 = 从覆盖包删除对应条目；删除最后一条时，同时移除
  `packages.ini` 的节并删除覆盖包。
- `packages.ini` 首次修改前保存为 `packages.ini.lypack_bak`；覆盖包每次重写前
  保存上一份为 `lypack_override.package.restore_bak`。
- 覆盖包和 `packages.ini` 都使用临时文件 + 原子替换；写入前检查磁盘空间，
  异常退出不会留下半截文件。
- 覆盖包写入走 `overlay.write_entries()`：先写临时文件，再重新打开校验条目数
  和内容，校验通过后才原子替换正式文件。
- 加载换装数据时调用 `overlay.reconcile()` 自愈：覆盖包存在就确保已启用，
  覆盖包不存在就清理残留的 ini 节。
- 旧版直接文件替换记录仍按 `<包名>.orig_bak` 恢复；覆盖模式不能叠加在旧记录上，
  升级时先恢复旧记录。

---

## 5. 当前已完成状态（2026-12-05）

- [x] PCK0 解包 / 打包 / 编辑 / 预览；`.BAK` / `配置.LYS` 工作流。
- [x] 一键换装：读取 ini 数据、单件/批量替换、备份、还原、替换记录。
- [x] 换装类型筛选（2026-12-01）：服装 / 武器 / 坐骑 / 饰品；服装再分身份装
      （宗派、势力、隐世、世家、帮会、生活、玩法）与风物志服装；
      武器按风物志 11 类细分；饰品按手部/腰部/背部/披风/面具细分；
      坐骑按 `show_ride.ini` 分为战马 / 珍兽 / 机关 / 趣味；普通坐骑（鹿、
      牛、骆驼等）与风物志战马共用换装流程，只允许同组替换。
      界面与 `swapper.plan_batch()` 双层校验：
      性别必须一致、细分必须一致、身份装与风物志服装禁止互转。
- [x] 筛选栏顺序（2026-12-02）：类型下拉移除“全部”，默认“服装”；性别紧跟
      类型，之后才是分类、细分。定位记录/清单项时会按目标类型自动切换
      服装/武器/坐骑。“全部”留待后续“自由搭配”模式开放。
- [x] 身份装白名单（2026-12-02）：以 `res\ini\ui\attire\attire_origin.ini`
      为“当前版本可用身份装”的唯一依据；不在白名单的旧身份装（如小体型
      `s_emei_1_g`）隐藏，并输出隐藏数量。分类按新版服装界面：
      宗派/势力/隐世/世家/帮会/生活/玩法；其中“玩法”取
      `res\ini\form\fashion_suit.ini` 的 `[activity]` 段。
- [x] 身份装二级分组（2026-12-02）：`attire_origin.ini` 的段名就是客户端
      左侧的二级分组（`school_shaolin`=少林、`force_yihua`=移花宫、
      `newschool_gumu`=西山古墓、`shijia_murong`=慕容世家…）。中文名优先取
      `text.package` 的 `interface.idres` / `phrase.idres`，旧客户端用内置兜底表。
      列表按“大类 → 门派/势力/世家 → 名称”排序，同一门派的衣服连续显示。
- [x] 星垂城宗派校服（2026-12-02）：`fashion_suit.ini` 的宗派段和
      `share\trade\shop.ini` 的“星垂城商店”都列有 `newXX01..03` 三档校服。
      已补入白名单：少林/武当/峨眉/丐帮/君子堂/唐门/锦衣卫/极乐谷，每派
      低/中/高 3 套，共 24 套；`newXX10`（旧活动变体）和小体型 `s_*` 仍不收。
      资源里统一叫“8月版本X门派装”，界面按 QName 还原为“星垂城低级/中级/
      高级弟子”，并用二级分组区分门派。
- [x] 风物志部件替换（2026-12-02）：`整套 / 仅衣服（衣/裤/鞋） / 仅头部`。
      衣服与头部共用目录时，`_h` / `_hs` 文件按部位过滤，避免“仅衣服”误换头部。
- [x] 换装文件完整性（2026-12-02）：身份装 / 风物志按“文件名后缀 → 目录后缀 →
      mtl 角色 + 部件标记”逐级匹配。贴图名与模型名不一致（如 `b_card001` ↔
      `b_cdcloth001`）也能原地替换；多份 `.mtl`（含 `_h` 头部材质）与
      `_physx.chb/.cth` 一并写入；目标确实没有的贴图才按源文件名追加。
      真实数据自配对实测：503 件身份装、409 件风物志服装除一个备用头部变体外
      无漏文件。
- [x] 风物志图标校准（2026-12-02）：`card.ini` 条目的图标统一取
      `gui\special\card\<段号>.png`，服装/武器/坐骑实测 409/352/31 条全部命中；
      不再用 `itemartstatic` 的段号兜底，避免与武器美术 ID 撞号。
- [x] 武器外观别名（2026-12-02）：`card.ini` 的 `MaleModelData` 只是逻辑名
      （如墨子剑鞘 → `sword_card_039`），真实模型写在
      `res\ini\effect\playerweapon\weapon_*.ini` 的 `[段名] Model=`。
      `resolve_model_path()` 已按该映射解析，映射优先于同名 .xmod（修复
      `sword_card_035` 这类同名遮蔽）；武器主模型与 `_sheath*` 独立鞘模型
      一起拆成部件配对。当前客户端 61 条风物志武器的缺失模型全部解析，
      不再出现“没有可替换的资源”。映射按包签名缓存，客户端更新后自动重建。
- [x] 模型缺失条目提示（2026-12-02）：映射后仍然找不到模型的旧条目，
      保留浏览但列表与详情标注“模型缺失”；加入待修改或应用时直接说明
      缺失的模型名并拒绝替换，不再只提示“没有可替换的资源”。
- [x] 风物志饰品（2026-12-02）：`card.ini` 的 `MainType=5` 统一归入
      类型“饰品”、分类“风物志”，细分手部/腰部/背部/披风/面具（`SubType=1..5`）。
      模型是 `obj\part\part_waist_*`（主要在 `obj_other.package`），入口写成
      `...\composite` 时按同目录 `composite.ini` 的 `Model=` 解析。
      饰品卡图缺失时回退 `gui\language\chineses\card\<段号>.png`。
- [x] 饰品逻辑模型键（2026-12-03）：背部 / 手部的 `card.ini` 只写
      `back,back_37` / `Arm,arm_6c` 这类逻辑键，真实模型在
      `res\ini\card\<键>.ini` 的 `Model=`。`resolve_model_path()` 已先按该
      映射解析，当前客户端背部 80 条、手部 19 条不再误报“模型缺失”。
      面具没有模型字段，靠 `FaceBuffEffectID`（`buf_fwz_{b,g}_face*`）实现，
      界面标注“面部特效（不支持模型替换）”，不再算作资源缺失。
- [x] 饰品额外战斗特效（2026-12-02）：冰晶莲华（card 649）除模型自带
      `EffectModel=light_move_1395` 外，`actioneffect.xml` 还有
      `<EffectItem Name="card649">`（`lianhua_ys01.dds` 莲花粒子）。
      换装时同步改写目标 `composite.ini` / `effectmodel.ini`，并把来源的
      `card<ID>` 动作特效复制成目标卡牌；换走时清空目标特效配置。
      同一批多个外观风格修改 `actioneffect.xml` 时按 `EffectItem` 块 / ini 行
      自动合并；只有两套风格改到同一块，或与 `card-effect` 这类没有分段
      补丁的记录混用时才强制分次应用，避免静默覆盖。
      注意：冰晶莲华对应的“金顶绵掌”莲华风格还依赖游戏内“外观武技书”
      `book_fwz_CS_em_jdmz01`（`WuJiIndex=2005` → `fwz_CS_em_jdmz2005`）；
      武技学习/启用是角色服务器状态，客户端资源工具无法代替，只能在界面提示用户。
- [x] 特效处理改为应用时弹窗（2026-12-03）：移除换装页底部的全局“特效”
      下拉；点击“确认修改 / 应用 N 项修改”时，按每一件资源的实际能力列出
      可选方式（`跟随卡牌动作` / `常驻饰品` / `整套外观武技`），支持同一批
      不同资源选择不同模式。没有额外特效的资源不出现选项，仅替换外观。
- [x] 外观风格自动发现（2026-12-03）：`ly/core/appearance.py` 从
      `wuji.ini [wuji_skill_waiguan]` 读取风格技能列表，按 `fwz_` 前缀、
      去门派前缀、数字前补下划线等真实命名习惯匹配 `actioneffect.xml`；
      结果带 `matched / total / effect_count`，未验证风格标注“待验证”。
      卡牌绑定优先读 `desc2.idres` 的“获取途径：解锁风物志卡牌【…】”，
      再按 `stringname.idres` 的 `card_item_<ID>` 反查卡牌 ID；旧客户端
      没有描述时退回 `tool_item.ini` 的 `book_fwz_*` → `UseCondition` →
      `condition.ini` 的 `CardRec`。`UseCondition` 只是使用前置条件，不能
      单独作为卡牌自带外观武技的依据；武器卡还要确认 `MainSkillID` 在
      `actioneffect.xml` 中有自己的 `fwz_weapon_*` 块（`fwz_wepaon_*` 历史
      拼写会自动修正），只有通用动作的旧武器不绑定。饰品（MainType=5）
      没有 `MainSkillID`，按描述/条件直接绑定。
      金顶绵掌·莲华（2005）与谪仙剑法·春翠（2021）为硬编码已验证项，优先于
      自动发现结果；其余风格均为未验证。
      详情栏“外观武技”显示风格名（未验证时带“（待验证）”）。
      整套外观替换只影响本机客户端，其他玩家 / NPC 使用同一招式时也会变化。
      `style` 模式允许“当前物品 → 同一物品”，只应用技能特效、不写模型条目。
- [x] 外观武技动作级覆盖（2026-12-04）：只改 `actioneffect.xml` 的默认特效块
      不够——客户端按 `skill_action_list.ini` / `skill_replace_action.ini`
      选择动作段落，默认仍会走 `CS_*` / `wuji_*` / `hj_*` / `wuji_hj_*`，
      变招子特效不会跟着变。现在 `ly/core/styleplan.py` 把技能实际会命中的
      所有默认动作改写成同一风格的 `fwz_*` / `fwz2_*` 动作段落：
      `CS_*` → `fwz_CS_*`，`wuji_*` → `fwz_wuji_*`（不存在时退回
      `fwz_CS_*`），`hj_*` / `wuji_hj_*` 同理。洞天箫法第 7 式的
      `wj_yxjf07_L1..L6` 蓄力块、`_baoqi` / `_fh` 等变招由 `fwz_CS_jz_yxjf07`
      动作段落完整触发；神箭九策的 `wuji_` / `hj_` / 空中式也一并覆盖。
      动作补丁按 ini 行（`段名|键`）回滚，只撤销本次改到的行；
      风格发现始终读原始资源包，避免覆盖层里的 `fwz_` / `fwz2_` 前缀互相污染。
- [x] 外观武技组合与同批合并（2026-12-04）：动作级覆盖不能单独替代默认块
      替换——玩家技能仍可能按服务器下发的默认动作播放，2005 金顶绵掌只改
      动作表时游戏内没有变化。现在动作表与 `actioneffect.xml` 默认
      `EffectItem` 始终同时写入；同一批不同风格共用动作表时，
      `swapper.merge_style_payloads()` 按 `effect_patches` 的行 / 块键自动
      合并，不再要求用户分次应用。只有两套风格改到同一行 / 块，或与
      `card-effect` 这类没有分段补丁的记录混用时才提示分次。
- [x] 多套外观选择（2026-12-04）：同一张卡可能解锁多套外观武技
      （`card:486` 盘龙腾焰弓 = 2006 龙焰 / 2019 墨渊；
      `card:386` 血杀刀法卡 = 2003 归觐 / 2020 雷狱）。特效选择窗口的外观
      下拉框现在列出全部风格，选择结果用 `style:<风格ID>` 记录；
      旧记录里的 `style` 仍映射到第一套，保持兼容。
- [x] 外观武技全量复查（2026-12-04）：客户端当前 22 套风格全部有
      `fwz_` / `fwz2_` 动作前缀和可覆盖动作，`matched == total`；
      多外观卡牌只有 `card:486`（龙焰 / 墨渊）和 `card:386`（归觐 / 雷狱）。
      `card:263` / `card:264`（天剑绝刀双刀鞘 / 双剑鞘）仍按已知规则排除：
      只有通用 `fwz_weapon_daojian01`，没有自己的 `fwz_weapon_*` 块。
      复查中个别 `_creat` / `_whack` / 数字后缀动作没有独立外观段落，但它们是
      动画引用、共享子动作或未被技能引用的死数据，不是玩家技能入口，未发现
      新的未覆盖武学。
- [x] 外观武技筛选（2026-12-04）：查询条件栏新增“外观武技”下拉，只在
      类型为武器 / 饰品时显示，可选“全部 / 有外观武技 / 无外观武技”；
      `Catalog.filter(has_appearance=...)` 按 `ArtItem.appearance_style`
      是否为空过滤，左右两个候选列表共用同一条件。
- [x] 外观武技专用回滚（2026-12-02）：换装记录新增 `effect_patches`，
      保存被替换的原始 `CS_*` 块；“恢复这一项”只回滚这些块，
      不把整个 `actioneffect.xml` 覆盖成 `orig_bak`，避免冲掉其它卡牌特效。
- [x] 重复替换保护（2026-12-03）：A 已替换为 B，再执行 A→C 时提示先恢复 A
      再替换（推荐），避免 B 追加的贴图 / 特效残留；用户也可选择直接覆盖。
      先恢复会多写一次目标包，但新记录基于原始外观，回滚范围完整。
- [x] 详情“美术编号”（2026-12-02）：原“贴图”一栏实际显示
      `ArtPack / ConfigID`，不是 `.dds` 路径；坐骑和风物志服装没有该字段，
      显示为空是正常现象。界面已改名并补充悬浮说明。
- [x] 性别筛选移入换装筛选栏，仅类型=服装时渲染并参与过滤。
- [x] 预览图自适应缩放：`fit_photo()` 优先用 Pillow 做等比放大/缩小，
      未安装 Pillow 时回退 Tk 的 `zoom` / `subsample`；换装页与资源包预览共用。
- [x] 移除顶部原生菜单栏：预览开关 / 压缩级别移入资源包工具条，使用说明放到页头，
      `Ctrl+O` / `Ctrl+F` / `F1` 快捷键保留。
- [x] 换装前检测游戏进程：命中 `fxgame.exe` / `fxlaunch.exe`，或进程可执行文件位于
      `res` 目录的上一级之下时，禁止“确认修改 / 应用修改 / 恢复到最初状态”。
- [x] “待修改清单”和“替换记录”统一为底部抽屉（互斥打开、同一套动画与遮罩）；
      破坏性的“恢复到最初状态 / 重建基线”使用独立确认窗口。
- [x] “替换记录”支持**恢复这一项**：从原始备份 `orig_bak` 提取该记录的条目写回，
      不重置整包还原内容；其他装备的修改保持不变，冲突时拒绝并提示。
- [x] 还原模型重构（2026-12-02）：取消滚动快照；还原窗口只列 `orig_bak`，
      按服装男 / 服装女 / 武器 / 坐骑归组（`obj_other` + `obj_npc` 都算坐骑），
      恢复前列出会撤销的换装记录，成功后按包删除/裁剪记录；同一装备在其他包里的
      关联修改（如外观特效）也会一并回滚。还原前覆盖保存 `<包名>.restore_bak`。
- [x] 游戏更新检测（2026-12-02）：`%APPDATA%\LYPackTool\backup_meta.json` 记录
      原始备份与最后写入指纹；检测到外部更新时阻止直接还原，可“重建原始基线”，
      旧记录标记为“待重新应用”，支持从替换记录重新应用。
- [x] 性能优化（面向核显 / 大包）：资源查找改为一次性包内路径索引；预览解码与
      PNG 编码移到后台线程并复用缓存；DDS 解码与缩放改用批量写法（DXT1 约 2 倍、
      缩放约 4 倍，并修复非 4 倍数高度越界）；列表搜索防抖、Treeview 分批插入，
      大列表填充时临时隐藏 Treeview 避免逐块重绘；EquipPicker 批量插入 Listbox；
      抽屉遮罩不再逐帧更新 Toplevel 几何。
- [x] I/O 与缓存优化（2026-12-02）：`write_package` / `rewrite_package` 改为
      预留索引区 + 单遍写，大包少一趟全量临时文件读写；单包索引缓存到
      `%LOCALAPPDATA%\LYPackTool\cache\index`，装备目录按 share/text/ini 与
      PckData 签名缓存到 `cache\catalog`；`read_asset()` 按索引偏移直接 seek，
      不再为单个图标 / 贴图重新解析整包；DDS（DXT1/3/5）预览优先走 Pillow。
      页头“清理缓存”删除 `cache` 目录与旧版 `%TEMP%\lypack_preview`，
      不影响配置和备份。
- [x] 优先加载覆盖层（2026-12-04，分支 `override`）：换装文件不再写入
      `obj_char_b/g`、`obj_weapon` 等大包，而是统一写入
      `res\lypack_override.package`，并把 `[lypack_override]` 放到
      `packages.ini` 最前面。客户端同名条目先加载者优先（实测
      `bin/fxpackage.dll` 的 `PackFileSys::LoadConfig` 会跳过后面包）。
      覆盖包支持 xmod / dds / ini / xml；写入前临时文件 + 内容校验，
      `packages.ini` 自动备份并原子写入；按记录恢复只删覆盖条目。
      资源索引按 `packages.ini` 顺序建立，预览与游戏实际加载一致。
      应用/加载/恢复增加全屏加载遮罩，大包读取期间窗口保持响应。
      真实客户端硬链接副本实测：886→136 生成约 2.1MB / 10 个文件的覆盖包，
      原始 obj_char_g.package 未变；撤销后 packages.ini 字节级还原。
- [x] alias 模型指向快速模式（2026-12-03 实现，**2026-12-05 废弃并移除**）：
      实测只改 `share.package` 的 `itemartstatic.ini` / `card.ini` 模型引用，
      客户端不会应用，游戏内外观不变；该模式未对外发布，只停留在开发阶段。
      已删除 `aliasplan.py`，并移除 `MODE_ALIAS`、`model_patches`、
      `ArtItem.model_refs` 与历史 alias 恢复分支。新换装统一走文件替换
      （优先加载覆盖层），不再保留 alias 兼容代码。
      风物志服装仍按 `Cloth/Pants/Shoes/Hat` 逐部件处理，目标缺部件保留当前。
- [x] 写入事务（2026-12-03）：`ly/core/transaction.py` 先预检、生成临时包，
      再统一改名提交；失败/取消自动回滚，崩溃后按 `.lypack_txn.json` 恢复。
      写盘前检查磁盘空间；配置、PckData 提取改为原子替换。
- [x] 换装窗口表格优化（2026-12-04）：`替换记录`新增“武技外观”列
      （是否整套外观武技），移除“批次”列；没有待处理记录时
      “重新应用待处理”按钮置灰。`替换记录` / `待修改清单` /
      `恢复到最初状态` 三个表格改用 `ly/ui/widgets.py::AdaptiveColumns`
      按窗口宽度分配列宽：时间 / 状态 / 大小固定，资源名称 / 路径 / 类型
      自适应，超出列宽的文字以“…”截断。
- [x] 演示数据自测全通过（`test_pck.py`、`test_features.py`）。
- [x] 真实客户端资源包读取校准（2026-12-01）：53 个 `.package` 全部可打开；
      已支持 `flags & 4` 的加密索引、`u64` 偏移与版本化头部。
- [x] 换装数据链路校准：`equipment.ArtPack -> itemartstatic`、`card.ConfigID -> itemartstatic`、
      `stringname.idres`（UTF-8 BOM）中文名回查；真实目录 29410 条可浏览条目。
- [x] 换装文件级映射：`_d/_n/_s` 与旧版 `base/s/_h` 贴图角色互认，`.mtl` 引用重写；
      按目标包分组写回；武器 xmod 内部引用的缺失贴图按源文件名追加。
- [x] 大包写回优化：`pck.rewrite_package()` 只压缩被替换条目，其余压缩流原样搬运；
      实测 592MB `obj_char.package` 替换 1 个条目耗时约 1.2 秒。
- [x] 武器贴图修复（2026-12-02）：`.xmod` 内部直接引用贴图文件名，目标目录没有的
      文件按源文件名追加；`rewrite_package()` 支持新增/删除条目，按记录恢复会删除追加项。

---

## 6. 真实客户端校准结果（2026-12-01）

> 实测客户端：`E:\Game\OnlinePlate\游戏蜗牛\9yinjh`。
> 只读校验已全部完成；2026-12-02 用户已进游戏确认**武器风物志和衣服风物志换装生效**，
> 批量、还原与其他类型仍按本节末尾清单继续验证。

### P0：资源包格式与路径（已完成）

- [x] `res` 下共有 53 个 `.package`；`ini / icon / text / share / obj_char` 均存在，大小写一致。
- [x] 真实 PCK0：`u16 version`（0x0F）+ payload（flags / key / count / data_start），
      索引记录使用 `u64 offset`；`flags & 4` 表示索引流加密。
- [x] 加密索引可在本进程内 `LoadLibrary` 客户端 `bin64\fxpackage.dll` 后按 RVA `0xD0A0`
      解密，不需要注入游戏；53 个包全部解析成功。
- [x] 4 个数据文件均在预期包内：`text.package` 的 `stringname.idres`；
      `share.package` 的 `itemartstatic.ini` / `equipment.ini` / `card.ini`。
- [x] 编码实测：`equipment.ini` / `card.ini` 为 GBK（含 GB18030 扩展字节）；
      `stringname.idres` / `desc2.idres` 为 **UTF-8 带 BOM**，不是 GBK。
- [x] 选目录时已加早期校验：缺包、打不开加密索引、包内缺数据文件都会给出具体原因。
- [x] `_find_entry()` 仍然先精确匹配；仅文件名兜底命中时会写入警告，不再静默。

### P0：换装字段与条目命名（已完成）

- [x] `equipment.ini` **不含模型路径**，只给 `ArtPack` 数字；必须经
      `itemartstatic.ini[ArtPack] -> MaleModel / FemaleModel / Photo` 关联。
- [x] `card.ini` 用 `ConfigID` 关联 `itemartstatic`，`MaleModelData/FemaleModelData`
      是 `类型,路径`（可能用 `;` 多部件、用 `,` 多路径）。
- [x] `NeedSex`：`0=男`、`1=女`、`2=男女通用`；模型字段确实分列男女。
      界面已增加“性别”选择，只替换所选性别的模型。
- [x] `QName` 在装备内唯一，可作装备键；但不能把 card 段也按 QName 合并，
      否则风物志条目会被吞掉。card 使用 `card:<段号>` 独立键。
- [x] 模型路径有两种形态：完整 `obj\char\b_x\b_x`（补 `.xmod`）与裸 stem（如 `blade_0001`）；
      已按包内索引解析，找不到时记录数量并跳过，不猜路径。
- [x] 真实模型是多文件目录：`.xmod` + `.dds` + 可选 `.mtl` / `_physx.chb/.cth`；
      已按角色映射 `_d/_n/_s` 与旧版 `base/s/_h`，并在目标目录有 `.mtl` 时重写贴图引用。
- [x] `stringname.idres` 是界面显示名来源（如 `junzi01=清音衫`、`card_item_1693=烟柳任行`）；
      已优先用它回查中文名，`equipment.ini` 的 `Name` 作为回退。
- [x] 换装分类（2026-12-01）：`card.ini` 的 `MainType=1/2/3` 分别对应
      风物志武器 / 服装 / 坐骑；武器细分由 `ItemType`（102/105/101/104/108/107/
      103/106/127/126/129）映射到 11 类。身份装取 `equipment.ini` 的
      `EquipType=Suit/NewSuit`，再按 `attire_origin.ini` 白名单归入
      宗派 / 势力 / 隐世 / 世家 / 帮会 / 生活，`fashion_suit.ini[activity]`
      归入“玩法”；白名单缺失时才退回 QName 前缀推断。
- [x] 风物志饰品（2026-12-02）：`MainType=5` 是“挂件”，`SubType` 区分部位
      （1 手部、2 腰部、3 背部、4 披风、5 面具），统一开放为类型“饰品”、
      分类“风物志”；模型都在 `obj_other.package` 的
      `obj\part\part_waist_*` 目录。
- [x] 风物志图标（2026-12-02）：`gui\special\card\<段号>.png` 是卡牌实际图标，
      服装/武器/坐骑分别 409/352/31 条全部命中；`itemartstatic` 的段号会与
      武器美术 ID 撞号，**不能**作为卡牌图标的兜底。
- [x] 当前身份装真值表（2026-12-02）：`res\ini\ui\attire\attire_origin.ini`
      按段名 `school_* / force_* / newschool_* / shijia_* / guild / life`
      列出当前可用身份装；`fashion_suit.ini` 含更多小体型/旧活动变体，不能整体
      判断“当前是否有效”。白名单命中 QName、`[段名]` 或 `source_section`，
      分类以白名单段名为准。
- [x] 身份装分组名来源（2026-12-02）：`interface.idres` / `phrase.idres`
      实测覆盖 39/41 个段名（少林、武当、峨眉、第一轩、西山古墓、望辉洲…）；
      仅 `newschool_tianya`（天涯海阁）和 `newschool_wanghui`（望辉洲）需内置兜底。
      `origin_main.ini` 的 1/2/3/4 只是“门派/势力/隐士/世家”一级分类，
      `school_cloth.ini` 是门派校服映射，两者都不是列表二级分组。
- [x] 星垂城校服真值（2026-12-02）：`share\trade\shop.ini` 的星垂城商店
      售卖 `newsl01/02/03`、`newwd01/02/03` 等 8 派 × 3 档；对应模型
      `obj\char\b_newXX01..03` / `g_newXX01..03` 均存在。`newXX10` 只在
      `origin_marry_item.ini` 出现，不在商店和 `fashion_suit.ini` 宗派段，
      不作为星垂城三套收录。
- [x] 预览路径索引已校准：真实目录首次建索引约 8 秒内完成（含 2.9 万条目录解析），
      索引缓存按包大小 / 修改时间失效；单包索引持久化到
      `%LOCALAPPDATA%\LYPackTool\cache\index`，二次启动只加载变化的包。

### P0：游戏进程检测（代码已校准，待实机确认）

真实客户端根目录下的可执行文件：`fxlaunch.exe`（启动器）、`bin64\fxgame.exe`（主程序）、
`bin64\fxres.exe`（资源工具）、`bin64\gamefetchex.exe`（更新辅助）。
`gameproc.find_game_processes()` 除了按进程名，还会匹配“可执行文件位于游戏根目录下”，
因此上述进程都会被拦截；`sgptray.exe` 位于系统目录，不会被误判。

- [x] `res` 的上一级就是游戏根目录（`9yinjh`）。
- [ ] 实机验证：未启动 / 启动器打开 / 进入游戏 / 退出游戏 四种状态下的检测结果。
- [ ] 确认启动器退出后是否残留，以及 `fxres.exe` 是否应该允许同时运行。
- [ ] 如受保护进程读不到路径，确认 UI 的“请自行退出游戏”提示是否足够。

### P0：端到端演练（需要人工进游戏）

- [ ] **先复制**一份目标模型包（如 `obj_char_g.package`）到临时 res 目录，
      用同结构的副本做写入测试，不要直接改真客户端。
- [x] 只读演练：真实 `obj_char_g.package` 副本替换 1 个条目后重新打开，
      条目内容正确、相邻条目未变、文件头为明文索引；592MB 包耗时约 1.2 秒。
- [x] 副本端到端演练：`obj_char_g.package`（3.27GB）从副本执行
      “清音衫 → 冰魄”4 个条目替换，写回后逐个条目与目标源文件字节一致；
      再按记录恢复，4 个条目全部回到原包字节。旧版本实测应用约 58 秒、
      恢复约 37 秒（包含生成 3.2GB 原始备份与滚动快照）；新策略不再生成
      滚动快照，首次之后不再复制整包。
- [x] 武器副本演练：`obj_weapon.package`（2.4GB）执行
      “九天揽月琴 → 凰台游梦”，20 个条目（含 13 个按源文件名追加的贴图）
      写回后全部与源文件一致；恢复后新增贴图被删除、原有条目回到原包字节。
      应用约 29 秒、恢复约 23 秒。
- [x] 单件换装进游戏确认（2026-12-02）：
      服装“清音衫 → 冰魄”、武器“九天揽月琴 → 凰台游梦”均生效；
      武器贴图缺失问题已由“按 xmod 引用追加源贴图”修复。
- [ ] 单件“恢复到最初状态” → 再进游戏确认恢复（武器追加贴图也应在恢复后消失）。
- [ ] 批量换装（≥2 件，最好跨 `obj_char_b` / `obj_char_g`）→ 确认每个包只写一次、
      首次只生成 `orig_bak` → 恢复原始包 → 确认整批回退。
- [ ] 批量换装后，在“替换记录”里只恢复其中一项 → 确认其他项保持不变。
- [ ] 确认 `restore_bak`、按包裁剪记录、游戏更新后“待重新应用”流程正确。
- [ ] 确认游戏运行时“确认修改 / 恢复到最初状态 / 重建基线 / 恢复这一项”都会被拦截。

### P1：仍存在的缺口

- [ ] `.patch` 包目前以读取 / 解包为主；补丁目标名（`源\0目标`）写回行为未在真实补丁包验证。
- [x] DDS 抽样（obj_char / obj_char_g / obj_item / obj_weapon / map_tex 各 400 张）：
      只有 DXT1 / DXT3 / DXT5 与未压缩，未发现 DX10/BC5；现有解码覆盖实际用到的格式。
- [ ] 图标替换暂不执行：真实图标在 `icon.package`（约 580MB），为一张图标重写整包不划算；
      当前只做图标预览，换装只改模型包。若以后要做，需先实现“单条目增量写回 + 只备份索引”。
- [ ] 资源包管理页的“另存为 / 覆盖原文件”不检查游戏是否运行。
- [ ] 替换记录仍按 `res` 绝对路径存进 `config.json`；移动客户端后记录会“消失”。
- [ ] `run_game()` 启动 `fxlaunch.exe`；若客户端更换启动器需同步。
- [x] 大包写回：`rewrite_package()` 只压缩被替换条目，其余压缩流原样复制；
      UI 已有进度与取消。

---

## 7. 下载最新客户端后的执行清单

1. **只读盘点**：记录客户端版本、安装目录、`res` 目录结构，截图/文本保存。
2. **导出包内路径**：用下面的脚本列出 `res` 下所有包的内部条目，与第 6 节假设逐条比对。
3. **打开真实包**：用工具的“资源包管理”打开 `ini.package` / `share.package` / `obj_char.package`，
   确认能正常读取、搜索、预览；记录异常条目。
4. **跑现有测试**：先确保 `test_pck.py`、`test_features.py` 全过，再动真实数据。
5. **小范围试改**：复制一份 `obj_char.package` 到临时 res 目录，按第 6 节做单件换装与还原。
6. **再动真客户端**：确认无误后，关闭游戏，备份，单件试改；每次改完进游戏验证。
7. **回填代码与文档**：修正 `SOURCE_PACKAGES` / `DATA_FILES` / 字段映射 / `GAME_EXE_NAMES`，
   更新本节勾选状态、README 和测试用例（测试数据继续用合成 demo，不要提交真实资源）。

### 只读导出脚本

在 `lypack/` 目录下运行（把 `res` 改成实际路径）：

```python
from pathlib import Path
from ly.core.pck import PckPackage

res = Path(r"D:\Games\AgeOfWushu\res")
for pkg_path in sorted(res.glob("*.package")):
    try:
        with PckPackage.open(pkg_path) as pkg:
            print(f"\n### {pkg_path.name}  ({pkg.count} entries)")
            for entry in pkg.entries:
                print(entry.name)
    except Exception as exc:  # noqa: BLE001
        print(f"!! {pkg_path.name}: {exc}")
```

重点在输出里搜索：`stringname`、`itemartstatic`、`equipment.ini`、`card.ini`、
`obj_char`、`.xmod`、`.dds`，据此校正路径常量。

---

## 8. 已知风险

- 服装与武器的文件级映射（`_d/_n/_s` ↔ `base/s/_h`、xmod 内嵌贴图名）已在游戏内确认；
  坐骑、饰品、身份装等类型仍建议先用副本 + 小号验证。
- 写回后索引固定为明文（`flags=0`）；`obj_char_g` 与 `obj_weapon` 已实测可被游戏加载。
  若其他包出现异常，优先怀疑加密标志或包内条目结构差异。
- 进程检测依赖可读取进程路径；受保护进程可能读不到，需用实机验证。
- `_find_entry()` 的文件名兜底可能误命中；已改为“精确优先 + 兜底记警告”，
  真实数据目前全部精确命中。
- 身份装归类依赖 `IDENTITY_RULES` 里的 QName / 段名前缀；客户端新增门派、势力或
  世家时，需要同步补充前缀，否则会落到“其他”。改了前缀后要跑
  `tests/test_features.py::test_swap_filters` 并抽查真实目录归类数量。
  二级分组名优先从 `interface.idres / phrase.idres` 读取；新增段名若暂无中文名，
  会在列表里只显示“身份装·大类”，需要补 `IDENTITY_SUBGROUP_LABELS` 兜底。
  星垂城校服依赖 `fashion_suit.ini` 宗派段的 `newXX01..03`；客户端若改成
  其它命名或增加第 4 档，需要同步调整 `STAR_CITY_RE` / `STAR_CITY_TIERS`。
- 坐骑收录 `card.ini` 的 `MainType=3`（风物志战马）和 `new_ride.ini` 的普通坐骑，
  按 `show_ride.ini` 分为战马 / 珍兽 / 机关 / 趣味。普通坐骑的真实模型入口是
  `res\ini\npc\<stem>.ini` 的 `horse` / `bridge`，不能只按 itemartstatic 里的
  裸路径解析；少数组合坐骑只有 `[COMPOSITE] mount=`。水下坐骑可能缺
  `Tpose_02.xmod`，此时保留 body 部件，bridge 不参与替换。
- “常驻饰品”特效模式只是把来源 `effectmodel.ini` 复制到目标目录，
  依赖目标模型存在相同骨骼（如 `Model::ZZZ01`）；骨骼不一致时可能不显示或位置偏移。
  该模式不修改 `actioneffect.xml`，因此不会让服务器未启用的外观武技变成可用；
  特效只在安装了同一份修改的客户端上可见。
- “整套外观武技”当前状态：
  - 2005 金顶绵掌·莲华：已进游戏确认，7 个主技能全部生效；fly / hurt 实测
    会跟随主技能变化，die 未单独测试。其他玩家 / NPC 在本机也会显示新特效。
  - 2021 谪仙剑法·春翠：默认块是 `wuji_CS_em_ynjf01..07`；第 8 式（怒气招）
    默认拆成 `wuji_CS_em_ynjf08_1..3`，已按 `08_1 -> 08a`、`08_2 -> 08b`、
    `08_3 -> 08c` 补充映射。7 个普通技能与第 8 式均已实测生效。
  - 2006 神箭九策·龙焰（盘龙腾焰弓）：旧版只替换 `CS_jh_sjjc*` 默认块，
    客户端实际走 `wuji_*` / `hj_*` 时完全看不到变化，表现为“只有模型生效”。
    现在改为动作表覆盖，`CS_*` / `wuji_*` / `hj_*` / `wuji_hj_*` 与空中式
    全部指向 `fwz_CS_jh_sjjc*`，待实机确认。
  - 2016 洞天箫法·鸾歌（鸾歌有信）：第 7 式默认由 `wj_yxjf07_L1..L6`
    蓄力块和 `yxjf07_01..05` 变招组成；旧版只匹配到 6/7 个技能，第 7 式
    与变招不会变化。现在第 7 式走 `fwz_CS_jz_yxjf07` 动作段落，包含
    `_1.._4`、`_baoqi`、`_fh` 等完整子特效，待实机确认。
  - 其余风格由 `wuji.ini` + `actioneffect.xml` 自动发现，均标注“待验证”；
    弹窗会显示 `matched / total`，部分匹配（如 2013 只匹配 1/8）可能只替换
    部分技能，应用前请确认计数。替换默认块后，本机看到的其他玩家 / NPC
    使用同一招式时也会变成外观特效，但不会影响他们自己的屏幕。
- 身份装是一整身 `Suit` 模型，风物志服装是衣/帽/裤/鞋分部件；两者结构不同，
  已禁止互转。风物志目标缺少头部时，只替换存在的部件，缺失部件保持原样。
- 备份是完整文件副本，`obj_char_b/g` 单个包约 3.2GB；新策略最多保留
  4 个 `orig_bak` + 4 个 `restore_bak`（坐骑两个包按需）。首次对真实模型包
  动手前仍请确认磁盘空间。
- 游戏更新后，旧 `orig_bak` 会被指纹检测标记为过期；重建基线会删除旧备份，
  并把旧换装记录转为“待重新应用”。如果当前包仍包含旧换装，重建前应先确认
  当前外观是否已是官方状态，避免把旧外观烘进新基线。
- `rewrite_package()` 依赖原包里未被替换条目的 zlib 流可直接搬运；如果某客户端版本
  对条目数据做了额外编码（当前 53 个包未发现），需要重新评估。
- 真实 `equipment.ini` 约 12MB / 2.9 万条，首次加载目录约 8 秒；这是后台线程
  完成的，但低配机器可能更慢。之后会命中 `%LOCALAPPDATA%\LYPackTool\cache`
  下的索引 / 目录缓存，通常 1 秒内完成；清理缓存后首次会重新建立。
- `ttkbootstrap` 是可选依赖；所有 UI 改动都必须在未安装它的 clam 回退主题下也能正常显示。
  不要换回 sv-ttk：它是 PNG 贴图主题，每个 ttk 控件重绘都要做 alpha 合成，
  实测切页 400~460 ms、抽屉 36 ms/帧（ttkbootstrap / clam 约 35~110 ms、6 ms/帧）。
- 资源索引按 `res` 目录缓存在内存中：首次预览需要扫描目录下所有 `.package`，
  真实客户端上会占用几十 MB 内存与数秒耗时（在后台线程进行，不阻塞界面）；
  目录内包文件的大小 / 修改时间变化时会自动重建。
