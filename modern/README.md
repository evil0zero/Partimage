# Partimage Linux migration preview

The C++20 CLI uses sysfs, libudev and libblkid. Its Python 3.11+ worker uses dissect.ntfs, wimlib-imagex, mkntfs and fsck.fat. LZMA2 compression uses the Python standard library with preset 9 extreme. The archive contains an MBR or GPT map and XZ-compressed partition payloads. NTFS uses recursive Windows file capture. FAT uses allocated regions, including directory metadata. The original Partimage CLI and format remain in the upstream source tree.

Build with CMake, Ninja and the development headers for libudev and libblkid. Select Flaming Dragon using its absolute g++ path in CMAKE_CXX_COMPILER. Install dissect.ntfs 3.16 for the system Python or into build/mapped/python. Install wimtools, ntfs-3g and dosfstools for the worker. The tests additionally need util-linux and mtools.

    cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_COMPILER=/opt/FlamingDragon/gcc-16.2.0-x86_64-private-linux-gnu/bin/g++
    cmake --build build
    build/partimage-modern disks
    build/partimage-modern backup offline.raw archive.pim
    build/partimage-modern verify archive.pim
    build/partimage-modern restore archive.pim restored.raw --size 100663296 --grow-last
    python3 modern/test_migration.py build/partimage-modern

The optional size is in bytes. Growth applies only to a final NTFS data partition. Disk writes require an offline target, exclusive access, and the identity printed by --review. NVMe namespace ID and WWID are checked again after opening the device. Use a trusted private workspace with enough free space for staging the allocated data, an uncompressed WIM and readback.

The disposable regular-file tests cover primary MBR, mirrored GPT, larger destination images, NTFS alternate streams, nested paths and an EFI file. The preview rejects unsupported encrypted volumes. Bootability, physical NVMe writes, multipath failover and legacy archive import into the new CLI are unqualified. The regular-file input convention is 512-byte logical sectors. The upstream GPL notices and history are retained.
