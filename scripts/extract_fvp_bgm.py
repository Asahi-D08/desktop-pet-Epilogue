#!/usr/bin/env python3
"""从 FAVORITE（FVP 引擎）游戏的 bgm*.bin 封包里解出 BGM，供桌宠本地播放。

用法：
  python scripts/extract_fvp_bgm.py "D:\\gala\\五彩斑斓的世界HD"
  python scripts/extract_fvp_bgm.py <游戏目录> --out data/bgm

解出的音乐是游戏版权素材，只在本机使用；data/bgm/ 已在 .gitignore 中。
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MAGIC_EXT = (
    (b"OggS", ".ogg"),
    (b"RIFF", ".wav"),
    (b"fLaC", ".flac"),
    (b"ID3", ".mp3"),
    (b"\xff\xfb", ".mp3"),
)


def guess_ext(head: bytes) -> str:
    for magic, ext in MAGIC_EXT:
        if head.startswith(magic):
            return ext
    return ".bin"


def extract_archive(archive: Path, out_dir: Path, seen: set[str]) -> list[Path]:
    data = archive.read_bytes()
    count, names_size = struct.unpack_from("<II", data, 0)
    names_base = 8 + count * 12
    names = data[names_base : names_base + names_size]
    written: list[Path] = []
    for index in range(count):
        name_off, offset, size = struct.unpack_from("<III", data, 8 + index * 12)
        raw_name = names[name_off : names.index(b"\0", name_off)]
        name = raw_name.decode("cp932", errors="replace").strip() or f"{archive.stem}_{index:03d}"
        # bgm2.bin 是同编号曲目循环更长的版本，内容重复，保留先出现的那份即可。
        if name in seen:
            continue
        seen.add(name)
        payload = data[offset : offset + size]
        target = out_dir / f"{Path(name).stem}{guess_ext(payload[:4])}"
        target.write_bytes(payload)
        written.append(target)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("game_dir", type=Path)
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "data" / "bgm")
    args = parser.parse_args()

    archives = sorted(args.game_dir.glob("bgm*.bin"))
    if not archives:
        sys.exit(f"{args.game_dir} 下没有 bgm*.bin")
    args.out.mkdir(parents=True, exist_ok=True)
    total = 0
    seen: set[str] = set()
    for archive in archives:
        files = extract_archive(archive, args.out, seen)
        exts = sorted({f.suffix for f in files})
        print(f"{archive.name}: 新增 {len(files)} 首 {exts}")
        total += len(files)
    print(f"共 {total} 首 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
