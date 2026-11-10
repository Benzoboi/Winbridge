"""Tiny synthetic PE with a resource section, for icon tests."""
import struct
import zlib


def solid_dib(w, h, rgba, bpp=32):
    """ICO-style DIB: header, XOR bitmap (bottom-up), AND mask."""
    r, g, b, a = rgba
    hdr = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, bpp, 0, 0, 0, 0, 0, 0)
    if bpp == 32:
        stride = w * 4
        row = bytes((b, g, r, a)) * w
    else:
        stride = ((w * 24 + 31) // 32) * 4
        row = (bytes((b, g, r)) * w).ljust(stride, b"\0")
    xor = row * h
    mstride = ((w + 31) // 32) * 4
    mask = (b"\0" * mstride) * h
    return hdr + xor + mask


def png_bytes(w, h, rgba):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\0" + bytes(rgba) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_pe(icons, group_id=1):
    """icons: list of (icon_id, w, h, bpp, data). Returns PE bytes."""
    grp = struct.pack("<HHH", 0, 1, len(icons))
    for iid, w, h, bpp, data in icons:
        grp += struct.pack("<BBBBHHIH", w if w < 256 else 0, h if h < 256 else 0, 0, 0, 1, bpp, len(data), iid)
    tree = {3: {iid: d for iid, _w, _h, _b, d in icons}, 14: {group_id: grp}}

    types = sorted(tree)
    sizes = 16 + 8 * len(types)
    name_dirs = {t: 16 + 8 * len(tree[t]) for t in types}
    sizes += sum(name_dirs.values())
    lang_dir_size = 16 + 8
    n_leaves = sum(len(v) for v in tree.values())
    sizes += lang_dir_size * n_leaves + 16 * n_leaves
    data_start = sizes
    SEC_RVA = 0x1000
    out = bytearray()
    blobs = bytearray()
    # offsets
    root_off = 0
    pos = 16 + 8 * len(types)
    type_dir_off = {}
    for t in types:
        type_dir_off[t] = pos
        pos += name_dirs[t]
    lang_off = {}
    for t in types:
        for n in sorted(tree[t]):
            lang_off[(t, n)] = pos
            pos += lang_dir_size
    de_off = {}
    for t in types:
        for n in sorted(tree[t]):
            de_off[(t, n)] = pos
            pos += 16
    assert pos == data_start
    buf = bytearray(data_start)
    struct.pack_into("<IIHHHH", buf, 0, 0, 0, 4, 0, 0, len(types))
    for i, t in enumerate(types):
        struct.pack_into("<II", buf, 16 + i * 8, t, 0x80000000 | type_dir_off[t])
    for t in types:
        names = sorted(tree[t])
        struct.pack_into("<IIHHHH", buf, type_dir_off[t], 0, 0, 4, 0, 0, len(names))
        for i, n in enumerate(names):
            struct.pack_into("<II", buf, type_dir_off[t] + 16 + i * 8, n, 0x80000000 | lang_off[(t, n)])
            struct.pack_into("<IIHHHH", buf, lang_off[(t, n)], 0, 0, 4, 0, 0, 1)
            struct.pack_into("<II", buf, lang_off[(t, n)] + 16, 0x409, de_off[(t, n)])
            data = tree[t][n]
            struct.pack_into("<IIII", buf, de_off[(t, n)], SEC_RVA + data_start + len(blobs), len(data), 0, 0)
            blobs += data + b"\0" * (-len(data) % 4)
    section = bytes(buf) + bytes(blobs)
    raw_size = (len(section) + 0x1FF) & ~0x1FF
    section = section.ljust(raw_size, b"\0")

    dos = bytearray(0x40)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    coff = struct.pack("<HHIIIHH", 0x14C, 1, 0, 0, 0, 224, 0x102)
    opt = bytearray(224)
    struct.pack_into("<H", opt, 0, 0x10B)
    struct.pack_into("<II", opt, 96 + 16, SEC_RVA, len(section))
    sec = struct.pack("<8sIIIIIIHHI", b".rsrc", len(section), SEC_RVA, raw_size, 0x400, 0, 0, 0, 0, 0x40000040)
    headers = bytes(dos) + b"PE\0\0" + coff + bytes(opt) + sec
    return headers.ljust(0x400, b"\0") + section
