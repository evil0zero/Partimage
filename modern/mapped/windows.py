"""Windows disk handles and temporary, single-partition fixed VHDs."""
import _winapi
import contextlib
import io
import mmap
import msvcrt
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import uuid

from layout import require
from volumes import fat_ranges, ntfs_info, ntfs_ranges, transfer

ROOT = Path(sys.executable).parent.parent
WIM = ROOT / "runtime" / "wimlib-imagex.exe"


class SectorReader(io.RawIOBase):
    def __init__(self, file, sector, size):
        self.file, self.sector, self.size = file, sector, size
        self.position = 0

    def seek(self, offset, whence=0):
        pos = (0, self.position, self.size)[whence] + offset
        require(pos >= 0, "Negative disk offset")
        self.position = pos
        return pos

    def tell(self):
        return self.position

    def read(self, n=-1):
        count = max(0, self.size-self.position)
        n = count if n < 0 else min(n, count)
        if not n:
            return b""
        skip = self.position % self.sector
        length = ((skip+n+self.sector-1)//self.sector)*self.sector
        self.file.seek(self.position-skip)
        with mmap.mmap(-1, length) as aligned:
            require(self.file.readinto(aligned) == length, "Short aligned disk read")
            self.position += n
            return aligned[skip:skip+n]


@contextlib.contextmanager
def pinned_input(spec, size):
    pid, handle, sector = map(int, spec.split(":"))
    parent = _winapi.OpenProcess(0x40, False, pid)  # PROCESS_DUP_HANDLE
    try:
        local = _winapi.DuplicateHandle(parent, handle, _winapi.GetCurrentProcess(), 0,
                                        False, _winapi.DUPLICATE_SAME_ACCESS)
    finally:
        _winapi.CloseHandle(parent)
    with os.fdopen(msvcrt.open_osfhandle(local, os.O_RDONLY | os.O_BINARY), "rb", buffering=0) as file:
        yield SectorReader(file, sector, size) if sector else file


def footer(size):
    # Fixed VHD footer geometry per Microsoft's Virtual Hard Disk specification.
    sectors = min(size//512, 65535*16*255)
    heads, track = 16, 255
    if sectors < 65535*16*63:
        track = 17
        heads = max(4, (sectors//track+1023)//1024)
        if heads > 16 or sectors//track >= heads*1024:
            heads, track = 16, 31
        if sectors//track >= heads*1024:
            track = 63
    data = bytearray(512)
    struct.pack_into(">8sIIQI4sIIQQHBBII16s", data, 0, b"conectix", 2, 0x10000,
                     2**64-1, int(time.time())-946684800, b"Pimg", 0x10000, 0x5769326b,
                     size, size, sectors//heads//track, heads, track, 2, 0, uuid.uuid4().bytes)
    struct.pack_into(">I", data, 64, (~sum(data)) & 0xffffffff)
    return data


def volume_operation(action, part, wim=None, cluster=4096, label=""):
    size, offset = part.stat().st_size, 2**20
    require(size % 512 == 0 and size+offset <= 2040*2**30, "Windows VHD staging limit is 2040 GiB")
    table = bytearray(512)
    table[440:444] = os.urandom(4)
    table[450] = 0x0c if action == "fat" else 7
    struct.pack_into("<II", table, 454, offset//512, size//512)
    table[510:] = b"\x55\xaa"
    with tempfile.TemporaryDirectory(dir=part.parent) as tmp:
        image = Path(tmp) / "partition.vhd"
        with image.open("xb") as dst:
            dst.write(table)
            if action != "apply":
                with part.open("rb") as src:
                    ranges = (fat_ranges(src, 0, size, 512) if action == "fat" else
                              ntfs_ranges(ntfs_info(src, 0, size, 512), size))
                    for pos, length in ranges:
                        transfer(src, dst, pos, offset+pos, length)
            dst.seek(size+offset)
            dst.write(footer(size+offset))
        system = Path(os.environ["SystemRoot"]) / "System32"
        env = dict(os.environ, PARTIMAGE_VHD=str(image.resolve()), PARTIMAGE_ACTION=action,
                   PARTIMAGE_WIM=str(wim or ""), PARTIMAGE_TOOL=str(WIM),
                   PARTIMAGE_LABEL=label, PARTIMAGE_CLUSTER=str(cluster))
        subprocess.run([system/"WindowsPowerShell/v1.0/powershell.exe", "-NoProfile",
                        "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File", Path(__file__).with_name("volume.ps1")],
                       check=True, env=env, stdout=subprocess.DEVNULL)
        if action == "apply":
            with image.open("rb") as src, part.open("r+b") as dst:
                vol = ntfs_info(src, offset, size, 512)
                for pos, length in ntfs_ranges(vol, size):
                    transfer(src, dst, offset+pos, pos, length)
