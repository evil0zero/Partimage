"""Internal worker. Inputs are pinned read-only descriptors. Outputs are new regular files."""
import hashlib
import json
import lzma
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# The local binary package may include private copies of the Dissect modules.
sys.path.insert(0, str(Path(__file__).resolve().parent / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from layout import BASIC, EFI, MSR, RECOVERY, Layout, read_at, require
from volumes import (CHUNK, apply_ntfs, command, fat_ranges, ntfs_info, ntfs_ranges,
                     screen_ntfs, transfer, wim_capture)


def check_fat(part, sector):
    if os.name == "nt":
        from windows import volume_operation
        require(sector == 512, "Windows FAT staging requires 512-byte logical sectors")
        volume_operation("fat", part)
    else:
        command(["fsck.fat","-n",part],stdout=subprocess.DEVNULL)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def blank(path, size):
    with path.open("xb") as stream:
        stream.truncate(size)


def coalesce(ranges):
    start = end = 0
    for pos, length in ranges:
        require(length > 0, "Empty range")
        if pos < start or pos > end:
            if end > start:
                yield start, end-start
            start = end = pos
        end = max(end, pos+length)
    if end > start:
        yield start, end-start


def kind_ok(typ, kind):
    return (kind == "ntfs" and typ in (BASIC, RECOVERY, 7, 0x27) or
            kind == "fat" and typ in (BASIC, EFI, 0xef, 0x0b, 0x0c, 0x06, 0x0e) or
            kind == "reserved" and typ == MSR)


def member(i, kind):
    return f"partition-{i}." + ("wim" if kind == "ntfs" else "fat") + ".xz"


def capture(source, size, sector, target, scratch):
    layout = Layout.capture(source, size, sector)
    manifest = {"format":"Partimage migration 1","layout":layout.meta,"volumes":[]}
    with zipfile.ZipFile(target, "x", allowZip64=True) as arc:
        for i, typ, start, length in layout.parts:
            boot = read_at(source,start,sector)
            kind = "reserved" if typ == MSR else "ntfs" if boot[3:11] == b"NTFS    " else "fat"
            require(kind_ok(typ,kind), f"Unsupported filesystem on partition {i}; encrypted volumes require exact imaging")
            data = {"kind":kind}
            manifest["volumes"].append(data)
            if kind == "reserved":
                require(length <= 128*2**20, "Oversized Microsoft Reserved partition")
                for pos in range(0,length,CHUNK):
                    require(not any(read_at(source,start+pos,min(CHUNK,length-pos))), "Nonempty Microsoft Reserved partition")
                continue
            part = scratch / "volume"
            blank(part,length)
            if kind == "ntfs":
                vol = ntfs_info(source,start,length,sector)
                screen_ntfs(vol)
                data.update(cluster=vol.cluster_size, serial=vol.serial, label=vol.volume_name or "")
                regions = ntfs_ranges(vol,length)
            else:
                regions = fat_ranges(source,start,length,sector)
            with part.open("r+b") as staged:
                for pos,n in coalesce(regions):
                    transfer(source,staged,start+pos,pos,n)
            payload = scratch / member(i,kind)
            if kind == "ntfs":
                wim_capture(part,payload,sector)
                part.unlink()
            else:
                check_fat(part, sector)
                part.rename(payload)
            data["sha256"] = digest(payload)
            with arc.open(payload.name,"w",force_zip64=True) as raw:
                with lzma.LZMAFile(raw,"wb",format=lzma.FORMAT_XZ,
                                   preset=9 | lzma.PRESET_EXTREME) as compressor:
                    with payload.open("rb") as src:
                        shutil.copyfileobj(src,compressor,CHUNK)
            payload.unlink()
        meta = json.dumps(manifest,sort_keys=True,ensure_ascii=True).encode()
        arc.writestr("layout.json", meta)
        arc.writestr("layout.sha256", hashlib.sha256(meta).hexdigest())


def unpack(archive, scratch):
    with zipfile.ZipFile(archive) as arc:
        require(arc.getinfo("layout.json").file_size <= 128*1024 and
                arc.getinfo("layout.sha256").file_size == 64, "Invalid manifest size")
        meta = arc.read("layout.json")
        require(hashlib.sha256(meta).hexdigest().encode() == arc.read("layout.sha256"), "Manifest checksum mismatch")
        manifest = json.loads(meta)
        require(manifest["format"] == "Partimage migration 1", "Unknown archive version")
        layout = Layout(manifest["layout"])
        volumes = manifest["volumes"]
        require(isinstance(volumes,list) and len(volumes) == len(layout.parts), "Incomplete partition manifest")
        names = ["layout.json","layout.sha256"]
        for (i,typ,_,length),data in zip(layout.parts,volumes):
            kind = data["kind"]
            require(kind_ok(typ,kind), "Partition content does not match its type")
            if kind == "reserved":
                require(length <= 128*2**20, "Oversized MSR")
                continue
            name = member(i,kind)
            names.append(name)
            info = arc.getinfo(name)
            require(info.compress_type == zipfile.ZIP_STORED and info.file_size <= length+64*2**20,
                    "Invalid compressed partition member")
            limit = length if kind == "fat" else length+64*2**20
            decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128*2**20)
            payload = scratch/name
            with arc.open(info) as src, payload.open("xb") as out:
                while not decoder.eof:
                    chunk = src.read(CHUNK) if decoder.needs_input else b""
                    require(chunk or not decoder.needs_input, "Truncated XZ payload")
                    decoded = decoder.decompress(chunk,max_length=CHUNK)
                    require(out.tell()+len(decoded) <= limit, "Partition exceeds declared bounds")
                    out.write(decoded)
                require(not decoder.unused_data and not src.read(1), "Trailing compressed data")
                require(kind != "fat" or out.tell() == length <= 2**30, "Invalid FAT length")
            require(digest(payload) == data["sha256"], "Partition payload checksum mismatch")
            if kind == "ntfs":
                command(["wimlib-imagex","verify",payload],stdout=subprocess.DEVNULL)
            else:
                check_fat(payload, layout.sector)
        require(sorted(arc.namelist()) == sorted(names), "Unexpected or duplicate archive entry")
    return layout,volumes


def restore(layout, volumes, scratch, output, size, sector, grow):
    require(not sector or sector == layout.sector, "Destination logical sector size differs from source")
    size = size or layout.size
    parts, table = layout.plan(size,grow)
    require(not grow or volumes[-1]["kind"] == "ntfs", "Only a final NTFS data volume can grow")
    blank(output,size)
    with output.open("r+b") as dst, Path(str(output)+".ranges").open("x") as plan:
        def record(pos,n):
            require(pos >= 0 and 0 < n <= size-pos, "Invalid prepared disk range")
            plan.write(f"{pos} {n}\n")
        # Remove obsolete primary/backup signatures when writing to a previously used target.
        edge = min(1024*1024,size)
        record(0,edge)
        record(size-edge,edge)
        for (i,_,start,length), meta in zip(parts,volumes):
            kind = meta["kind"]
            if kind == "reserved":
                record(start,length)
                continue
            payload = scratch/member(i,kind)
            if kind == "ntfs":
                part = scratch/"restored.ntfs"
                apply_ntfs(payload,part,length,start,layout.sector,meta)
            else:
                part = payload
            with part.open("rb") as src:
                if kind == "ntfs":
                    vol = ntfs_info(src,0,length,layout.sector)
                    regions = ntfs_ranges(vol,length)
                else:
                    regions = fat_ranges(src,0,length,layout.sector)
                for pos,n in coalesce(regions):
                    transfer(src,dst,pos,start+pos,n)
                    transfer(src,dst,pos,start+pos,n,check=True)
                    record(start+pos,n)
            part.unlink()
        for pos,data in table:
            dst.seek(pos)
            dst.write(data)
            record(pos,len(data))
        dst.flush()
        os.fsync(dst.fileno())
        checked = Layout.capture(dst,size,layout.sector)
        require(checked.parts == parts, "Staged partition layout differs from restore plan")


def main():
    action, fd, total, sector, outfile, grow = sys.argv[1:]
    output = Path(outfile)
    tmp = output.parent if action != "verify" else None
    if os.name == "nt":
        from windows import pinned_input
        pinned = pinned_input(fd, int(total))
    else:
        pinned = os.fdopen(int(fd),"rb",closefd=False)
    with pinned as source, tempfile.TemporaryDirectory(dir=tmp) as tmp:
        scratch = Path(tmp)
        if action == "capture":
            capture(source,int(total),int(sector),output,scratch)
            unpack(output,scratch)
        else:
            require(action in ("restore","verify"), "Invalid mapped operation")
            layout,volumes = unpack(source,scratch)
            if action == "restore":
                restore(layout,volumes,scratch,output,int(total),int(sector),grow == "1")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"OpenImage mapped archive: {exc}",file=sys.stderr)
        sys.exit(1)
