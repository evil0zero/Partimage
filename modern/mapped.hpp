#pragma once
#include "storage.hpp"

namespace oi {
void mapped_backup(const fs::path& source, const fs::path& archive, const Disk* disk = nullptr,
                   unsigned sector = 512);
void mapped_restore(const fs::path& archive, const fs::path& destination, const Disk* disk = nullptr,
                    std::uint64_t bytes = 0, bool grow = false);
void mapped_clone(const fs::path& source, const fs::path& target, const Disk* input, const Disk* output,
                  bool grow = false);
void mapped_verify(const fs::path& archive);
bool is_mapped(const fs::path& path);
std::string confirmation(const Disk& disk);
}
