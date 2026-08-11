# -*- coding: utf-8 -*-
"""重建 VFS 真实文件名映射（修正版）。

原理（已逆向确认）：
  VFS 尾部 = [块表区][明文路径表]。
  - 块表：每 12B = [comp_size u32][uncomp_size u32][phys_offset u32]，
    uncomp_size < 0x4000 标志一个文件的最后一块。
  - 路径表：NUL 分隔的明文相对路径（如 ../data/actors/avatar/xxx.dds），
    与文件按“原始打包顺序”一一对应。
  - manifest（vfs_unpack 产物）按物理 offset 升序 = 同一打包顺序，
    因此 manifest[i] <-> paths[i]，仅被 manifest 中 magic 未识别的
    .bin / 多块拆分项打断，用类别同步双指针消除累积错位。

输出 out/<vfs>/_name_map2.tsv：original_name<TAB>hash_file<TAB>full_path
（original_name 为原始 basename，小写）

用法：
  # 先解包，再恢复真实路径/文件名
  python vfs_unpack.py actor --vfs-dir=/path/to/vfs --out-dir=./out
  python build_name_map.py actor --vfs-dir=/path/to/vfs --out-dir=./out

  # 批量
  python build_name_map.py all --vfs-dir=/path/to/vfs --out-dir=./out
"""
import sys, os, struct, csv

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 默认路径（可被命令行覆盖）
VFS_DIR = os.getcwd()
OUT_ROOT = os.path.join(os.getcwd(), "out")


def _cat(ext):
    ext = ext.lower().lstrip('.')
    if ext in ("hkx", "hkt", "hkb", "hka", "hkc", "hkp", "hkr"):
        return "havok"
    if ext in ("nif",):
        return "nif"
    if ext in ("dds", "tga", "png", "bmp"):
        return "tex"
    if ext in ("ifl",):
        return "ifl"
    return ext


def rebuild(vfs_name, vfs_dir=None, out_root=None):
    vfs_dir = vfs_dir or VFS_DIR
    out_root = out_root or OUT_ROOT
    vfs_path = os.path.join(vfs_dir, f"{vfs_name}.vfs")
    mani_path = os.path.join(out_root, vfs_name, "_manifest.tsv")
    if not (os.path.isfile(vfs_path) and os.path.isfile(mani_path)):
        print(f"[{vfs_name}] 缺 vfs 或 manifest，跳过")
        print(f"  期望: {vfs_path}")
        print(f"  期望: {mani_path}")
        return None

    vfs = open(vfs_path, "rb").read()
    mani = []
    with open(mani_path, "r", encoding="utf-8") as f:
        r = csv.reader(f, delimiter="\t"); next(r)
        for row in r:
            # manifest: index offset size ext blocks md5 label filename gt_match
            # 兼容旧版（无 label/filename 列）
            if len(row) >= 8:
                off, ext, hash_fn = int(row[1], 16), row[3], row[7]
            elif len(row) >= 4:
                off, ext = int(row[1], 16), row[3]
                hash_fn = f"{int(row[0]):06d}_{int(row[1], 16):x}{ext}"
            else:
                continue
            mani.append((off, ext, hash_fn))
    mani.sort()

    data_end = max(m[0] for m in mani) + 0x4000
    tail = vfs[data_end:]
    ps = tail.find(b"../data")
    if ps < 0:
        print(f"[{vfs_name}] 未找到明文路径表，跳过")
        return None
    paths = [p.decode("latin1") for p in tail[ps:].split(b'\x00')
             if p.startswith(b'../')]
    print(f"[{vfs_name}] manifest={len(mani)} paths={len(paths)}")

    # 类别同步双指针对齐
    mapping = []
    mi = pi = 0
    skip_m = skip_p = 0
    W = 8
    while mi < len(mani) and pi < len(paths):
        mc = _cat(mani[mi][1])
        pc = _cat(os.path.splitext(paths[pi])[1])
        if mc == pc:
            mapping.append((paths[pi], mani[mi]))
            mi += 1; pi += 1
            continue
        fm = next((k for k in range(1, W + 1)
                   if mi + k < len(mani) and _cat(mani[mi + k][1]) == pc), None)
        fp = next((k for k in range(1, W + 1)
                   if pi + k < len(paths)
                   and _cat(os.path.splitext(paths[pi + k])[1]) == mc), None)
        if fm is not None and (fp is None or fm <= fp):
            mi += fm; skip_m += fm
        elif fp is not None:
            pi += fp; skip_p += fp
        else:
            mi += 1; pi += 1
    same = sum(1 for p, m in mapping
               if _cat(os.path.splitext(p)[1]) == _cat(m[1]))
    print(f"  对齐 {len(mapping)} 对（跳过 manifest {skip_m} / paths {skip_p}），"
          f"类别一致 {same}/{len(mapping)}")

    name_map = {}
    for p, m in mapping:
        name_map[os.path.basename(p).lower()] = (m[2], p)

    out_dir = os.path.join(out_root, vfs_name)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "_name_map2.tsv")
    with open(out, "w", encoding="utf-8") as f:
        f.write("original_name\thash_file\tfull_path\n")
        for name, (fn, p) in sorted(name_map.items()):
            f.write(f"{name}\t{fn}\t{p}\n")
    n_dds = sum(1 for k in name_map if k.endswith(".dds"))
    n_nif = sum(1 for k in name_map if k.endswith(".nif"))
    print(f"  已保存 {out}: {len(name_map)} 条 (DDS {n_dds}, NIF {n_nif})")
    return name_map


def main():
    global VFS_DIR, OUT_ROOT
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 1
    for a in args:
        if a.startswith("--vfs-dir="):
            VFS_DIR = a.split("=", 1)[1]
        elif a.startswith("--out-dir="):
            OUT_ROOT = a.split("=", 1)[1]
    targets = [a for a in args if not a.startswith("--")]
    if not targets:
        print("error: 需要指定 <name>（actor/data1/map/model 或 all）")
        return 1
    if targets[0] == "all":
        targets = ["actor", "data1", "map", "model"]
    for t in targets:
        rebuild(t, VFS_DIR, OUT_ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
