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
import os, sys, zlib, struct, hashlib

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
    manifest.write("index\toffset\tsize\text\tblocks\tmd5\tgt_match\n")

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
            with open(os.path.join(outdir, fname), "wb") as f:
                f.write(buf)
            manifest.write(f"{file_idx}\t0x{file_start_off:x}\t{len(buf)}\t{ext}\t{blocks_in_file}\t{md5}\t{gtm}\n")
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
