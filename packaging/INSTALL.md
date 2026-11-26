# Partimage migration preview

On Kali amd64, run `sudo apt install ./partimage-modern_kali-amd64.deb`, then launch `partimage-desktop` or `partimage-modern --help`. APT supplies the filesystem tools and X11 libraries. Qt and the dashboard fonts are compiled into the desktop.

On x64 Windows, run `partimage-modern_windows-x64-setup.exe` and open Partimage Migration Preview from Start. The CLI sits alongside the GUI in Program Files. For imaging, launch as administrator. Windows PowerShell 5.1 and the Windows Storage module must support attaching VHDs. The installer includes Qt in the binaries, the Python worker runtime, Dissect and wimlib. Uninstall through Windows Settings.

Only offline physical disks qualify on Windows. Use a separate recovery environment for the running Windows installation. A restore or clone to a disk requires confirming its displayed identity. Keep the backup and temporary working directory on separate storage from the destination. Windows uses a private temporary fixed VHD for each staged filesystem. Allow free space for the disk being reconstructed, the temporary VHD and an uncompressed WIM.

Mapped archives use an MBR or GPT partition map and LZMA2 preset 9 extreme. Windows filesystem staging currently supports 512-byte logical sectors and individual staging VHDs up to 2040 GiB. Growth supports a final NTFS data partition. The Windows port is a qualification preview. Physical Windows restore, larger-disk migration and bootability require disposable Windows VM testing before use with important data. Public binary redistribution review remains open.
