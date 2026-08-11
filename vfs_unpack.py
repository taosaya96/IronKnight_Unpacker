# -*- coding: utf-8 -*-
"""刀锋铁骑 VFS 脱机解包器（不依赖运行游戏）。

已实证的存储模型：
- 文件头 0x800 字节保留；数据区从 0x800 开始。
- 数据区 = 连续的 zlib block（raw deflate，zlib 头 78 xx，无 XOR、无自定义加密）。
- 每个逻辑文件被切成若干 block：除最后一块外，每块解压出恰好 BLOCK(0x4000) 字节；
  最后一块解压出 <= BLOCK 字节（含可能刚好 =BLOCK 的边界，见下）。
- 因此按顺序贪婪解压 block，并按“raw < BLOCK 即文件结束”重组即可还原全部文件。
- 文件名以 hash 存于尾部目录（XOR 0xCC），本工具用 magic 猜扩展名 + 顺序编号命名；
  若已有运行期 dump 的明文，可用 --verify 交叉校验内容一致性。

命名规则（优化后）：
  基础名 = {6位索引}_{数据偏移}{扩展名}，例如 000009_1a2e.xml
  若能从内容提取可读标签，则插入标签 = {索引}_{标签}_{偏移}{扩展名}：
    - XML(BTree)     取 Name 属性 → 行为树中文名（播放特效/DelayTime…）
    - XML(属性表/刷怪表) 取 Name / 根标签（SH_RES_*、EntityGroupInfo…）
    - GFX(Scaleform) 取内嵌面板名（Panel_DepotMain…）
    - JSON           取首个键名（EXTRACT_ATTACH_DESC…）
    - TXT            取内嵌原始文件名或首个可读 token（W_M_B_1H_DSJ_1.hkt…）
    - SHADER         取 #include 的头文件名（GeUber3DSMAX.fxh…）
  索引+偏移始终保留，确保文件名唯一且可回溯；_manifest.tsv 记录 label/filename 全量映射。

用法：
  # 默认在 --vfs-dir 指向的目录里找 <name>.vfs，解到 --out-dir/<name>/
  python vfs_unpack.py data1 --vfs-dir=D:/game/vfs --out-dir=D:/out
  python vfs_unpack.py all   --vfs-dir=D:/game/vfs            # 解全部
  python vfs_unpack.py data1 --vfs-dir=D:/game/vfs --verify   # 与运行期明文 md5 比对
  python vfs_unpack.py data1 --limit=500                      # 只解前 500 个文件

参数：
  <name>            actor / data1 / map / model，或 all 表示四个都解
  --vfs-dir=DIR     .vfs 所在目录（默认：当前工作目录）
  --out-dir=DIR     输出根目录（默认：当前工作目录下的 out/）
  --verify          与 --plain-dir 下的明文做 md5 交叉校验
  --plain-dir=DIR   运行期 dump 的明文目录（默认 C:/Windows/Temp/tieji_vfs）
  --limit=N         每个 vfs 最多解 N 个文件（调试用）
"""
import os, sys, zlib, struct, hashlib, re

# 默认路径（可被命令行参数覆盖）
VFS_DIR = os.getcwd()
OUT_ROOT = os.path.join(os.getcwd(), "out")
PLAIN_DIR = r"C:/Windows/Temp/tieji_vfs"

DATA_START = 0x800
BLOCK = 0x4000


def _find_next_zlib(data, start, size, probe=512, max_scan=0x2000000):
    """从 start 起找下一个能成功解压(>=4字节)的 zlib 头 78 xx。返回偏移或 -1。
    max_scan: 连续找不到超过该字节数则放弃（认定进入尾部目录/填充区）。"""
    j = start
    end = min(size - 2, start + max_scan)
    while j < end:
        if data[j] == 0x78 and data[j+1] in (0x01, 0x5e, 0x9c, 0xda):
            try:
                dd = zlib.decompressobj()
                o = dd.decompress(data[j:j+probe])
                if len(o) >= 4:
                    return j
            except Exception:
                pass
        j += 1
    return -1


def _sanitize(label, maxlen=40):
    """把标签清洗成安全的文件名片段：去非法字符、限长、保留中文。"""
    if not label:
        return ""
    # Windows 非法字符 + 控制字符 -> 下划线
    label = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", label)
    label = label.strip(" ._")
    # 去掉标签里自带的已知扩展名后缀，避免双扩展名（如 xxx.btree.xml）
    label = re.sub(r'\.(btree|xml|nif|dds|hkt|hkx|lua|txt|json|gfx|shader|fxh)$', "", label, flags=re.I)
    label = label.strip(" ._")
    if len(label) > maxlen:
        label = label[:maxlen]
    return label


# ── hkx（Havok）标签支持 ──────────────────────────────────────────────
# 说明：Havok 2014 packfile 里【动作名】(idle/attack/run) 被压缩/索引化存储，
#       明文挖不出来；能可靠拿到的只有【类型】和部分【骨架名】。
#       动作名真正的定义在 data1 的 XML（AttackDownFinish、2HLongBlade_Attack…），
#       客户端按路径 hash 去 actor.vfs 取动画，故 hkx→动作名需 hash 反查（另做）。
# 因此这里的标签策略：{类型}[_骨架名]，例如 anim_Camera / skel_Man_Default / behavior_Horse。

_SKEL_DICT = None  # 惰性加载的骨架名字典（长名在前）

def _load_skel_dict():
    """加载 out/actor/_skel_dict.txt；不存在则返回空表。"""
    global _SKEL_DICT
    if _SKEL_DICT is not None:
        return _SKEL_DICT
    _SKEL_DICT = []
    for base in (os.path.join(OUT_ROOT, "actor", "_skel_dict.txt"),
                 os.path.join(os.path.dirname(__file__), "_skel_dict.txt")):
        if os.path.isfile(base):
            try:
                with open(base, "r", encoding="utf-8") as f:
                    _SKEL_DICT = [ln.strip() for ln in f if ln.strip()]
                break
            except Exception:
                pass
    # 按长度降序，避免 Horse 抢先于 HorseDefault
    _SKEL_DICT.sort(key=lambda s: -len(s))
    return _SKEL_DICT


def hkx_classify(head):
    """按 Havok 类名判断 hkx 类型（只看头部即可）。
    优先级：animation > cloth > behavior > skeleton > physics > scene > other。"""
    has_anim = (b"hkaSplineCompressedAnimation" in head
                or b"hkaInterleavedUncompressedAnimation" in head)
    if has_anim:
        return "anim"
    if b"hclSimClothData" in head or b"hclClothData" in head:
        return "cloth"
    if b"hkbBehaviorGraph" in head or b"hkbProjectData" in head:
        return "behavior"
    if b"hkaSkeleton" in head:
        return "skel"
    if b"hkpRigidBody" in head or b"hkpConstraintData" in head:
        return "physics"
    if b"hkxScene" in head:
        return "scene"
    if b"hkaSkeletonMapper" in head:
        return "mapper"
    return "hkx"


def hkx_label(buf):
    """给 hkx 生成标签：{类型}[_骨架名]。失败返回类型名本身。"""
    head = buf[:0x4000]
    kind = hkx_classify(head)
    name = None
    if kind == "behavior":
        # 行为图：直接取 "XXX.hkb" 文件名（最可靠）
        m = re.search(rb"([A-Za-z0-9_]{2,40})\.hkb", buf)
        if m:
            cand = m.group(1).decode("latin1")
            if not cand.startswith(("hk", "Hk", "hK")):
                name = cand
    if name is None:
        # 用骨架名字典匹配（长名优先）。字典已剔除 Havok 类名/字段名假阳性。
        # 通用短名（无下划线且 <8 字符）需词边界，防 hkxCamera 类名误判。
        for sk in _load_skel_dict():
            enc = sk.encode()
            pos = buf.find(enc)
            if pos < 0:
                continue
            if "_" not in sk and len(sk) < 8:
                # 逐个出现点检查词边界（前后非字母数字才算独立词）
                ok = False
                while pos >= 0:
                    prev = buf[pos-1:pos]
                    nxt = buf[pos+len(enc):pos+len(enc)+1]
                    pa = prev.isalnum() if prev else False
                    na = nxt.isalnum() if nxt else False
                    if not pa and not na:
                        ok = True
                        break
                    pos = buf.find(enc, pos+1)
                if not ok:
                    continue
            name = sk
            break
    if name:
        return f"{kind}_{name}"
    return kind


def content_label(buf, ext):
    """从文件内容提取可读标签，用于文件名。失败返回 None。"""
    if ext in (".hkx", ".hkt"):
        return hkx_label(buf)
    b = buf[:1024]
    if ext == ".xml":
        # 提取根标签 + 可读属性
        try:
            text = b.split(b"\x00", 1)[0].decode("gb2312", "replace")
        except Exception:
            return None
        root = re.search(r"<([A-Za-z_]\w*)[\s>]", text)
        rootn = root.group(1) if root else "?"
        if rootn == "BTree":
            # 行为树：取 Name 属性（中文名）
            m = re.search(r'Name="([^"]{1,24})"', text)
            if m:
                lab = m.group(1)
                # 过滤掉纯数字/太短的
                if len(lab) >= 2 and not lab.isdigit():
                    return lab
        elif rootn in ("PropertySheet", "EntityGroupInfo") or rootn.startswith("SH_RES_"):
            # 属性表/刷怪表：优先取 Name，否则用根标签名本身
            for k in ("Name", "FileName", "ID"):
                m = re.search(k + r'="([^"]{1,24})"', text)
                if m:
                    lab = m.group(1)
                    if len(lab) >= 2:
                        return lab
            if rootn.startswith("SH_RES_"):
                return rootn
        # 只要根名有意义
        if rootn not in ("BTree", "Node", "Head", "root", "?"):
            return rootn
        return None

    if ext == ".gfx":
        # GFX 头后内嵌面板名（如 Panel_DepotMain）
        try:
            text = b.decode("latin1")
        except Exception:
            return None
        m = re.search(r"Panel_[A-Za-z0-9_]{2,24}", text)
        if m:
            return m.group(0)
        return None

    if ext == ".json":
        try:
            text = b.decode("utf-8", "replace")
        except Exception:
            return None
        m = re.search(r'"([A-Za-z_]\w{2,24})"\s*:', text)
        if m:
            return m.group(1)
        return None

    if ext == ".txt":
        # 有些 txt 内嵌原始文件名（如 xxx.hkt / xxx.nif）
        try:
            text = b.decode("latin1")
        except Exception:
            return None
        m = re.search(r'([A-Za-z0-9_]+\.(?:hkt|nif|kf|kfm|dds|tga|xml|txt|bnk|ini|csv))', text)
        if m:
            return m.group(1)
        # 否则取足够长的可读 ascii token（>=4）
        m = re.search(r'[A-Za-z][A-Za-z0-9_]{3,40}', text)
        if m:
            return m.group(0)
        return None

    if ext == ".shader":
        # 取 #include 的文件名或路径尾
        try:
            text = b.decode("latin1")
        except Exception:
            return None
        m = re.search(r'#include\s+"?([^"\n]+?\.(?:fxh|hlsli|hlsl|inc))', text)
        if m:
            # 取路径最后一段作为标签
            return re.split(r"[/\\]", m.group(1))[-1]
        return None

    return None


def sniff_ext(buf):
    b = buf[:32]
    if b.startswith(b"Gamebryo File Format"):
        return ".nif"
    if b[:4] == b"\x1bLua":
        return ".luac"
    if b[:4] == b"\x1e\x0d\xb0\xca":
        return ".hkx"          # Havok packfile
    if b[:4] == b"MSES":
        return ".mses"         # mesh
    if b[:4] == b"GFX\n" or b[:3] == b"CFX":
        return ".gfx"          # Scaleform Flash
    if b[:4] == b"\x89PNG":
        return ".png"
    if b[:4] == b"DDS ":
        return ".dds"
    if b[:4] == b"BKHD":
        return ".bnk"
    if b[:4] == b"RIFF":
        return ".wav"
    if b[:2] == b"PK":
        return ".zip"
    if b[:5] == b"<?xml":
        return ".xml"
    if b[:1] == b"{" and (b"\"" in b or b":" in b):
        return ".json"
    if b[:4] in (b"#inc", b"#ifd", b"#ifn", b"#def", b"// U", b"//\r", b"/* ", b"#pra"):
        return ".shader"
    if b[:1] == b"<":
        return ".xml"
    # printable ascii => txt
    printable = sum(1 for c in b if c in (9, 10, 13) or 32 <= c < 127)
    if printable >= len(b) - 1 and len(b) > 0:
        return ".txt"
    return ".bin"


def unpack(name, verify=False, limit=None):
    path = os.path.join(VFS_DIR, name + ".vfs")
    data = open(path, "rb").read()
    size = len(data)
    outdir = os.path.join(OUT_ROOT, name)
    os.makedirs(outdir, exist_ok=True)
    print(f"[*] {name}.vfs size=0x{size:x} -> {outdir}")

    # load plaintext ground-truth prefixes for verify
    gt = {}
    if verify and os.path.isdir(PLAIN_DIR):
        for fn in os.listdir(PLAIN_DIR):
            fp = os.path.join(PLAIN_DIR, fn)
            if not os.path.isfile(fp) or fn == ".keep":
                continue
            with open(fp, "rb") as f:
                d = f.read()
            gt.setdefault(len(d), []).append((fn, hashlib.md5(d).hexdigest(), d[:32]))

    pos = DATA_START
    file_idx = 0
    cur = bytearray()
    blocks_in_file = 0
    nfiles = 0
    nblocks = 0
    matched = 0
    manifest = open(os.path.join(outdir, "_manifest.tsv"), "w", encoding="utf-8")
    manifest.write("index\toffset\tsize\text\tblocks\tmd5\tlabel\tfilename\tgt_match\n")

    file_start_off = pos
    DIR_TAIL = 0x4000000  # 尾部目录区大小上限（超过则认定进入目录，停止）
    while pos < size:
        # try to decompress a zlib stream at pos
        if data[pos] != 0x78 or data[pos+1] not in (0x01, 0x5e, 0x9c, 0xda):
            # 遇到独立容器段（CRIWARE 音视频等），zlib 数据区到此结束
            if data[pos:pos+4] in (b"CRID", b"@UTF", b"CPK ", b"AFS2"):
                break
            # gap（非 zlib：可能是别的文件的非压缩数据/加密块）-> 跳到下一个可解压的 zlib 头
            nxt = _find_next_zlib(data, pos + 1, size)
            if nxt < 0:
                break
            # 丢弃当前未完成的累积（gap 打断了连续块，说明上一文件已在别处收尾）
            if cur:
                cur = bytearray()
                blocks_in_file = 0
            pos = nxt
            file_start_off = pos
            continue
        d = zlib.decompressobj()
        try:
            window = data[pos:pos + BLOCK * 3 + 4096]
            out = d.decompress(window)
            consumed = len(window) - len(d.unused_data)
            if consumed <= 0:
                nxt = _find_next_zlib(data, pos + 1, size)
                if nxt < 0:
                    break
                pos = nxt
                continue
        except Exception:
            nxt = _find_next_zlib(data, pos + 1, size)
            if nxt < 0:
                break
            pos = nxt
            file_start_off = pos
            cur = bytearray(); blocks_in_file = 0
            continue
        nblocks += 1
        cur += out
        blocks_in_file += 1
        pos += consumed

        if len(out) < BLOCK:
            # file end
            buf = bytes(cur)
            ext = sniff_ext(buf)
            md5 = hashlib.md5(buf).hexdigest()
            gtm = ""
            if verify:
                cand = gt.get(len(buf))
                if cand:
                    for fn, cmd5, _pref in cand:
                        if cmd5 == md5:
                            gtm = fn
                            matched += 1
                            break
            fname = f"{file_idx:06d}_{file_start_off:x}{ext}"
            # 尝试从内容提取可读标签，拼入文件名
            label = _sanitize(content_label(buf, ext))
            if label:
                label = label.replace(" ", "_")
                fname = f"{file_idx:06d}_{label}_{file_start_off:x}{ext}"
            with open(os.path.join(outdir, fname), "wb") as f:
                f.write(buf)
            manifest.write(f"{file_idx}\t0x{file_start_off:x}\t{len(buf)}\t{ext}\t{blocks_in_file}\t{md5}\t{label}\t{fname}\t{gtm}\n")
            file_idx += 1
            nfiles += 1
            cur = bytearray()
            blocks_in_file = 0
            file_start_off = pos
            if limit and nfiles >= limit:
                break

    manifest.close()
    print(f"    files={nfiles} blocks={nblocks} data_end=0x{pos:x}")
    if verify:
        print(f"    verify: {matched}/{nfiles} files matched ground-truth by md5")
    return nfiles, nblocks, matched


def main():
    global VFS_DIR, OUT_ROOT, PLAIN_DIR
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1
    verify = "--verify" in args
    limit = None
    for a in args:
        if a.startswith("--limit="):
            limit = int(a.split("=", 1)[1])
        elif a.startswith("--vfs-dir="):
            VFS_DIR = a.split("=", 1)[1]
        elif a.startswith("--out-dir="):
            OUT_ROOT = a.split("=", 1)[1]
        elif a.startswith("--plain-dir="):
            PLAIN_DIR = a.split("=", 1)[1]
    targets = [a for a in args if not a.startswith("--")]
    if not targets:
        print("error: 需要指定 <name>（actor/data1/map/model 或 all）")
        return 1
    names = ["actor", "data1", "map", "model"] if targets == ["all"] else targets
    for nm in names:
        unpack(nm, verify=verify, limit=limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
