"""Build private, sparse volume files and transfer only filesystem-owned regions."""
import hashlib
import os
import re
import struct
import subprocess
import tempfile
import io
from pathlib import Path

from dissect.ntfs import NTFS
from dissect.ntfs.c_ntfs import ATTRIBUTE_TYPE_CODE
from dissect.util.stream import RangeStream

from layout import read_at, require, u32

CHUNK = 1024 * 1024


def wim_tool():
    if os.name == "nt":
        from windows import WIM
        return WIM
    return "wimlib-imagex"


def command(args, **kwargs):
    if args[0] == "wimlib-imagex":
        args = [wim_tool(), *args[1:]]
    env = {**os.environ, "LC_ALL": "C.UTF-8", "TZ": "UTC"}
    if os.name == "nt" and kwargs.get("stdout") == subprocess.DEVNULL:
        with tempfile.TemporaryFile() as log:
            kwargs["stdout"] = log
            return subprocess.run(args, check=True, env=env, **kwargs)
    return subprocess.run(args, check=True, env=env, **kwargs)


def transfer(source, target, src, dst, length, check=False):
    source.seek(src)
    target.seek(dst)
    while length:
        n = min(CHUNK, length)
        data = source.read(n)
        require(len(data) == n, "Unexpected end of partition")
        if check:
            require(target.read(n) == data, "Destination readback mismatch")
        else:
            require(target.write(data) == n, "Short write")
        length -= n


def bitmap_runs(stream, count):
    """Yield set-bit intervals without expanding a volume-sized bitmap in RAM."""
    first = 0
    while first < count:
        n = min(65536, (count-first+7)//8)
        data = stream.read(n)
        require(len(data) == n, "Truncated allocation bitmap")
        for match in re.finditer(b"\xff+|[^\x00\xff]", data):
            start = first + match.start()*8
            if data[match.start()] == 255:
                if start < count:
                    yield start, min(len(match[0])*8, count-start)
            else:
                value = data[match.start()]
                for bit in range(8):
                    if start+bit < count and value & (1 << bit):
                        yield start+bit, 1
        first += 8*n


def ntfs_info(stream, offset, size, sector):
    boot = read_at(stream, offset, sector)
    require(boot[3:11] == b"NTFS    " and struct.unpack_from("<H", boot, 11)[0] == sector,
            "Expected an unencrypted NTFS volume with matching sector size")
    vol = NTFS(RangeStream(stream, offset, size))
    cluster = vol.cluster_size
    require(sector <= cluster <= 65536 and not cluster & (cluster-1), "Unsupported NTFS cluster size")
    used = vol.boot_sector.NumberSectors * sector
    require(used + sector == size, "NTFS and partition lengths disagree")
    info = vol.mft(3).attributes.VOLUME_INFORMATION.data()
    require(len(info) >= 12 and info[8:12] == b"\x03\x01\x00\x00",
            "Only clean offline NTFS 3.1 volumes are supported")
    return vol


def screen_ntfs(vol):
    mft = vol.mft(0)
    count = mft.size() // vol._record_size
    for start, length in bitmap_runs(mft.open(attr_type=ATTRIBUTE_TYPE_CODE.BITMAP), count):
        for i in range(start, start+length):
            rec = vol.mft(i)
            attrs = rec.attributes
            require(0xd0 not in attrs and 0xe0 not in attrs and 0x100 not in attrs,
                    "NTFS extended attributes or logged utility streams require exact imaging")
            if attrs.STANDARD_INFORMATION:
                require(not attrs.STANDARD_INFORMATION.file_attributes & 0x4000,
                        "EFS-encrypted files require exact imaging")
            if attrs.REPARSE_POINT:
                tag = u32(attrs.REPARSE_POINT.data(), 0)
                require(tag in (0xa0000003, 0xa000000c), "Unsupported NTFS reparse point")
    # A hibernated volume may need memory state that cannot be migrated.
    from dissect.ntfs.exceptions import FileNotFoundError as Missing
    try:
        hiber = vol.mft("hiberfil.sys").open().read(4)
    except Missing:
        return
    require(hiber in (b"", bytes(4)), "Hibernated Windows volume requires a full shutdown")


def ntfs_ranges(vol, size):
    cluster = vol.cluster_size
    for start, length in bitmap_runs(vol.mft(6).open(), vol.boot_sector.NumberSectors*vol.sector_size//cluster):
        yield start*cluster, length*cluster
    yield size-vol.sector_size, vol.sector_size


def fat_ranges(stream, offset, size, sector):
    boot = read_at(stream, offset, sector)
    bps, spc, reserved, fats, roots = struct.unpack_from("<HBHBH",boot,11)
    total = int.from_bytes(boot[19:21],"little") or u32(boot,32)
    fatlen = int.from_bytes(boot[22:24],"little") or u32(boot,36)
    require(bps == sector and spc and not spc & (spc-1) and reserved and fats in (1,2)
            and total*sector <= size and size <= 2**30 and boot[510:512] == b"\x55\xaa",
            "Unsupported FAT geometry (maximum 1 GiB)")
    first = reserved + fats*fatlen + (roots*32+sector-1)//sector
    require(0 < first < total and 0 < fatlen*sector <= 16*2**20, "Invalid FAT length")
    clusters = (total-first)//spc
    bits = 12 if clusters < 4085 else 16 if clusters < 65525 else 32
    fat = read_at(stream, offset+reserved*sector, fatlen*sector)
    require((clusters+2)*bits <= len(fat)*8, "FAT too short for data area")
    if fats == 2:
        require(fat == read_at(stream,offset+(reserved+fatlen)*sector,len(fat)), "FAT copies disagree")
    yield 0, first*sector
    run = None
    for i in range(2, clusters+3):
        allocated = False
        if i < clusters+2:
            pos = i*bits//8
            value = int.from_bytes(fat[pos:pos+(4 if bits == 32 else 2)],"little")
            if bits == 12 and i % 2:
                value >>= 4
            allocated = (value & ((1 << min(bits,28))-1)) != 0
        if allocated and run is None:
            run = i
        if not allocated and run is not None:
            yield (first+(run-2)*spc)*sector, (i-run)*spc*sector
            run = None


def wim_capture(partition, wim, sector=512):
    if os.name == "nt":
        from windows import volume_operation
        require(sector == 512, "Windows NTFS staging requires 512-byte logical sectors")
        volume_operation("capture", partition, wim)
        return
    command(["wimlib-imagex","capture",partition,wim,"Partition","--compress=none",
             "--check","--config=/dev/null","--strict-acls","--norpfix"], stdout=subprocess.DEVNULL)


def catalog(wim):
    """Digest logical directory metadata and stream hashes, excluding WIM storage offsets."""
    digest = hashlib.sha256()
    skip = (b"Compressed size ", b"Offset in WIM ", b"Part Number ", b"Reference Count ", b"Flags ")
    with subprocess.Popen([wim_tool(),"dir",wim,"1","--detailed"], stdout=subprocess.PIPE,
                          env={**os.environ,"LC_ALL":"C.UTF-8","TZ":"UTC"}) as proc:
        if proc.stdout.peek(2).startswith(b"\xff\xfe"):
            lines = (line.encode("utf-8") for line in io.TextIOWrapper(proc.stdout, encoding="utf-16"))
        else:
            lines = proc.stdout
        for line in lines:
            if not line.startswith(skip):
                digest.update(line)
        require(proc.wait() == 0, "Could not inspect WIM directory")
    return digest.digest()


def apply_ntfs(wim, part, size, start, sector, meta):
    with part.open("xb") as out:
        out.truncate(size)
    cluster, serial, label = meta["cluster"], meta["serial"], meta["label"]
    require(type(cluster) is int and sector <= cluster <= 65536 and cluster & (cluster-1) == 0
            and type(serial) is int and 0 <= serial < 2**64 and isinstance(label,str)
            and len(label.encode("utf-16le")) <= 64, "Invalid NTFS metadata")
    if os.name == "nt":
        from windows import volume_operation
        require(sector == 512, "Windows NTFS staging requires 512-byte logical sectors")
        volume_operation("apply", part, wim, cluster, label)
    else:
        command(["mkntfs","-Q","-F","-s",str(sector),"-c",str(cluster),"-p",str(start//sector),
                 "-H","255","-S","63","-L",label,part], stdout=subprocess.DEVNULL)
        command(["wimlib-imagex","apply",wim,"1",part,"--strict-acls","--norpfix","--check"],
                stdout=subprocess.DEVNULL)
    # mkntfs generates a new volume serial. Preserve the source identity in both VBRs.
    with part.open("r+b") as out:
        for off in (0,size-sector):
            if os.name == "nt":
                out.seek(off+28)
                out.write(struct.pack("<I", (start//sector) & 0xffffffff))
            out.seek(off+72)
            out.write(struct.pack("<Q",serial))
    replay = Path(str(part)+".readback.wim")
    wim_capture(part,replay)
    require(catalog(wim) == catalog(replay), "Restored NTFS file data or metadata differs")
    replay.unlink()
