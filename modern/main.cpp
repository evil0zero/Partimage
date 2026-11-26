#include "mapped.hpp"
#include <algorithm>
#include <charconv>
#include <iostream>
#include <stdexcept>

#ifdef _WIN32
int wmain(int argc, wchar_t** argv) {
#else
int main(int argc, char** argv) {
#endif
    try {
        if (argc < 2 || oi::fs::path(argv[1]).string() == "--help") {
            std::cout << "partimage-modern disks | verify ARCHIVE | backup SOURCE ARCHIVE\n"
                         "partimage-modern restore ARCHIVE TARGET [--size BYTES] [--grow-last] [--review | --confirm ID]\n"
                         "partimage-modern clone SOURCE TARGET [--grow-last] [--review | --confirm ID]\n";
            return 0;
        }
        auto op = oi::fs::path(argv[1]).string();
        if (op == "verify" && argc == 3) { oi::mapped_verify(argv[2]); return 0; }
        auto disks = oi::discover_disks();
        if (op == "disks" && argc == 2) {
            for (const auto& d : disks) {
                std::cout << d.path << " " << d.model << " " << d.serial << " " << d.bytes
                          << " bytes, sector " << d.sector << " " << d.layout << " " << d.busy << '\n';
                if (d.bus == "NVMe" && d.namespace_id)
                    std::cout << "  NVMe " << d.transport << " NSID " << d.namespace_id << " WWID "
                              << d.namespace_wwid << " logical sector " << d.sector << '\n';
                for (const auto& p : d.partitions)
                    std::cout << "  " << p.number << " " << p.offset << "+" << p.bytes << " " << p.type
                              << " " << p.filesystem << " " << p.mount << '\n';
            }
            return 0;
        }
        if (argc < 4 || (op != "backup" && op != "restore" && op != "clone"))
            throw std::invalid_argument("Invalid arguments. See --help.");
        auto lookup = [&](const oi::fs::path& p) -> const oi::Disk* {
            auto it = std::ranges::find(disks,p,&oi::Disk::path);
            if (it != disks.end()) return &*it;
            if (p.string().starts_with("/dev/") || oi::fs::is_block_file(p))
                throw std::invalid_argument("Use the whole-device name from disks");
            return nullptr;
        };
        auto src = op == "restore" ? nullptr : lookup(argv[2]);
        auto dst = op == "backup" ? nullptr : lookup(argv[3]);
        bool grow = false, review = false;
        std::string confirm;
        std::uint64_t size = 0;
        for (int i = 4; i < argc; ++i) {
            auto arg = oi::fs::path(argv[i]).string();
            if (arg == "--grow-last" && op != "backup") grow = true;
            else if (arg == "--confirm" && dst && i+1 < argc) confirm = oi::fs::path(argv[++i]).string();
            else if (arg == "--review" && dst) review = true;
            else if (arg == "--size" && !dst && op == "restore" && i+1 < argc) {
                auto val = oi::fs::path(argv[++i]).string();
                auto end = val.data()+val.size();
                auto parsed = std::from_chars(val.data(),end,size);
                if (parsed.ec != std::errc{} || parsed.ptr != end || !size) throw std::invalid_argument("Invalid size");
            } else throw std::invalid_argument("Invalid option");
        }
        if (dst) {
            if (dst->running_os || dst->read_only || !dst->busy.empty()) throw std::runtime_error("Protected destination");
            if (review) {
                std::cout << "Overwrite " << dst->path << " " << dst->model << " serial " << dst->serial
                          << ", " << dst->bytes << " bytes from " << oi::fs::path(argv[2]) << "\nConfirm with --confirm '"
                          << oi::confirmation(*dst) << "'\n";
                return 0;
            }
            if (confirm != oi::confirmation(*dst)) throw std::runtime_error("Review destination with --review");
        }
        if (op == "backup") oi::mapped_backup(argv[2],argv[3],src);
        else if (op == "clone") oi::mapped_clone(argv[2],argv[3],src,dst,grow);
        else oi::mapped_restore(argv[2],argv[3],dst,size,grow);
        std::cout << "Verified\n";
        return 0;
    } catch (const std::exception& e) { std::cerr << e.what() << '\n'; return 1; }
}
