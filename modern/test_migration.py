"""Linux mapped-image regression tests. Every disk is a new regular file."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

EXE = Path(sys.argv.pop(1)).resolve()
MIB = 1024*1024


def run(*args, data=None, ok=True):
    proc = subprocess.run(args,input=data,capture_output=True,timeout=180)
    if (proc.returncode == 0) != ok:
        raise AssertionError(f"{args}: {proc.stdout[-700:]!r} {proc.stderr[-2000:]!r}")
    return proc.stdout


def allocate(path,size):
    with path.open("xb") as file:
        file.truncate(size)


def layout(path):
    return json.loads(run("sfdisk","--json",path))["partitiontable"]


def seed(root,gpt):
    disk = root/"source.raw"
    allocate(disk,80*MIB)
    text = "label: gpt\nstart=2048,size=32768,type=U\nsize=2048,type=E3C9E316-0B5C-4DB8-817D-F92DF00215AE\nsize=65536,type=L\n" if gpt else "label: dos\nstart=2048,size=65536,type=7,bootable\n"
    if gpt:
        text = text.replace("type=L", "type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
    run("sfdisk",disk,data=text.encode())
    parts = layout(disk)["partitions"]
    ntfs = root/"volume"
    allocate(ntfs,32*MIB)
    run("mkntfs","-F","-Q","-p",str(parts[-1]["start"]),"-H","255","-S","63","-s","512","-L","WINDOWS",ntfs)
    tree = root/"tree"
    (tree/"Windows"/"Subdir").mkdir(parents=True)
    payload = tree/"Windows"/"Subdir"/"résumé.txt"
    payload.write_bytes(b"nested Windows volume payload\n"*170)
    os.link(payload, tree/"linked.txt")
    run("wimlib-imagex","capture",tree,root/"seed.wim")
    run("wimlib-imagex","apply",root/"seed.wim","1",ntfs)
    run("ntfscp","-N","extra",ntfs,payload,"/linked.txt")
    with disk.open("r+b") as dst:
        dst.write(b"OpenImage-test-bootstrap")
        if gpt:
            fat = root/"esp"
            allocate(fat,16*MIB)
            run("mkfs.fat","-F","16",fat)
            run("mmd","-i",fat,"::EFI")
            run("mcopy","-i",fat,payload,"::EFI/BOOT.EFI")
            dst.seek(parts[0]["start"]*512)
            dst.write(fat.read_bytes())
        dst.seek(parts[-1]["start"]*512)
        dst.write(ntfs.read_bytes())
    return disk


class Mapped(unittest.TestCase):
    def test_migration(self):
        for gpt in (False,True):
            with self.subTest(gpt=gpt), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = seed(root,gpt)
                before = layout(source)
                archive,target = root/"backup.oimap",root/"restored.raw"
                run(EXE,"backup",source,archive)
                self.assertLess(archive.stat().st_size,MIB)
                run(EXE,"verify",archive)
                run(EXE,"restore",archive,target,"--size",str(96*MIB),"--grow-last")
                after = layout(target)
                self.assertEqual(after["id"],before["id"])
                for a,b in zip(before["partitions"],after["partitions"]):
                    for field in ("start","type","uuid","attrs","bootable"):
                        self.assertEqual(a.get(field),b.get(field))
                self.assertEqual(after["partitions"][-1]["size"],before["partitions"][-1]["size"]+16*MIB//512)
                run("sfdisk","--verify",target)
                ntfs = root/"restored.ntfs"
                with target.open("rb") as disk:
                    self.assertEqual(disk.read(24),b"OpenImage-test-bootstrap")
                    if gpt:
                        self.assertEqual(run("mtype","-i",f"{target}@@{after['partitions'][0]['start']*512}","::EFI/BOOT.EFI"),
                                         (root/"tree/linked.txt").read_bytes())
                    disk.seek(after["partitions"][-1]["start"]*512)
                    ntfs.write_bytes(disk.read(after["partitions"][-1]["size"]*512))
                expected = (root/"tree/linked.txt").read_bytes()
                self.assertEqual(run("ntfscat",ntfs,"/Windows/Subdir/résumé.txt"),expected)
                self.assertEqual(run("ntfscat","-n","extra",ntfs,"/linked.txt"),expected)
                run(EXE,"restore",archive,root/"small.raw","--size",str(32*MIB),ok=False)
                self.assertFalse((root/"small.raw").exists())
                run(EXE,"restore",archive,target,ok=False)
                bad = root/"bad.oimap"
                with zipfile.ZipFile(archive) as src, zipfile.ZipFile(bad,"w") as dst:
                    for obj in src.infolist():
                        buf = src.read(obj)
                        if obj.filename.endswith(".wim.xz"):
                            buf = bytes([buf[0]^1])+buf[1:]
                        dst.writestr(obj,buf)
                run(EXE,"restore",bad,root/"bad.raw",ok=False)
                self.assertFalse((root/"bad.raw").exists())
                if gpt:
                    with source.open("r+b") as disk:
                        disk.seek(-512+16,2)
                        disk.write(bytes(4))
                    run(EXE,"backup",source,root/"bad-map",ok=False)
                else:
                    with source.open("r+b") as disk:
                        disk.seek(2048*512+3)
                        disk.write(b"-FVE-FS-")
                    run(EXE,"backup",source,root/"encrypted",ok=False)
                self.assertEqual(list(root.glob(".openimage-*")),[])


if __name__ == "__main__":
    unittest.main(verbosity=2)
