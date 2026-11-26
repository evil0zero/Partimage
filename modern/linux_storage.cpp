#include "storage.hpp"

#include <algorithm>
#include <blkid/blkid.h>
#include <charconv>
#include <fcntl.h>
#include <fstream>
#include <libudev.h>
#include <linux/fs.h>
#include <linux/loop.h>
#include <map>
#include <memory>
#include <sstream>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

namespace oi {
namespace {
std::string field(const fs::path& path) {
    std::ifstream stream(path);
    std::string value;
    std::getline(stream, value);
    return value;
}

std::uint64_t number(const fs::path& path) {
    auto text = field(path);
    std::uint64_t value{};
    auto result = std::from_chars(text.data(), text.data() + text.size(), value);
    return result.ec == std::errc{} && result.ptr == text.data() + text.size() ? value : 0;
}

using Mounts = std::multimap<std::string, std::pair<std::string, std::string>>;
Mounts mounted() {
    Mounts result;
    std::ifstream input("/proc/self/mountinfo");
    if (!input) throw std::runtime_error("Cannot read kernel mount state");
    for (std::string line; std::getline(input, line);) {
        std::istringstream row(line);
        std::string id, parent, device, root, mount, token, type;
        if (!(row >> id >> parent >> device >> root >> mount))
            throw std::runtime_error("Invalid kernel mount information");
        while (row >> token && token != "-") {}
        row >> type;
        for (std::size_t i = 0; (i = mount.find('\\', i)) != std::string::npos; ++i) {
            if (i + 3 < mount.size() && mount.find_first_not_of("01234567", i+1) >= i+4) {
                auto ch = static_cast<char>(std::stoi(mount.substr(i+1,3), nullptr, 8));
                mount.replace(i, 4, 1, ch);
            }
        }
        result.emplace(device, std::pair{mount, type});
    }
    return result;
}

struct Properties {
    std::unique_ptr<udev_device, decltype(&udev_device_unref)> udev_info;
    std::unique_ptr<std::remove_pointer_t<blkid_probe>, decltype(&blkid_free_probe)> probe;
    Properties(udev* ctx, const fs::path& sys, const fs::path& node)
        : udev_info(udev_device_new_from_syspath(ctx, sys.c_str()), udev_device_unref),
          probe(blkid_new_probe_from_filename(node.c_str()), blkid_free_probe) {
        if (probe) {
            blkid_probe_enable_partitions(probe.get(), 1);
            blkid_probe_set_partitions_flags(probe.get(), BLKID_PARTS_ENTRY_DETAILS);
            if (blkid_do_safeprobe(probe.get()) != 0) probe.reset();
        }
    }
    std::string get(const char* key, const char* blk = nullptr) const {
        const char* value = nullptr;
        if (blk && probe && blkid_probe_lookup_value(probe.get(), blk, &value, nullptr) == 0)
            return value;
        if (udev_info) value = udev_device_get_property_value(udev_info.get(), key);
        return value ? value : "";
    }
};

std::string inspect_use(const fs::path& sys, const Mounts& mounts, Disk& disk, Partition* part = nullptr) {
    const auto dev = field(sys / "dev");
    if (dev.empty()) return "device changed";
    auto [first, last] = mounts.equal_range(dev);
    for (auto it = first; it != last; ++it) {
        const auto& [mount, type] = it->second;
        if (mount == "/" || mount == "/usr" || mount == "/boot" || mount == "/boot/efi" ||
            mount.starts_with("/run/live/")) disk.running_os = true;
        if (part) {
            part->mount = part->mount.empty() ? mount : part->mount.string() + ", " + mount;
            part->filesystem = type;
        }
    }
    if (first != last) return "mounted";
    if (!fs::is_empty(sys / "holders")) return "used by another block device";
    return {};
}

Disk inspect_disk(udev* ctx, const fs::path& sys, const Mounts& mounts) {
    Disk disk;
    disk.path = fs::path("/dev") / sys.filename();
    disk.interface_path = fs::canonical(sys);
    disk.bytes = number(sys / "size") * 512;
    disk.sector = number(sys / "queue/logical_block_size");
    disk.sequence = number(sys / "diskseq");
    disk.device_id = field(sys / "dev");
    disk.removable = number(sys / "removable") != 0;
    disk.read_only = field(sys / "ro") != "0";
    disk.attributes_known = true;
    Properties props(ctx, disk.interface_path, disk.path);
    disk.bus = props.get("ID_BUS");
    if (disk.bus == "ata") disk.bus = "SATA/ATA";
    if (disk.bus.empty()) disk.bus = sys.filename().string().starts_with("nvme") ? "NVMe" :
        (disk.interface_path.string().starts_with("/sys/devices/virtual/") ? "Virtual" : "Unknown");
    if (sys.filename().string().starts_with("nvme")) {
        disk.bus = "NVMe";
        disk.namespace_id = number(sys / "nsid");
        disk.namespace_wwid = field(sys / "wwid");
        disk.transport = field(sys / "device/transport");
    }
    disk.model = field(sys / "device/model");
    if (disk.model.empty()) disk.model = props.get("ID_MODEL");
    disk.serial = field(sys / "device/serial");
    if (disk.serial.empty()) disk.serial = props.get("ID_SERIAL_SHORT");
    disk.layout = props.get("ID_PART_TABLE_TYPE", "PTTYPE");
    disk.busy = inspect_use(sys, mounts, disk);
    if (!fs::is_empty(sys / "slaves")) disk.busy = "stacked block device";
    const auto name = sys.filename().string();
    if (name.starts_with("loop")) disk.backing_file = field(sys / "loop/backing_file");
    for (auto& entry : fs::directory_iterator(sys)) {
        const auto& p = entry.path();
        if (!fs::exists(p / "partition")) continue;
        Partition part{};
        part.number = number(p / "partition");
        part.offset = number(p / "start") * 512;
        part.bytes = number(p / "size") * 512;
        Properties pp(ctx, fs::canonical(p), fs::path("/dev") / p.filename());
        part.filesystem = pp.get("ID_FS_TYPE", "TYPE");
        part.type = pp.get("ID_PART_ENTRY_TYPE", "PART_ENTRY_TYPE");
        if (part.type == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b") part.type = "EFI System";
        if (part.type == "e3c9e316-0b5c-4db8-817d-f92df00215ae") part.type = "Microsoft Reserved";
        if (part.type == "de94bba4-06d1-4d40-a16a-bfd50179d6ac") part.type = "Windows Recovery";
        auto use = inspect_use(p, mounts, disk, &part);
        if (!use.empty()) disk.busy = use;
        disk.partitions.push_back(std::move(part));
    }
    std::ranges::sort(disk.partitions, {}, &Partition::offset);
    return disk;
}
}

std::vector<Disk> linux_disks() {
    std::unique_ptr<udev, decltype(&udev_unref)> ctx(udev_new(), udev_unref);
    if (!ctx) throw std::runtime_error("Cannot initialize udev");
    const auto mounts = mounted();
    std::vector<Disk> disks;
    for (const auto& entry : fs::directory_iterator("/sys/block")) {
        if (!number(entry.path() / "size")) continue;
        try {
            disks.push_back(inspect_disk(ctx.get(), entry.path(), mounts));
        } catch (const fs::filesystem_error&) {
            if (fs::exists(entry.path())) throw;
        }
    }
    std::ranges::sort(disks, {}, &Disk::path);
    return disks;
}

File::File(const Disk& disk, bool write) {
    if (!disk.sequence || !disk.sector || (1U << 20) % disk.sector ||
        !disk.bytes || disk.bytes % disk.sector || disk.running_os || !disk.busy.empty())
        throw std::runtime_error("Disk is in use, protected or has unsupported geometry: " + disk.busy);
    handle_ = ::open(disk.path.c_str(), O_EXCL | O_NOFOLLOW | O_CLOEXEC | (write ? O_RDWR : O_RDONLY));
    if (handle_ < 0) throw std::system_error(errno, std::generic_category(),
        "Opening offline disk exclusively (device access permission required)");
    try {
        struct stat st{};
        std::uint64_t capacity{}, sequence{};
        int sector{}, ro{};
        if (fstat(handle_, &st) || !S_ISBLK(st.st_mode) ||
            ioctl(handle_, BLKGETSIZE64, &capacity) || ioctl(handle_, BLKSSZGET, &sector) ||
            ioctl(handle_, BLKGETDISKSEQ, &sequence) || ioctl(handle_, BLKROGET, &ro) ||
            flock(handle_, LOCK_EX | LOCK_NB))
            throw std::runtime_error("Cannot establish exclusive disk identity and geometry");
        const auto id = std::to_string(major(st.st_rdev)) + ":" + std::to_string(minor(st.st_rdev));
        const auto sys = fs::canonical(fs::path("/sys/dev/block") / id);
        if (id != disk.device_id || sys != disk.interface_path || sequence != disk.sequence ||
            capacity != disk.bytes || sector <= 0 || static_cast<unsigned>(sector) != disk.sector ||
            (write && ro)) throw std::runtime_error("Disk changed or is read-only. Refresh the inventory.");
        std::unique_ptr<udev, decltype(&udev_unref)> ctx(udev_new(), udev_unref);
        if (!ctx) throw std::runtime_error("Cannot initialize udev");
        auto actual = inspect_disk(ctx.get(), sys, mounted());
        if (disk.bus == "NVMe" && (!disk.namespace_id || disk.namespace_wwid.empty() ||
            actual.namespace_id != disk.namespace_id || actual.namespace_wwid != disk.namespace_wwid))
            throw std::runtime_error("Cannot revalidate NVMe namespace identity");
        if (actual.running_os || !actual.busy.empty() || actual.serial != disk.serial ||
            actual.model != disk.model || actual.backing_file != disk.backing_file)
            throw std::runtime_error("Disk identity or use changed");
        if (major(st.st_rdev) == 7) {
            struct loop_info64 info{};
            struct stat backing{};
            if (ioctl(handle_, LOOP_GET_STATUS64, &info) || stat(disk.backing_file.c_str(), &backing) ||
                !S_ISREG(backing.st_mode) || info.lo_inode != backing.st_ino ||
                info.lo_device != backing.st_dev)
                throw std::runtime_error("Cannot verify regular loop backing file");
            loop_backing_ = ::open(disk.backing_file.c_str(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            if (loop_backing_ < 0 || fstat(loop_backing_, &backing) || info.lo_inode != backing.st_ino ||
                info.lo_device != backing.st_dev || flock(loop_backing_, LOCK_EX | LOCK_NB))
                throw std::runtime_error("Loop backing file is already in use or changed");
            for (const auto& entry : fs::directory_iterator("/sys/block")) {
                if (entry.path().filename() == sys.filename()) continue;
                auto other = field(entry.path() / "loop/backing_file");
                struct stat alias{};
                if (!other.empty() && (!stat(other.c_str(), &alias) ?
                    alias.st_dev == backing.st_dev && alias.st_ino == backing.st_ino : true))
                    throw std::runtime_error("Loop backing file is shared or cannot be distinguished");
            }
        }
        disk_size_ = capacity;
        disk_write_ = write;
    } catch (...) {
        close();
        throw;
    }
}

void File::refresh_partitions() {
    if (ioctl(handle_, BLKRRPART) != 0)
        throw std::system_error(errno, std::generic_category(), "Data verified but kernel partition rescan failed");
}
}
