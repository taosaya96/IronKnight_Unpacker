# saya · IronKnight_Unpacker

**刀锋铁骑（IronKnight / TieJi）** VFS 资源包脱机解包器。无需运行游戏，直接从 `.vfs` 归档中还原出全部客户端资源（XML 配置表、NIF 模型、DDS 贴图、Havok 物理、Scaleform UI、Shader 等）。

> 该游戏基于 **Gamebryo 2.6 (Emergent) + 腾讯自研客户端框架**。本工具通过对客户端进行逆向分析，还原了其自定义 VFS 归档格式，并实现纯 Python 的离线解包。

---

## 快速开始

```bash
# 解开单个归档
python vfs_unpack.py data1 --vfs-dir=/path/to/game/vfs --out-dir=./out

# 解开全部四个归档（actor / data1 / map / model）
python vfs_unpack.py all --vfs-dir=/path/to/game/vfs --out-dir=./out
```

仅需 **Python 3.6+**，无第三方依赖（只用标准库 `zlib` / `hashlib`）。

### 参数

| 参数 | 说明 |
| --- | --- |
| `<name>` | 归档名：`actor` / `data1` / `map` / `model`，或 `all` 表示全部 |
| `--vfs-dir=DIR` | `.vfs` 文件所在目录（默认：当前工作目录） |
| `--out-dir=DIR` | 输出根目录（默认：当前目录下的 `out/`） |
| `--verify` | 与运行期 dump 的明文做 MD5 交叉校验 |
| `--plain-dir=DIR` | 运行期明文目录（默认 `C:/Windows/Temp/tieji_vfs`） |
| `--limit=N` | 每个归档最多解 N 个文件（调试用） |

### 输出

每个归档解到 `out/<name>/`，并生成 `_manifest.tsv` 清单：

```
index   offset      size    ext     blocks  md5                                 gt_match
0       0x800       1694    .xml    1       ab12...                             21933_65.xml
1       0xa1d       2249    .xml    1       cd34...
...
```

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
- 尾部有一张 **hash 目录**（记录步长 `0x2c` = 44 字节，XOR 0xCC），以路径 hash 索引，
  **不含明文文件名**。故离线解包用文件 **magic 猜扩展名 + 数据偏移编号**命名。

### 支持识别的文件类型

`.nif`（Gamebryo 模型）、`.hkx`（Havok 物理）、`.mses`（网格）、`.gfx`（Scaleform Flash）、
`.dds` / `.png`（贴图）、`.xml`（属性表 / 配置）、`.shader`、`.luac`、`.json`、`.bnk` / `.wav`、`.txt` 等。

---

## 已验证结果

- 单块文件与运行期 dump 明文 **MD5 100% 一致**（模型正确性验证通过）。
- 全量抽取约 **5.6 万个文件**，其中 XML 属性表（武器 / 战斗状态 / 音效 / 装备动作 / 属性资源）
  内容完整可读（gb2312 编码）。

## 已知限制

1. **多块大文件边界**：当某文件恰好落在 16KB 整数倍结尾、且后接无关块时，贪婪重组可能误接。
   单块文件与连续排布的大文件均正确；精确切分需破译尾部目录的 `data_offset` 字段（编码尚未完全还原）。
2. **文件名**：目录以 hash 存名，离线无法直接得到可读路径。恢复真实文件名需继续逆目录 offset 编码，
   或在运行期 hook `open`/`read` 抓取路径字符串。
3. **CRIWARE 段**（`CRID` / `@UTF`）：音视频容器，非 zlib，本工具跳过，需用 CRI 工具单独处理。

---

## 免责声明

本项目仅用于**技术研究与学习**（游戏引擎、归档格式、逆向工程）。请勿用于任何侵犯版权或违反相关法律法规的用途。游戏及其资源版权归原权利人所有。
