# saya · IronKnight_Unpacker

**刀锋铁骑（IronKnight / TieJi）** VFS 资源包脱机解包器。无需运行游戏，直接从 `.vfs` 归档中还原出全部客户端资源（XML 配置表、NIF 模型、DDS 贴图、Havok 物理、Scaleform UI、Shader 等），并**恢复真实文件路径/文件名**。

> 该游戏基于 **Gamebryo 2.6 (Emergent) + 腾讯自研客户端框架**。本工具通过对客户端进行逆向分析，还原了其自定义 VFS 归档格式，并实现纯 Python 的离线解包。

---

## 快速开始

```bash
# 1. 解开归档（magic 猜扩展名 + 内容标签命名）
python vfs_unpack.py data1 --vfs-dir=/path/to/game/vfs --out-dir=./out

# 解开全部四个归档（actor / data1 / map / model）
python vfs_unpack.py all --vfs-dir=/path/to/game/vfs --out-dir=./out

# 2. 恢复真实文件路径/文件名（读取 VFS 尾部明文路径表）
python build_name_map.py actor --vfs-dir=/path/to/game/vfs --out-dir=./out
python build_name_map.py all   --vfs-dir=/path/to/game/vfs --out-dir=./out
```

仅需 **Python 3.6+**，无第三方依赖（只用标准库 `zlib` / `hashlib` / `struct` / `csv`）。

### 参数

| 参数 | 说明 |
| --- | --- |
| `<name>` | 归档名：`actor` / `data1` / `map` / `model`，或 `all` 表示全部 |
| `--vfs-dir=DIR` | `.vfs` 文件所在目录（默认：当前工作目录） |
| `--out-dir=DIR` | 输出根目录（默认：当前目录下的 `out/`） |
| `--verify` | （仅 unpack）与运行期 dump 的明文做 MD5 交叉校验 |
| `--plain-dir=DIR` | （仅 unpack）运行期明文目录（默认 `C:/Windows/Temp/tieji_vfs`） |
| `--limit=N` | （仅 unpack）每个归档最多解 N 个文件（调试用） |

### 输出

每个归档解到 `out/<name>/`，并生成：

- `_manifest.tsv`：解包清单（index / offset / size / ext / blocks / md5 / label / filename）
- `_name_map2.tsv`：（`build_name_map.py` 生成）`原始文件名 → hash文件名 → 完整相对路径`

解包命名规则：

```
{6位索引}_{标签}_{数据偏移}{扩展名}   # 有内容标签时
{6位索引}_{数据偏移}{扩展名}           # 无标签时
```

标签来源：XML Name、GFX 面板名、JSON 键名、Havok 类型/骨架名（`anim`/`skel`/`behavior_*`）等。

---

## VFS 格式说明（逆向结论）

解包器基于对客户端的静态 + 动态逆向，确认了以下存储模型：

- **文件头保留 `0x800` 字节**，数据区从偏移 `0x800` 开始。
- 数据区由**连续的 zlib block** 组成（标准 `78 xx` zlib 流，**无 XOR、无自定义加密**）。
  - 早期以为的 “XOR 0x22 / 0xCC” 实际只作用于**文件头与尾部目录**，数据块本身是明文 zlib。
- 每个逻辑文件按 **`0x4000`（16 KB）** 分块压缩：
  - 除最后一块外，每块解压出恰好 `0x4000` 字节；
  - 最后一块解压出 `< 0x4000` 字节 → 即文件结束标志。
- 因此顺序贪婪解压 block，按 “raw < 16KB 即文件结束” 重组即可还原文件。
- 解压链（静态逆向）：
  `read(0x473150)` → `sub_474e20`（目录项查找）→ `sub_474d50`（分块循环）
  → `sub_474ca0`（单块 seek + read）→ `sub_BE3670` = **zlib `uncompress` 1.2.8**。
- 尾部有一张 **hash 目录**（记录步长 `0x2c` = 44 字节，XOR 0xCC），以路径 hash 索引。

### 支持识别的文件类型

`.nif`（Gamebryo 模型）、`.hkx`（Havok 物理）、`.mses`（网格）、`.gfx`（Scaleform Flash）、
`.dds` / `.png`（贴图）、`.xml`（属性表 / 配置）、`.shader`、`.luac`、`.json`、`.bnk` / `.wav`、`.txt` 等。

---

## 真实文件路径/文件名恢复

> **关键更新**：VFS 尾部除 hash 目录外，还存在 **明文相对路径表**，可脱机恢复真实文件名，无需 hook 运行期。

尾部结构（已逆向确认）：`[块表区][明文路径表]`

| 区域 | 格式 |
| --- | --- |
| 块表区 | 每条 12 字节 = `[comp_size u32][uncomp_size u32][phys_offset u32]`。`uncomp_size < 0x4000` 标志文件最后一块 |
| 明文路径表 | NUL 分隔相对路径，如 `../data/actors/avatar/a01_douli_1.nif`，与文件按原始打包顺序一一对应 |

对齐方法：`manifest`（按物理 offset 升序）与路径表**同序**，仅被 magic 未识别项（`.bin`）打断。`build_name_map.py` 用**类别同步双指针**（havok / nif / tex / …）消除累积错位。

实测（actor.vfs）：

- 对齐约 **9597** 对，**类别一致率 100%**
- 覆盖约 **9156** 个文件名（DDS 2725、NIF 1419）
- magic 交叉校验（DDS→DDS、NIF→NIF、hkt→behavior hkx）全部通过

输出示例 `_name_map2.tsv`：

```
original_name               hash_file                       full_path
a01_douli_1.nif             000000_800.nif                  ../data/actors/avatar/a01_douli_1.nif
a01_douli_d.dds             000010_14ad5d.dds               ../data/actors/avatar/a01_douli_d.dds
pub_siege_09a_d.dds         001230_19e8f7bf.dds             ../data/actors/.../pub_siege_09a_d.dds
```

---

## 已验证结果

- 单块文件与运行期 dump 明文 **MD5 100% 一致**（模型正确性验证通过）。
- 全量抽取约 **5.6 万个文件**，其中 XML 属性表（武器 / 战斗状态 / 音效 / 装备动作 / 属性资源）
  内容完整可读（gb2312 编码）。

## 已知限制

1. **多块大文件边界**：当某文件恰好落在 16KB 整数倍结尾、且后接无关块时，贪婪重组可能误接。
   单块文件与连续排布的大文件均正确；精确切分需破译尾部目录的 `data_offset` 字段。
2. **路径表覆盖**：部分 VFS（或某些段）可能没有明文路径表；此时 `build_name_map.py` 会跳过并提示。
3. **CRIWARE 段**（`CRID` / `@UTF`）：音视频容器，非 zlib，本工具跳过，需用 CRI 工具单独处理。

---

## 仓库文件

| 文件 | 说明 |
| --- | --- |
| `vfs_unpack.py` | 脱机解包（zlib 块重组 + magic 扩展名 + 内容标签命名） |
| `build_name_map.py` | 从尾部明文路径表恢复真实文件名映射 |
| `_skel_dict.txt` | （可选）Havok 骨架名字典，用于 hkx 文件标签 |
| `README.md` | 本文档 |

---

## 免责声明

本项目仅用于**技术研究与学习**（游戏引擎、归档格式、逆向工程）。请勿用于任何侵犯版权或违反相关法律法规的用途。游戏及其资源版权归原权利人所有。
