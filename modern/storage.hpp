#pragma once
#include <cstdint>
#include <filesystem>
#include <span>
#include <string>
#include <vector>

namespace oi {
namespace fs = std::filesystem;
using Bytes = std::span<unsigned char>;
using View = std::span<const unsigned char>;

struct Partition {
    std::uint32_t number;
    std::uint64_t offset;
    std::uint64_t bytes;
    std::string type;
    fs::path mount;
    std::string filesystem;
};

struct Disk {
    fs::path path;
    fs::path interface_path;
    std::string model, serial, bus, layout;
    std::uint64_t bytes = 0;
    std::uint32_t sector = 0;
    bool attributes_known = false;
    bool offline = false;
    bool read_only = false;
    bool running_os = false;
    std::vector<Partition> partitions;
    std::uint64_t sequence = 0;
    bool removable = false;
    std::string device_id, busy, namespace_wwid, transport;
    std::uint64_t namespace_id = 0;
    fs::path backing_file;
    bool has_device_identity() const {
#ifdef __linux__
        return sequence != 0;
#else
        return !device_id.empty();
#endif
    }
};

std::vector<Disk> discover_disks();

class File {
public:
    explicit File(const fs::path& path, bool create = false);
    File(const Disk& disk, bool write);
    ~File();
    File(const File&) = delete;
    File& operator=(const File&) = delete;
    std::uint64_t size() const;
    void rewind();
    void seek(std::uint64_t position);
    void read(Bytes data);
    void write(View data);
    void flush();
    void refresh_partitions();
#ifdef _WIN32
    void* native_handle() const { return handle_; }
#endif
#ifdef __linux__
    int descriptor() const { return handle_; }
#endif
private:
    void close() noexcept;
    std::uint64_t disk_size_ = 0;
    bool disk_write_ = false;
#ifdef _WIN32
    void* handle_;
    void* disk_buffer_ = nullptr;
    std::vector<void*> locked_volumes_;
#else
    int handle_;
#ifdef __linux__
    int loop_backing_ = -1;
#endif
#endif
};

class Output {
public:
    explicit Output(const fs::path& target);
    ~Output();
    Output(const Output&) = delete;
    Output& operator=(const Output&) = delete;
    const fs::path& staging() const { return staging_; }
    void publish();
private:
    fs::path target_, directory_, staging_;
};
}

