# AGENT.md — 九阴资源包工具（Python 重构版）

> 给后续接手的 AI / 开发者的工作说明。最后更新：2026-12-01。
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
   ├─ build.bat                 # PyInstaller 打包
   ├─ requirements.txt          # 可选依赖：ttkbootstrap / Pillow
   ├─ ly/
   │  ├─ core/
   │  │  ├─ pck.py              # PCK0 读写（核心格式，含加密索引 / 增量写回）
   │  │  ├─ respaths.py         # res 包内路径索引、模型路径解析、文本解码
   │  │  ├─ catalog.py          # 装备 / 风物志数据提取与目录构建
   │  │  ├─ modelplan.py        # 单个模型部件的文件角色映射（xmod/dds/mtl）
   │  │  ├─ swapper.py          # 换装配对、冲突检查、按包批量写回
   │  │  ├─ backup.py           # 原始备份 + 滚动快照
   │  │  ├─ recover.py          # 按换装记录从原始备份恢复单个资源
   │  │  ├─ history.py          # 已替换记录（按 res 目录保存）
   │  │  ├─ gameproc.py         # 检测游戏进程是否正在运行（新）
   │  │  ├─ dds.py              # DDS / DXT 解码
   │  │  ├─ imaging.py          # 图片预览转 PNG
   │  │  ├─ config.py           # %APPDATA%\LYPackTool\config.json
   │  │  └─ worker.py           # 后台任务 / 进度 / 取消
   │  └─ ui/
   │     ├─ app.py              # 主窗口（原生菜单栏已移除）
   │     ├─ archive_tab.py      # 资源包管理页
   │     ├─ swap_tab.py         # 一键换装页
   │     ├─ theme.py            # ttkbootstrap / clam 回退主题（含 DPI 换算）
   │     └─ widgets.py          # 卡片 / 预览 / 状态栏
   ├─ tools/make_demo.py        # 生成演示包与演示 res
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
python tests\test_pck.py       :: PCK0 读写闭环
python tests\test_features.py  :: DDS / 换装 / 备份 / 记录
build.bat                      :: PyInstaller 打包到 dist\LYPackTool
```

所有测试必须保持通过；新增功能优先补 `tests/test_features.py` 或新建同风格脚本测试。

---

## 4. 不可破坏的约定

1. **写包采用“临时文件 + 原子替换”**，中途失败不能破坏原包
   （见 `pck.py::write_package` / `pck.py::rewrite_package`）。
2. **换装写文件前必须备份**：首次修改某个包前生成 `<包名>.orig_bak`，
   每次应用 / 还原前生成 `<包名>.bak_时间戳`，默认保留最近 5 份。
3. **还原前也要备份当前状态**，保证还原操作本身可撤销。
4. **批量修改只写一次、只备份一次**；不要退化成逐件写盘。
5. **不要在仓库里提交真实客户端资源**、备份文件、`demo/` 之外的大文件。
6. 界面文案、注释、文档统一使用中文；UI 风格与现有 `theme.py` / `widgets.py` 保持一致。
7. 换装写盘前必须调用 `gameproc.find_game_processes()` 检查游戏进程，
   当前入口在 `swap_tab._require_game_closed()`（“确认修改 / 应用修改”和“还原备份”均已接入）。
8. 资源包内部路径使用 Windows 反斜杠；比较时统一 `replace("/", "\\").lower()`。
9. **按记录恢复只从各个包自己的 `*.orig_bak` 取数据**，只写回该记录涉及的条目，
   其他修改保持不变；写盘前仍生成快照。同一条目被其他装备的当前记录占用时必须拒绝恢复。
10. 真实 PCK0 头部是 `u16 version + payload`（不是旧的 `u16 name_len + u32 reserved`）；
    索引记录偏移是 `u64`。`flags & 4` 表示索引区被流加密，需要调用客户端
    `bin64\fxpackage.dll`（本版本 RVA `0xD0A0`，可用环境变量覆盖）。
11. 写回时索引固定写成明文（`flags=0`）；未替换条目的 zlib 压缩流必须原样搬运，
    不能为了改 2~4 个文件把 3GB 的模型包整体解压重压。
12. 换装优先只改**目标目录中已存在的条目**；但武器 `.xmod` 内部直接写贴图文件名，
    目标目录没有的贴图必须按源文件名追加，否则模型换了、贴图仍显示旧的。
    追加条目会写进换装记录，按记录恢复时删除；模型可能分布在 `obj_char_b/g`、
    `obj_weapon`、`obj_npc` 等包，写盘按目标包分组。

---

## 5. 当前已完成状态（2026-12-01）

- [x] PCK0 解包 / 打包 / 编辑 / 预览；`.BAK` / `配置.LYS` 工作流。
- [x] 一键换装：读取 ini 数据、单件/批量替换、备份、还原、替换记录。
- [x] 换装类型筛选（2026-12-01）：服装 / 武器 / 坐骑；服装再分身份装
      （宗派、势力、隐世、世家、帮会、生活、玩法）与风物志服装；
      武器按风物志 11 类细分；坐骑只开放战马。界面与 `swapper.plan_batch()`
      双层校验：性别必须一致、武器类型必须一致、身份装与风物志服装禁止互转。
- [x] 身份装白名单（2026-12-02）：以 `res\ini\ui\attire\attire_origin.ini`
      为“当前版本可用身份装”的唯一依据；不在白名单的旧身份装（如小体型
      `s_emei_1_g`）隐藏，并输出隐藏数量。分类按新版服装界面：
      宗派/势力/隐世/世家/帮会/生活/玩法；其中“玩法”取
      `res\ini\form\fashion_suit.ini` 的 `[activity]` 段。
- [x] 风物志部件替换（2026-12-02）：`整套 / 仅衣服（衣/裤/鞋） / 仅头部`。
      衣服与头部共用目录时，`_h` / `_hs` 文件按部位过滤，避免“仅衣服”误换头部。
- [x] 风物志图标校准（2026-12-02）：`card.ini` 条目的图标统一取
      `gui\special\card\<段号>.png`，服装/武器/坐骑实测 409/352/31 条全部命中；
      不再用 `itemartstatic` 的段号兜底，避免与武器美术 ID 撞号。
- [x] 性别筛选移入换装筛选栏，仅类型=服装时渲染并参与过滤。
- [x] 预览图自适应缩放：`fit_photo()` 优先用 Pillow 做等比放大/缩小，
      未安装 Pillow 时回退 Tk 的 `zoom` / `subsample`；换装页与资源包预览共用。
- [x] 移除顶部原生菜单栏：预览开关 / 压缩级别移入资源包工具条，使用说明放到页头，
      `Ctrl+O` / `Ctrl+F` / `F1` 快捷键保留。
- [x] 换装前检测游戏进程：命中 `fxgame.exe` / `fxlaunch.exe`，或进程可执行文件位于
      `res` 目录的上一级之下时，禁止“确认修改 / 应用修改 / 还原备份”。
- [x] “待修改清单”和“替换记录”统一为底部抽屉（互斥打开、同一套动画与遮罩）；
      破坏性的“还原备份”仍使用独立确认窗口。
- [x] “替换记录”支持**恢复这一项**：从原始备份 `orig_bak` 提取该记录的条目写回，
      不重置整包还原点；其他装备的修改保持不变，冲突时拒绝并提示。
- [x] 性能优化（面向核显 / 大包）：资源查找改为一次性包内路径索引；预览解码与
      PNG 编码移到后台线程并复用缓存；DDS 解码与缩放改用批量写法（DXT1 约 2 倍、
      缩放约 4 倍，并修复非 4 倍数高度越界）；列表搜索防抖、Treeview 分批插入，
      大列表填充时临时隐藏 Treeview 避免逐块重绘；EquipPicker 批量插入 Listbox；
      抽屉遮罩不再逐帧更新 Toplevel 几何。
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
- [x] 风物志图标（2026-12-02）：`gui\special\card\<段号>.png` 是卡牌实际图标，
      服装/武器/坐骑分别 409/352/31 条全部命中；`itemartstatic` 的段号会与
      武器美术 ID 撞号，**不能**作为卡牌图标的兜底。
- [x] 当前身份装真值表（2026-12-02）：`res\ini\ui\attire\attire_origin.ini`
      按段名 `school_* / force_* / newschool_* / shijia_* / guild / life`
      列出当前可用身份装；`fashion_suit.ini` 含更多小体型/旧活动变体，不能拿它
      判断“当前是否有效”。白名单命中 QName、`[段名]` 或 `source_section`，
      分类以白名单段名为准。
- [x] 预览路径索引已校准：真实目录首次建索引约 8 秒内完成（含 2.9 万条目录解析），
      索引缓存按包大小 / 修改时间失效。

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
      再按记录恢复，4 个条目全部回到原包字节。应用约 58 秒、恢复约 37 秒
      （包含生成 3.2GB 原始备份与快照）。
- [x] 武器副本演练：`obj_weapon.package`（2.4GB）执行
      “九天揽月琴 → 凰台游梦”，20 个条目（含 13 个按源文件名追加的贴图）
      写回后全部与源文件一致；恢复后新增贴图被删除、原有条目回到原包字节。
      应用约 29 秒、恢复约 23 秒。
- [x] 单件换装进游戏确认（2026-12-02）：
      服装“清音衫 → 冰魄”、武器“九天揽月琴 → 凰台游梦”均生效；
      武器贴图缺失问题已由“按 xmod 引用追加源贴图”修复。
- [ ] 单件“改回原来” → 再进游戏确认恢复（武器追加贴图也应在恢复后消失）。
- [ ] 批量换装（≥2 件，最好跨 `obj_char_b` / `obj_char_g`）→ 确认每个包各 1 份快照 →
      还原该批次 → 确认整批回退。
- [ ] 批量换装后，在“替换记录”里只恢复其中一项 → 确认其他项保持不变。
- [ ] 确认备份命名、保留份数、替换记录与多包备份（`;` 分隔）对应正确。
- [ ] 确认游戏运行时“确认修改 / 还原备份 / 恢复这一项”都会被拦截。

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
- 坐骑目前只收录 `card.ini` 的 `MainType=3`（战马）；`new_ride.ini` 里的普通坐骑
  没有可用的模型路径映射，暂未纳入“普通战马 ↔ 风物志战马”替换。
- 身份装是一整身 `Suit` 模型，风物志服装是衣/帽/裤/鞋分部件；两者结构不同，
  已禁止互转。风物志目标缺少头部时，只替换存在的部件，缺失部件保持原样。
- 备份是完整文件副本，`obj_char_b/g` 单个包约 3.2GB，原始备份 + 5 份快照可能占用
  10GB 以上。首次对真实模型包动手前请确认磁盘空间。
- `rewrite_package()` 依赖原包里未被替换条目的 zlib 流可直接搬运；如果某客户端版本
  对条目数据做了额外编码（当前 53 个包未发现），需要重新评估。
- 真实 `equipment.ini` 约 12MB / 2.9 万条，加载目录约 8 秒；这是后台线程完成的，
  但低配机器可能更慢。
- `ttkbootstrap` 是可选依赖；所有 UI 改动都必须在未安装它的 clam 回退主题下也能正常显示。
  不要换回 sv-ttk：它是 PNG 贴图主题，每个 ttk 控件重绘都要做 alpha 合成，
  实测切页 400~460 ms、抽屉 36 ms/帧（ttkbootstrap / clam 约 35~110 ms、6 ms/帧）。
- 资源索引按 `res` 目录缓存在内存中：首次预览需要扫描目录下所有 `.package`，
  真实客户端上会占用几十 MB 内存与数秒耗时（在后台线程进行，不阻塞界面）；
  目录内包文件的大小 / 修改时间变化时会自动重建。
