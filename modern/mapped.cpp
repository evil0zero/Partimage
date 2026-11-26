#include "mapped.hpp"
#include <algorithm>
#include <array>
#include <cerrno>
#include <cstdlib>
#include <fcntl.h>
#include <fstream>
#include <memory>
#ifdef _WIN32
#include <QProcess>
#include <QTemporaryDir>
#include <windows.h>
#else
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>

extern char** environ;
#endif
namespace oi {
namespace {
#ifdef _WIN32
class Temporary {
    QTemporaryDir directory;
public:
    explicit Temporary(const fs::path& parent)
        : directory(QString::fromStdWString((parent / L".partimage-XXXXXX").wstring())) {
        if (!directory.isValid()) throw std::runtime_error("Creating temporary workspace failed");
        path = directory.path().toStdWString();
    }
    fs::path path;
};

void worker(const char* action, const File& input, std::uint64_t size, unsigned sector,
            const fs::path& output, bool grow = false, bool raw = false) {
    std::wstring path(32768, 0);
    auto length = GetModuleFileNameW(nullptr, path.data(), path.size());
    if (!length || length >= path.size()) throw std::runtime_error("Cannot locate installed worker");
    path.resize(length);
    auto root = fs::path(path).parent_path();
    QProcess proc;
    proc.setProgram(QString::fromStdWString((root / L"runtime/python.exe").wstring()));
    proc.setArguments({"-I", QString::fromStdWString((root / L"mapped/worker.py").wstring()),
        action, QString("%1:%2:%3").arg(GetCurrentProcessId())
            .arg(reinterpret_cast<quintptr>(input.native_handle())).arg(raw ? sector : 0),
        QString::number(size), QString::number(sector), QString::fromStdWString(output.wstring()), grow ? "1" : "0"});
    proc.start();
    if (!proc.waitForStarted() || !proc.waitForFinished(-1))
        throw std::runtime_error(proc.errorString().toStdString());
    if (proc.exitStatus() != QProcess::NormalExit || proc.exitCode())
        throw std::runtime_error(proc.readAllStandardError().right(8192).toStdString());
}
#else
class Temporary {
public:
    explicit Temporary(const fs::path& parent) {
        std::string name = (parent / ".openimage-mapped-XXXXXX").string();
        if (!mkdtemp(name.data())) throw std::system_error(errno, std::generic_category(), "Creating private workspace");
        path = name;
    }
    ~Temporary() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
    fs::path path;
};

void worker(const char* action, const File& input, std::uint64_t size, unsigned sector,
            const fs::path& output, bool grow = false, [[maybe_unused]] bool raw = false) {
    const auto script = fs::read_symlink("/proc/self/exe").parent_path() / "mapped/worker.py";
    std::vector<std::string> args{"/usr/bin/python3", "-I", script.string(), action, "0",
        std::to_string(size), std::to_string(sector), output.string(), grow ? "1" : "0"};
    std::vector<char*> argv;
    for (auto& arg : args) argv.push_back(arg.data());
    argv.push_back(nullptr);
    int errors[2];
    if (pipe2(errors, O_CLOEXEC)) throw std::system_error(errno, std::generic_category(), "Creating worker pipe");
    posix_spawn_file_actions_t actions;
    int rc = posix_spawn_file_actions_init(&actions);
    pid_t pid{};
    if (!rc) {
        rc = posix_spawn_file_actions_adddup2(&actions, input.descriptor(), STDIN_FILENO);
        if (!rc) rc = posix_spawn_file_actions_adddup2(&actions, errors[1], STDERR_FILENO);
        if (!rc) rc = posix_spawn(&pid, argv[0], &actions, nullptr, argv.data(), environ);
        posix_spawn_file_actions_destroy(&actions);
    }
    ::close(errors[1]);
    std::string message;
    if (!rc) {
        std::array<char, 2048> buffer;
        for (;;) {
            auto n = ::read(errors[0], buffer.data(), buffer.size());
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) break;
            message.append(buffer.data(), n);
            if (message.size() > 8192) message.erase(0, message.size()-8192);
        }
    }
    ::close(errors[0]);
    if (rc) throw std::system_error(rc, std::generic_category(), "Starting mapped archive worker");
    int status{};
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR) throw std::system_error(errno, std::generic_category(), "Waiting for archive worker");
    if (!WIFEXITED(status) || WEXITSTATUS(status))
        throw std::runtime_error(message.empty() ? "Mapped archive worker failed" : message);
}

#endif

void copy_ranges(const fs::path& ranges, File& src, File& dst, bool check) {
    std::ifstream list(ranges);
    std::vector<unsigned char> data(1U << 20), compared(data.size());
    std::uint64_t pos, len;
    while (list >> pos >> len) {
        if (!len || pos >= src.size() || len > src.size()-pos || pos >= dst.size() || len > dst.size()-pos)
            throw std::runtime_error("Invalid prepared range");
        src.seek(pos);
        dst.seek(pos);
        while (len) {
            auto n = static_cast<std::size_t>(std::min<std::uint64_t>(len,data.size()));
            src.read(Bytes(data).first(n));
            if (check) {
                dst.read(Bytes(compared).first(n));
                if (!std::equal(data.begin(), data.begin()+n, compared.begin()))
                    throw std::runtime_error("Mapped destination readback mismatch");
            } else dst.write(View(data).first(n));
            len -= n;
        }
    }
    if (!list.eof()) throw std::runtime_error("Cannot read prepared range list");
}
}

bool is_mapped(const fs::path& path) {
    File file(path);
    std::array<unsigned char,4> marker{};
    if (file.size() >= marker.size()) file.read(marker);
    return marker == std::array<unsigned char,4>{'P','K',3,4};
}

std::string confirmation(const Disk& disk) {
#ifdef _WIN32
    return disk.path.string() + "@" + disk.device_id;
#else
    return disk.path.string() + "@" + disk.device_id + "#" + std::to_string(disk.sequence) +
        (disk.bus == "NVMe" ? "/" + disk.namespace_wwid : "");
#endif
}

void mapped_backup(const fs::path& source, const fs::path& archive, const Disk* disk, unsigned sector) {
    File input = disk ? File(*disk, false) : File(source);
    Output out(archive);
    worker("capture", input, input.size(), disk ? disk->sector : sector, out.staging(), false, disk != nullptr);
#ifndef _WIN32
    File verified(out.staging());
    verified.flush();
#endif
    out.publish();
}

void mapped_verify(const fs::path& archive) {
    File input(archive);
    worker("verify", input, 0, 0, {});
}

void mapped_restore(const fs::path& archive, const fs::path& destination, const Disk* disk,
                    std::uint64_t bytes, bool grow) {
    File input(archive);
    auto out = disk ? nullptr : std::make_unique<Output>(destination);
    Temporary workspace(disk ? fs::temp_directory_path() : out->staging().parent_path());
    auto staged = workspace.path / "prepared.raw";
    worker("restore", input, disk ? disk->bytes : bytes, disk ? disk->sector : 0, staged, grow);
    if (!disk) {
        fs::rename(staged, out->staging());
        out->publish();
        return;
    }
    File prepared(staged);
    if (prepared.size() != disk->bytes) throw std::runtime_error("Prepared disk geometry mismatch");
    File writer(*disk, true);
    auto ranges = staged.string()+".ranges";
    copy_ranges(ranges, prepared, writer, false);
    writer.flush();
    copy_ranges(ranges, prepared, writer, true);
    writer.refresh_partitions();
}

void mapped_clone(const fs::path& source, const fs::path& target, const Disk* input, const Disk* output, bool grow) {
    if (input && output && input->interface_path == output->interface_path)
        throw std::runtime_error("Select two different disks");
    Temporary workspace(fs::temp_directory_path());
    auto archive = workspace.path / "clone.oimap";
    mapped_backup(source,archive,input);
    mapped_restore(archive,target,output,0,grow);
}
}
