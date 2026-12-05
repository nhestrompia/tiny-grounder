# Windows VM for live UIA checks

## Verdict

Docker is not a practical Windows VM host on this Mac. Docker Desktop does not expose `/dev/kvm` or `/dev/net/tun` to containers, and the upstream `dockur/windows-arm` documentation says that Docker Desktop on macOS is not supported. The container can fall back to QEMU TCG software emulation, but Windows 11 is then expected to be too slow for the project's 30-minute boot limit.

Use UTM on this Mac unless you already have an ARM64 Linux machine with KVM. The Docker scripts in `runs/windows/` are still useful on that Linux machine, and they fail closed on this Mac before downloading the Windows image or ISO.

## Files

| Path | Purpose |
|---|---|
| `runs/windows/up.sh` | Create or start the managed Docker VM. Refuses to continue when KVM is absent unless `ALLOW_TCG=1` is set. |
| `runs/windows/down.sh` | Stop the managed Docker VM. It does not stop unrelated containers. |
| `runs/windows/status.sh` | Show container state, ports, resource use, and storage size. |
| `runs/windows/copy-grounder.sh` | Copy `grounder`, `grounder_tool`, `pyproject.toml`, and `tools/uia_live_check.py` when present into `runs/windows/share/tiny-grounder`. |
| `runs/windows/ssh-command.sh` | Run a command in the guest over localhost SSH. |
| `runs/windows/oem/provision.ps1` | Install Python 3.12.10 ARM64, pywinauto 0.6.9, and OpenSSH Server. |
| `runs/windows/share/run-uia-check.ps1` | Guest-side wrapper for the Docker/KVM UIA check path. |
| `runs/windows/utm/bootstrap.ps1` | One-command, idempotent UTM guest bootstrap: pinned Python, pywinauto, key-only OpenSSH, subnet-scoped firewall and scratch directories. |
| `runs/windows/utm/connect.sh` | Generate the dedicated UTM SSH key, print its public key, test SSH, or run one guest command. |
| `runs/windows/utm/sync.sh` | Sync the Python packages, live checker and WinForms fixture source to `C:\tg`; optionally build the fixture. |
| `runs/windows/utm/run.sh` | Run the UIA live check or another guest command and write results under `runs/windows/results/`. |
| `runs/windows/utm/README.md` | Exact operator steps for the UTM path. |
| `grounder/extract/windows/Fixtures/GrounderFixture` | Repository-owned WinForms fixture mirroring the macOS fixture controls. |
| `runs/windows/storage/` | VM disk and firmware state. This directory is ignored by git through the existing `/runs/` rule. |
| `runs/windows/share/` | Only host directory shared with the guest. |

The Docker image is pinned as `dockurr/windows-arm:6.06` with multi-arch digest `sha256:b4fc524844b078e0aa4cedd4a3e215cfeed64d81ee2243908de31eae38b1e727`. The upstream GitHub project links this Docker Hub publisher, and pushes shown on Docker Hub are by the upstream maintainer.

The VM installs `VERSION=11e`, the Windows 11 Enterprise ARM64 evaluation. Upstream resolves this version to a Microsoft `software-static.download.prss.microsoft.com` ISO and has a pinned SHA256 for it. The scripts do not use a product key or activation bypass.

## Run the Docker VM on an ARM64 Linux KVM host

Use this path on an ARM64 Linux machine where `/dev/kvm` exists. Do not use it as the normal path on this Mac.

1. Check that the machine has at least 36 GiB free.
2. Start the VM:

   ```bash
   bash runs/windows/up.sh
   ```

3. Open `http://127.0.0.1:8006` and wait for the automatic installation to reach the desktop.
4. Wait until provisioning finishes. The guest writes `C:\OEM\provision-done.txt` and starts `sshd`.
5. Check state and resource use:

   ```bash
   bash runs/windows/status.sh
   ```

6. Stop the VM:

   ```bash
   bash runs/windows/down.sh
   ```

The VM receives 4 vCPUs and 4 GiB RAM. Docker also limits the container to 4 CPUs and 5 GiB RAM. The virtual disk can grow to 64 GiB but starts small. Web, SSH, and RDP ports bind only to `127.0.0.1`. The only host share is `runs/windows/share`.

## Connect to the Docker guest

Use one of these interfaces:

- Web console: `http://127.0.0.1:8006`.
- RDP: `127.0.0.1:3389`, user `Docker`, password `admin`.
- SSH command helper:

  ```bash
  bash runs/windows/ssh-command.sh powershell -NoProfile -Command "Get-ComputerInfo"
  ```

`up.sh` creates a local ed25519 key in `runs/windows/ssh/` and provisions its public key into the guest. The key stays in the gitignored `runs/` tree. Password authentication also remains available with the image's documented default account.

## Run the UIA check

Run these commands on the host:

```bash
bash runs/windows/copy-grounder.sh
bash runs/windows/ssh-command.sh powershell -NoProfile -ExecutionPolicy Bypass -File Z:\run-uia-check.ps1
```

The wrapper uses `Z:\tiny-grounder` as `PYTHONPATH`, installs `pywinauto==0.6.9` if needed, and runs `tools/uia_live_check.py`. If the checker is absent because the copy step did not run, it verifies only that `grounder.extract.uia` and `pywinauto` import in the guest.

If `Z:` is not visible in the SSH session, open an RDP session once as user `Docker` so Windows maps the `Shared` drive, then retry the command.

## Recommended path on this Mac: UTM

UTM uses Apple's hypervisor directly, so the Windows ARM64 guest runs with hardware acceleration. Docker inside the Linux VM cannot use that hypervisor.

1. Install UTM from the Mac App Store or the official `utmapp/UTM` GitHub releases page.
2. Open the [Microsoft Evaluation Center Windows 11 Enterprise page](https://www.microsoft.com/en-us/evalcenter/evaluate-windows-11-enterprise).
3. Register, accept the evaluation terms, and download the Windows 11 Enterprise Arm64 ISO.
4. Open UTM and click **+**.
5. Select **Virtualize**, then **Windows**.
6. Select the Arm64 evaluation ISO.
7. Keep **Install Windows 10 or higher** and **Install drivers and SPICE tools** checked.
8. Assign 4 CPU cores, 4 GiB or 8 GiB RAM, and a 64 GiB disk.
9. Use UTM shared networking. A shared directory is optional because the bootstrap also supports clipboard transfer.
10. Start the VM and complete Windows Setup with a local account and an invented user name.
11. When the desktop is ready, follow `runs/windows/utm/README.md`. The single elevated guest command is:

    ```powershell
    powershell -NoProfile -ExecutionPolicy Bypass -File C:\tg-bootstrap\bootstrap.ps1
    ```

12. Copy the printed `VM_IP` and `VM_USER` values into `runs/windows/utm/vm.env` on the Mac.
13. Run the Mac-side verification sequence:

    ```bash
    bash runs/windows/utm/connect.sh --test
    bash runs/windows/utm/sync.sh --build-fixture
    bash runs/windows/utm/run.sh --check
    ```

The bootstrap is download-free to transfer: copy it with UTM clipboard sharing or a UTM shared folder. Inside the VM it downloads only pinned official artifacts: Python 3.12.10 ARM64 from python.org with a pinned SHA256, pywinauto 0.6.9 and its pinned/hash-verified Python dependencies from PyPI, and optionally Microsoft .NET SDK 8.0.428 ARM64 with a pinned SHA512 for the fixture build. It enables the Windows OpenSSH Server capability, installs only the Mac-generated public key, disables SSH password authentication, and limits the SSH firewall rule to the detected UTM host subnet.

`connect.sh` first uses `VM_IP` from `runs/windows/utm/vm.env`. If that value is blank and `VM_NAME` is filled, it tries UTM's documented `/Applications/UTM.app/Contents/MacOS/utmctl ip-address` interface. The [official UTM scripting documentation](https://docs.getutm.app/scripting/scripting/) notes that guest interface commands can require the guest agent; on this Mac the command can also be blocked by local automation permission. The manually copied bootstrap address is therefore the dependable path. These scripts never start, stop or otherwise control the VM.

The live check exercises the snapshot-first core with the UIA adapter. It uses invented files under `C:\tg-scratch`, Settings read-only pages, a new Notepad document closed without saving, Explorer navigation to `This PC`, and the repository-owned WinForms `GrounderFixture`. The fixture mirrors the macOS fixture: editable text, checkbox, radio buttons, combo box, expandable tree, 50-row details list, menu and modal sheet. Reports include per-action latency plus p50/p95 latency and are written under `runs/windows/results/`.

The evaluation is time-limited by Microsoft. Do not bypass activation or evaluation expiry. Microsoft's support page names Parallels Desktop as the authorized commercial Mac virtualization option; UTM is the cheaper technical path, but the same Windows license requirements apply.

## Cloud Windows VM

An Azure Windows on Arm VM is the cheapest cloud option for a short test because billing is hourly. It costs more than UTM if left running.

1. Create or sign in to an Azure account.
2. Follow Microsoft's [Create a Windows on Arm VM in the Azure portal](https://learn.microsoft.com/en-us/windows/arm/create-arm-vm) quickstart.
3. Choose a Windows 11 Arm64 Marketplace image.
4. Choose the `D2ps_v5` size for a small test.
5. Allow only RDP inbound, or restrict the source address to your current public IP.
6. Confirm the Windows licensing checkbox only if your subscription has the required rights.
7. Connect with the Windows App or Microsoft Remote Desktop client.
8. Copy `runs/windows/share` into the guest, run `windows-provision.ps1` as Administrator, then run `run-uia-check.ps1`.
9. Enable Auto-shutdown.
10. When the test ends, delete the resource group so the VM, disk, public IP, and network resources stop billing.

Windows 365 is simpler on a Mac and is Microsoft's supported Cloud PC path, but it is billed per user per month and is usually more expensive for one short verification.

## Spare PC

A spare Windows PC is the lowest-friction correctness environment because no nested virtualization or CPU emulation is involved.

1. Use an existing licensed Windows 11 installation, or install Windows 11 Enterprise Evaluation from Microsoft's Evaluation Center.
2. Copy `runs/windows/share` to the PC.
3. Open PowerShell as Administrator.
4. Run `windows-provision.ps1` and wait for `Provisioning completed successfully`.
5. Run `run-uia-check.ps1`.
6. For host access, connect with SSH and the PC's local user account. The provisioning script already installs and starts OpenSSH Server.

## Disk use and wipe

Expected Docker disk use on the host:

- Container image: about 158 MiB compressed for the ARM64 image, plus container runtime files.
- Windows ISO: about 4.0 GiB during installation. The configuration sets `REMOVE=Y`, so the installer deletes it after installation.
- VM disk: sparse or growable, with a 64 GiB maximum. Expect tens of GiB after Windows Setup, not the full 64 GiB on first boot.

To wipe the Docker VM disk:

```bash
bash runs/windows/down.sh
rm -rf runs/windows/storage
mkdir -p runs/windows/storage
```

This deletes the Windows installation, installed applications, guest SSH trust state stored in the VM, and all files outside the shared folder. It does not delete `runs/windows/share`. The next `up.sh` run performs a fresh Windows installation.

## Measured evidence on this Mac

- Host: Mac17,2, arm64, macOS 26.6, 32 GiB RAM, 10 cores.
- Docker Desktop: 4.85.0, engine 29.6.2, Linux/arm64 VM with 10 CPUs and about 7.75 GiB RAM.
- Free disk before the test: 49 GiB. It later fell to 37 GiB during the session; temporary verification images were removed after the checks.
- Container probe: `/dev/kvm`, `/dev/net/tun`, `/dev/vhost-net`, and `/dev/vhost-vsock` are absent.
- Explicit `--device /dev/kvm` probe fails with `no such file or directory`.
- `runs/windows/up.sh` exits with code 2 before pulling the Windows image when KVM is absent.

Full evidence is in `runs/windows/logs/host-probe.log`, `runs/windows/logs/research-notes.md`, and `runs/windows/report.md`.
