#!/usr/bin/env python3
import grp
import json
import os
import pwd
import re
import subprocess
import sys
from typing import Any


def repo_path():
    env = os.environ.get("GNS_INSTALLER_LIB")

    if env:
        return env

    return os.path.normpath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "calamares-nixos-extensions",
            "installer-lib",
        )
    )


sys.path.insert(0, repo_path())
import garuda_progress as gprog
import garuda_subsystem as gs
import gns_sdboot as sdboot

GRUB_ENTRY = """#!/bin/sh
exec tail -n +3 $0

menuentry 'Garuda Linux Nix Subsystem' --class garuda --class gnu-linux --class gnu --class os {
    configfile /@nix-subsystem/boot/grub/grub.cfg
}
"""

LOCALE_RE = re.compile(r"^[A-Za-z_]+=.+$")


class UpdateError(Exception):
    pass


def detect_virt():
    try:
        out = subprocess.check_output(["systemd-detect-virt"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "none"

    return out or "none"


def shadow_hash(user):
    try:
        with open("/etc/shadow") as f:
            for line in f:
                if line.startswith(user + ":"):
                    return line.rstrip("\n").split(":")[1]
    except OSError:
        pass

    return ""


def groups_of(user, gid):
    groups = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}

    try:
        groups.add(grp.getgrgid(gid).gr_name)
    except KeyError:
        pass

    return groups


def collect_host():
    host: dict[str, Any] = {}
    users = []

    for entry in pwd.getpwall():
        if entry.pw_uid >= 1000 and entry.pw_dir.startswith("/home/"):
            admin = bool(groups_of(entry.pw_name, entry.pw_gid) & {"sudo", "wheel"})
            users.append(
                {
                    "name": entry.pw_name,
                    "uid": entry.pw_uid,
                    "hashed_password": shadow_hash(entry.pw_name),
                    "fullname": entry.pw_gecos.split(",")[0].strip(),
                    "home": entry.pw_dir,
                    "wheel": admin,
                }
            )

    if users:
        host["users"] = users

    root_hash = shadow_hash("root")

    if root_hash:
        host["hashed_root_password"] = root_hash

    try:
        with open("/etc/locale.conf") as f:
            locale = dict(
                line.rstrip("\n").split("=", 1)
                for line in f
                if LOCALE_RE.match(line.rstrip("\n"))
            )
    except OSError:
        locale = {}

    if locale:
        host["locale"] = locale

    try:
        with open("/etc/vconsole.conf") as f:
            keymap = next(
                (
                    line.rstrip("\n").split("=", 1)[1]
                    for line in f
                    if line.startswith("KEYMAP=")
                ),
                "",
            )
    except OSError:
        keymap = ""

    if keymap:
        host["keymap"] = keymap

    try:
        with open("/etc/timezone") as f:
            timezone = f.read().strip()
    except OSError:
        timezone = ""

    if timezone:
        host["timezone"] = timezone

    try:
        installed = subprocess.check_output(
            ["pacman", "-Qq", "garuda-nvidia-config", "garuda-nvidia-prime-config"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).split()
    except (OSError, subprocess.CalledProcessError):
        installed = []

    if "garuda-nvidia-prime-config" in installed:
        host.setdefault("hardware", {})["nvidia"] = "prime"
    elif "garuda-nvidia-config" in installed:
        host.setdefault("hardware", {})["nvidia"] = "nvidia"

    # Only on systemd-boot hosts, GRUB hosts keep the same garuda-managed.json
    boot = sdboot.host_boot()

    if boot:
        host["boot"] = boot

    return host


def apply_managed(config, host, uuid, virt, version):
    config = dict(config)
    v2 = dict(config.get("v2", {}))

    if (config.get("version") or 0) < 2:
        if host is None:
            raise UpdateError(
                "Garuda Nix Subsystem must be updated from the "
                'host system. Run "garuda-nix-subsystem update"'
            )

        config.pop("v1", None)
        v2["subsystem"] = True

    if host is not None:
        v2.pop("host", None)

        if host:
            v2["host"] = host

    v2.pop("auto", None)
    v2["auto"] = {"uuid": uuid, "hardware": {"virt": virt}}
    config["v2"] = v2
    config["version"] = int(version)
    return config


def nixos_dir(mnt):
    """/etc/nixos of the system mounted at mnt, an empty mnt is the running system."""
    return os.path.join(mnt or "/", "etc/nixos")


def build_install_cmd(mnt, hostname):
    return [
        "nixos-install",
        "-j",
        "auto",
        "--no-root-password",
        "--root",
        mnt,
        "--flake",
        f"{nixos_dir(mnt)}#{hostname}",
        "--log-format",
        "internal-json",
    ]


def build_rebuild_cmd(mnt, hostname):
    return [
        "nh",
        "os",
        "boot",
        "-R",
        "--no-nom",
        "--log-format",
        "internal-json",
        "-H",
        hostname,
        nixos_dir(mnt),
    ]


INITRD_MODULES_RE = re.compile(
    r"(boot\.initrd\.(?:availableKernelModules|kernelModules) = \[)([^\]]*)(\];)"
)


def module_name(path):
    return os.path.basename(path).split(".ko")[0].replace("-", "_")


def tree_modules(tree):
    """Names of all loadable and built-in modules in a depmod'ed modules tree."""
    names = set()
    for version in os.listdir(os.path.join(tree, "lib/modules")):
        base = os.path.join(tree, "lib/modules", version)
        with open(os.path.join(base, "modules.dep")) as f:
            names.update(module_name(line.split(":", 1)[0]) for line in f)
        with open(os.path.join(base, "modules.builtin")) as f:
            names.update(module_name(line.strip()) for line in f if line.strip())
    return names


def strip_missing_modules(text, available):
    removed = []

    def keep(match):
        kept = []
        for name in re.findall(r'"([^"]+)"', match.group(2)):
            if name.replace("-", "_") in available:
                kept.append(name)
            else:
                removed.append(name)
        inner = "".join(f' "{n}"' for n in kept)
        return f"{match.group(1)}{inner} {match.group(3)}"

    return INITRD_MODULES_RE.sub(keep, text), removed


def build_modules_tree(mnt, hostname):
    return subprocess.run(
        [
            "nix",
            "build",
            "--no-link",
            "--print-out-paths",
            f"{nixos_dir(mnt)}#nixosConfigurations.{hostname}.config.system.modulesTree",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def filter_hardware_modules(mnt, hostname):
    """Drop initrd modules the subsystem kernel lacks, the hardware config comes from the host kernel."""
    hw = os.path.join(nixos_dir(mnt), "hardware-configuration.nix")
    with open(hw) as f:
        text = f.read()
    text, removed = strip_missing_modules(
        text, tree_modules(build_modules_tree(mnt, hostname))
    )
    if not removed:
        return
    for name in removed:
        print(
            f"warning: removed {name} from hardware-configuration.nix, "
            "the subsystem kernel does not ship it",
            file=sys.stderr,
        )
    with open(hw, "w") as f:
        f.write(text)
    gs.git_commit(
        nixos_dir(mnt), "Remove kernel modules missing from the subsystem kernel"
    )


def write_grub_entry():
    with open("/etc/grub.d/25-garudanix", "w") as f:
        f.write(GRUB_ENTRY)

    os.chmod("/etc/grub.d/25-garudanix", 0o755)
    gs.run(["/usr/bin/update-grub"])


def write_boot_entry(uses_sdboot=sdboot.uses_systemd_boot, boot=sdboot.boot_path):
    if not uses_sdboot():
        write_grub_entry()
        return

    gs.step("Writing Garuda Nix Subsystem systemd-boot entry")
    sdboot.write_entry(boot())


def main(argv=None):
    installing = os.environ.get("GNS_INSTALLING", "false") == "true"
    from_host = installing or os.environ.get("GNS_FROM_HOST", "false") == "true"
    gs.ensure_root()
    gs.prepare_dirs()

    uuid = os.environ.get("GNS_BTRFS_UUID") or gs.btrfs_uuid()
    mnt = None

    if from_host:
        reuse = os.environ.get("GNS_MNT_DIR", "")

        if (
            reuse
            and os.path.ismount(reuse)
            and os.path.ismount(os.path.join(reuse, "nix"))
        ):
            mnt = reuse
        else:
            gs.step("Mounting Garuda Nix Subsystem subvolumes")
            gs.ensure_subvolume(uuid)
            mnt = gs.mount_subsystem(uuid)

    # Inside a managed system the running system is the one to update
    mnt = mnt or os.environ.get("GNS_MNT_DIR") or "/"

    managed_path = os.path.join(nixos_dir(mnt), "garuda-managed.json")

    if not os.path.exists(managed_path):
        print(
            "error: Garuda Nix Subsystem is not configured for automatic "
            "management. (Missing garuda-managed.json)",
            file=sys.stderr,
        )
        return 1

    with open(managed_path) as f:
        config = json.load(f)

    hostname = config.get("hostname", "")

    gs.step("Configuring Garuda Nix Subsystem")

    try:
        config = apply_managed(
            config,
            collect_host() if from_host else None,
            uuid,
            detect_virt(),
            os.environ.get("GNS_VERSION") or config.get("version", 2),
        )
    except UpdateError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    with open(managed_path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")

    gs.step(
        "Installing Garuda Nix Subsystem 🍵"
        if installing
        else "Updating Garuda Nix Subsystem 🍵"
    )
    gns_self = os.environ.get("GNS_SELF", "")

    if not gns_self:
        print("error: GNS_SELF is not set", file=sys.stderr)
        return 1

    try:
        subprocess.run(
            [
                "nix",
                "flake",
                "update",
                "--flake",
                nixos_dir(mnt),
                "--override-input",
                "garuda",
                gns_self,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as e:
        print(e.stdout, end="")
        print(e.stderr, end="", file=sys.stderr)
        return e.returncode

    gs.step("Checking kernel modules")
    try:
        filter_hardware_modules(mnt, hostname)
    except subprocess.CalledProcessError as e:
        print(e.stdout, end="")
        print(e.stderr, end="", file=sys.stderr)
        return e.returncode

    if from_host:
        rc = gprog.run(build_install_cmd(mnt, hostname))
    elif not installing:
        rc = gprog.run(build_rebuild_cmd(mnt, hostname))
    else:
        print("error: ..What?", file=sys.stderr)
        return 1

    if rc != 0:
        return rc

    gs.git_commit(nixos_dir(mnt), "gns-update")

    if from_host:
        # garuda-update keeps the mount for its post-update fixes
        if os.environ.get("GNS_KEEP_MOUNT", "false") != "true":
            gs.step("Unmounting Garuda Nix Subsystem subvolumes")
            gs.unmount_subsystem(mnt, remove=True)

        try:
            write_boot_entry()
        except sdboot.SdbootError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
