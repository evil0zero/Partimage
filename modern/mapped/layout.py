"""Canonical Windows basic MBR/GPT maps. All offsets outside this module are bytes."""
import base64
import struct
import uuid
import zlib

BASIC = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"
EFI = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
MSR = "e3c9e316-0b5c-4db8-817d-f92df00215ae"
RECOVERY = "de94bba4-06d1-4d40-a16a-bfd50179d6ac"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_at(stream, offset, size):
    stream.seek(offset)
    data = stream.read(size)
    require(len(data) == size, "Truncated disk structure")
    return data


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def u64(data, offset):
    return struct.unpack_from("<Q", data, offset)[0]


def b64(data):
    return base64.b64encode(data).decode("ascii")


def decode(s, limit):
    require(isinstance(s, str) and len(s) <= 4 * ((limit + 2) // 3), "Invalid map length")
    data = base64.b64decode(s, validate=True)
    require(len(data) <= limit, "Invalid decoded map length")
    return data


def header(data, current, alternate):
    require(data[:8] == b"EFI PART" and u32(data, 8) == 65536 and u32(data, 12) == 92,
            "Unsupported GPT header")
    copy = bytearray(data[:92])
    copy[16:20] = bytes(4)
    require(zlib.crc32(copy) == u32(data, 16) and u32(data, 20) == 0, "Invalid GPT header CRC")
    require((u64(data, 24), u64(data, 32)) == (current, alternate), "Inconsistent GPT header LBAs")
    require(1 <= u32(data, 80) <= 128 and u32(data, 84) == 128, "Unsupported GPT array")
    return u32(data, 80) * 128


class Layout:
    def __init__(self, meta):
        self.meta = meta
        self.sector, self.size = meta["sector"], meta["bytes"]
        s = self.sector
        require(type(s) is int and s in (512, 4096) and type(self.size) is int and
                4*s <= self.size <= 2**50 and self.size % s == 0, "Unsupported disk geometry")
        self.mbr = decode(meta["mbr"], s)
        require(len(self.mbr) == s and self.mbr[510:512] == b"\x55\xaa", "Invalid MBR signature")
        last = self.size // s - 1
        entries = []
        for i in range(4):
            off = 446 + i * 16
            flag, typ = self.mbr[off], self.mbr[off+4]
            start, length = struct.unpack_from("<II", self.mbr, off+8)
            require(flag in (0, 128), "Invalid MBR flags")
            if not typ:
                require(not start and not length, "Inconsistent unused MBR entry")
                continue
            entries.append((i+1, typ, start, length))
        self.gpt = any(t == 0xee for _, t, _, _ in entries)
        lo, hi = 1, last
        if self.gpt:
            require(entries == [(1, 0xee, 1, min(last, 0xffffffff))], "Hybrid or invalid protective MBR")
            self.primary = decode(meta["primary"], s)
            self.secondary = decode(meta["secondary"], s)
            require(len(self.primary) == len(self.secondary) == s, "Truncated GPT")
            count = header(self.primary, 1, last)
            require(header(self.secondary, last, 1) == count and
                    self.primary[40:72] == self.secondary[40:72] and
                    self.primary[80:92] == self.secondary[80:92], "GPT copies disagree")
            self.array = decode(meta["entries"], count)
            blocks = (count+s-1)//s
            lo, hi = u64(self.primary, 40), u64(self.primary, 48)
            require(len(self.array) == count and zlib.crc32(self.array) == u32(self.primary, 88)
                    and u64(self.primary, 72) == 2 and u64(self.secondary, 72) == last-blocks
                    and lo >= 2+blocks and lo <= hi < last-blocks, "Invalid GPT array or usable range")
            entries = []
            guids = set()
            for off in range(0, count, 128):
                typ = uuid.UUID(bytes_le=self.array[off:off+16])
                if not typ.int:
                    continue
                guid = uuid.UUID(bytes_le=self.array[off+16:off+32])
                start, end = struct.unpack_from("<QQ", self.array, off+32)
                require(guid.int and guid not in guids, "Invalid or duplicate partition GUID")
                guids.add(guid)
                entries.append((off//128+1, str(typ), start, end-start+1))
        else:
            require(not any(k in meta for k in ("primary","secondary","entries")), "Unexpected GPT data")
        require(entries, "No partitions")
        self.parts = []
        for index, typ, start, length in sorted(entries, key=lambda p: p[2]):
            require(start >= lo and length > 0 and start+length-1 <= hi, "Overlapping or out-of-range partition")
            require(typ in (BASIC, EFI, MSR, RECOVERY, 7, 0x27, 0x0b, 0x0c, 0x0e, 0x06, 0xef),
                    "Unsupported partition type: "+str(typ))
            self.parts.append((index, typ, start*s, length*s))
            lo = start + length

    @classmethod
    def capture(cls, stream, size, sector):
        mbr = read_at(stream, 0, sector)
        meta = {"sector": sector, "bytes": size, "mbr": b64(mbr)}
        if any(mbr[450+i*16] == 0xee for i in range(4)):
            last = size//sector-1
            a, b = read_at(stream, sector, sector), read_at(stream, last*sector, sector)
            n = header(a, 1, last)
            require(header(b, last, 1) == n, "GPT array sizes differ")
            arr = read_at(stream, u64(a, 72)*sector, n)
            require(arr == read_at(stream, u64(b, 72)*sector, n), "GPT arrays disagree")
            meta.update(primary=b64(a), secondary=b64(b), entries=b64(arr))
        return cls(meta)

    def plan(self, size, grow):
        s = self.sector
        require(type(size) is int and self.size <= size <= 2**50 and size % s == 0,
                "Target requires matching sectors and equal or greater capacity")
        last = size//s-1
        delta = (size-self.size)//s
        parts = self.parts.copy()
        i, typ, start, length = parts[-1]
        if grow:
            require(typ in (BASIC, 7), "Only a final NTFS data partition can grow")
            parts[-1] = (i, typ, start, length+delta*s)
        mbr = bytearray(self.mbr)
        writes = []
        if self.gpt:
            array = bytearray(self.array)
            if grow:
                struct.pack_into("<Q",array,(i-1)*128+40,(start+length)//s-1+delta)
            struct.pack_into("<I",mbr,458,min(last,0xffffffff))
            for old in (self.primary,self.secondary):
                h = bytearray(old)
                primary = u64(old,24) == 1
                pos, alt = (1,last) if primary else (last,1)
                table = 2 if primary else u64(old,72)+delta
                struct.pack_into("<QQ",h,24,pos,alt)
                struct.pack_into("<Q",h,48,u64(old,48)+delta)
                struct.pack_into("<Q",h,72,table)
                struct.pack_into("<I",h,88,zlib.crc32(array))
                h[16:20] = bytes(4)
                struct.pack_into("<I",h,16,zlib.crc32(h[:92]))
                writes.extend([(pos*s,h),(table*s,array)])
        elif grow:
            require((start+length)//s+delta <= 2**32, "Growth exceeds MBR address space")
            struct.pack_into("<I",mbr,446+(i-1)*16+12,length//s+delta)
        return parts, [(0,mbr), *writes]
