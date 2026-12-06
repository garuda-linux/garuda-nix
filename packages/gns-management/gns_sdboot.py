#!/usr/bin/env python3
"""systemd-boot can only load files from the ESP or XBOOTLDR, never from btrfs.

The kernel and initrd of one NixOS generation are copied into SDBOOT_DIR on
$BOOT and a Boot Loader Specification Type 1 entry points at them.
"""

import argparse
import contextlib
import os
import shutil
import subprocess
import sys
import tempfile

SYSTEM_PROFILE = "/nix/var/nix/profiles/system"
SDBOOT_DIR = "garuda-nix"
SDBOOT_ENTRY = "loader/entries/garuda-nix.conf"
SDBOOT_TITLE = "Garuda Linux Nix Subsystem"
# Keeps the generation that the entry boots alive across nix-collect-garbage
SDBOOT_GCROOT = "/nix/var/nix/gcroots/garuda-nix-systemd-boot"


class SdbootError(Exception):
    pass


def uses_systemd_boot(run=subprocess.run):
    try:
        r = run(
            ["bootctl", "is-installed", "--graceful"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False

    return r.returncode == 0


def boot_path(check_output=subprocess.check_output):
    """$BOOT of the Boot Loader Specification: XBOOTLDR if present, else the ESP."""
    return check_output(
        ["bootctl", "--print-boot-path"], text=True, stderr=subprocess.DEVNULL
    ).strip()


def host_boot(
    sdboot=uses_systemd_boot, boot=boot_path, check_output=subprocess.check_output
):
    """Stored in garuda-managed.json, so the NixOS side can find $BOOT without bootctl."""
    try:
        if not sdboot():
            return None

        uuid = check_output(
            ["findmnt", "-n", "-o", "UUID", "-T", boot()],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None

    return {"loader": "systemd-boot", "uuid": uuid} if uuid else None


def esp_name(path, store="/nix/store"):
    rel = os.path.relpath(path, store)

    return rel.replace("/", "-") + ".efi"


def copy_atomic(src, dst):
    if os.path.exists(dst):
        return

    tmp = dst + ".tmp"

    try:
        shutil.copyfile(src, tmp)

        with open(tmp, "rb") as f:
            os.fsync(f.fileno())

        os.replace(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def build_entry(toplevel, kernel_name, initrd_name, params):
    # Same kernel line as NixOS's own GRUB entries (install-grub.pl)
    options = f"init={toplevel}/init {params}".strip()

    return (
        f"title {SDBOOT_TITLE}\n"
        f"linux /{SDBOOT_DIR}/{kernel_name}\n"
        f"initrd /{SDBOOT_DIR}/{initrd_name}\n"
        f"options {options}\n"
    )


def write_entry(boot, system=SYSTEM_PROFILE, gcroot=SDBOOT_GCROOT, store="/nix/store"):
    """Old files are removed only after the new entry is in place, so an interrupted update stays bootable."""
    toplevel = os.path.realpath(system)
    kernel = os.path.realpath(os.path.join(toplevel, "kernel"))
    initrd = os.path.realpath(os.path.join(toplevel, "initrd"))

    if not toplevel.startswith(store + "/") or not (
        os.path.isfile(kernel) and os.path.isfile(initrd)
    ):
        raise SdbootError(f"{system} has no kernel and initrd to boot")

    # The appender would read the secrets from host paths, not from the subsystem
    if os.path.exists(os.path.join(toplevel, "append-initrd-secrets")):
        raise SdbootError(
            "boot.initrd.secrets is not supported with systemd-boot, "
            "the systemd-boot entry was not updated"
        )

    with open(os.path.join(toplevel, "kernel-params")) as f:
        params = f.read().strip()

    target = os.path.join(boot, SDBOOT_DIR)
    entry = os.path.join(boot, SDBOOT_ENTRY)
    os.makedirs(target, exist_ok=True)
    os.makedirs(os.path.dirname(entry), exist_ok=True)

    kernel_name = esp_name(kernel, store)
    initrd_name = esp_name(initrd, store)
    keep = {kernel_name, initrd_name}
    missing = sum(
        os.path.getsize(src)
        for src, name in ((kernel, kernel_name), (initrd, initrd_name))
        if not os.path.exists(os.path.join(target, name))
    )

    if missing and shutil.disk_usage(target).free < missing:
        raise SdbootError(
            f"not enough free space on {boot} for the subsystem kernel and initrd "
            f"({missing // (1024 * 1024)} MiB needed)"
        )

    copy_atomic(kernel, os.path.join(target, kernel_name))
    copy_atomic(initrd, os.path.join(target, initrd_name))

    tmp = entry + ".tmp"

    with open(tmp, "w") as f:
        f.write(build_entry(toplevel, kernel_name, initrd_name, params))
        f.flush()
        os.fsync(f.fileno())

    os.replace(tmp, entry)

    tmp_link = gcroot + ".tmp"

    if os.path.lexists(tmp_link):
        os.remove(tmp_link)

    os.symlink(toplevel, tmp_link)
    os.replace(tmp_link, gcroot)

    for name in os.listdir(target):
        if name not in keep:
            os.remove(os.path.join(target, name))


def mounted_at(uuid, check_output=subprocess.check_output):
    try:
        out = check_output(
            ["findmnt", "-n", "-o", "TARGET", "-S", f"UUID={uuid}"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None

    lines = out.splitlines()

    return lines[0] if lines else None


@contextlib.contextmanager
def boot_mount(
    uuid, run=subprocess.run, check_output=subprocess.check_output, base="/run"
):
    existing = mounted_at(uuid, check_output)

    if existing:
        yield existing
        return

    mnt = tempfile.mkdtemp(prefix="gns-boot-", dir=base)

    try:
        run(["mount", f"UUID={uuid}", mnt], check=True)

        try:
            yield mnt
        finally:
            run(["umount", mnt], check=False)
    finally:
        os.rmdir(mnt)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="gns-sdboot",
        description="Update the Garuda Nix Subsystem systemd-boot entry on the host's $BOOT.",
    )
    p.add_argument("--uuid", required=True, help="filesystem UUID of the host's $BOOT")
    p.add_argument(
        "--system", default=SYSTEM_PROFILE, help="toplevel or profile to boot"
    )
    args = p.parse_args(argv)

    try:
        with boot_mount(args.uuid) as boot:
            write_entry(boot, system=args.system)
    except (OSError, subprocess.CalledProcessError, SdbootError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
