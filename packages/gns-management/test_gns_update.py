#!/usr/bin/env python3
import os
import pwd
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(
    0,
    os.path.normpath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "garuda-installer-lib"
        )
    ),
)

import gns_update as gu
import installer as inst


class TestApplyManaged(unittest.TestCase):
    def test_v1_migration_needs_host(self):
        with self.assertRaises(gu.UpdateError):
            gu.apply_managed(
                {"version": 1, "v1": {}, "v2": {}}, None, "uuid", "none", 2
            )

    def test_v1_migration(self):
        out = gu.apply_managed(
            {"version": 1, "v1": {"x": 1}, "v2": {}}, {}, "uuid", "kvm", 2
        )
        self.assertNotIn("v1", out)
        self.assertTrue(out["v2"]["subsystem"])
        self.assertEqual(
            out["v2"]["auto"], {"uuid": "uuid", "hardware": {"virt": "kvm"}}
        )

    def test_host_merge_replaces(self):
        config = {
            "version": 2,
            "hostname": "h",
            "v2": {
                "subsystem": True,
                "host": {"users": [{"name": "old"}]},
                "auto": {"uuid": "x", "hardware": {"virt": "y"}},
            },
        }
        out = gu.apply_managed(config, {"users": [{"name": "new"}]}, "uuid", "none", 3)
        self.assertEqual(out["v2"]["host"], {"users": [{"name": "new"}]})
        self.assertEqual(out["version"], 3)

    def test_no_host_leaves_managed_untouched(self):
        config = {
            "version": 2,
            "hostname": "h",
            "v2": {"subsystem": True, "host": {"timezone": "Europe/Berlin"}},
        }
        out = gu.apply_managed(config, None, "uuid", "none", 2)
        self.assertEqual(out["v2"]["host"], {"timezone": "Europe/Berlin"})

    def test_empty_host_drops_stale_host(self):
        config = {"version": 2, "v2": {"host": {"users": []}}}
        out = gu.apply_managed(config, {}, "uuid", "none", 2)
        self.assertNotIn("host", out["v2"])


class TestCollectHost(unittest.TestCase):
    def test_users_carry_fullname_and_root_hash(self):
        entry = pwd.struct_passwd(
            ("nico", "x", 1000, 1000, "Nico Garuda,,,", "/home/nico", "/bin/bash")
        )
        hashes = {"nico": "$y$j9T$user", "root": "$y$j9T$root"}

        with (
            mock.patch.object(gu.pwd, "getpwall", return_value=[entry]),
            mock.patch.object(gu.grp, "getgrall", return_value=[]),
            mock.patch.object(
                gu, "shadow_hash", side_effect=lambda u: hashes.get(u, "")
            ),
            mock.patch.object(gu.subprocess, "check_output", side_effect=OSError),
            mock.patch.object(gu.sdboot, "host_boot", return_value=None),
        ):
            host = gu.collect_host()

        self.assertEqual(host["users"][0]["fullname"], "Nico Garuda")
        self.assertEqual(host["hashed_root_password"], "$y$j9T$root")
        self.assertNotIn("boot", host)

    def test_systemd_boot_host_records_boot(self):
        boot = {"loader": "systemd-boot", "uuid": "ABCD-1234"}

        with (
            mock.patch.object(gu.pwd, "getpwall", return_value=[]),
            mock.patch.object(gu, "shadow_hash", return_value=""),
            mock.patch.object(gu.subprocess, "check_output", side_effect=OSError),
            mock.patch.object(gu.sdboot, "host_boot", return_value=boot),
        ):
            host = gu.collect_host()

        self.assertEqual(host["boot"], boot)


class TestBootEntry(unittest.TestCase):
    def test_grub_host_unchanged(self):
        with (
            mock.patch.object(gu, "write_grub_entry") as grub,
            mock.patch.object(gu.sdboot, "write_entry") as sd,
        ):
            gu.write_boot_entry(uses_sdboot=lambda: False, boot=lambda: "/efi")

        grub.assert_called_once_with()
        sd.assert_not_called()

    def test_systemd_boot_host_skips_grub(self):
        with (
            mock.patch.object(gu, "write_grub_entry") as grub,
            mock.patch.object(gu.sdboot, "write_entry") as sd,
        ):
            gu.write_boot_entry(uses_sdboot=lambda: True, boot=lambda: "/efi")

        sd.assert_called_once_with("/efi")
        grub.assert_not_called()


HW_CONFIG = """{
  boot.initrd.availableKernelModules = [ "nvme" "xhci_pci" "xhci_pci_prom21" "hid-generic" ];
  boot.initrd.kernelModules = [ "dm-snapshot" ];
  boot.kernelModules = [ "kvm-amd" "wl" ];
}
"""


class TestKernelModules(unittest.TestCase):
    def test_tree_modules(self):
        with tempfile.TemporaryDirectory() as tree:
            base = os.path.join(tree, "lib/modules/7.3.5")
            os.makedirs(base)
            with open(os.path.join(base, "modules.dep"), "w") as f:
                f.write(
                    "kernel/drivers/usb/host/xhci-pci.ko.xz: kernel/drivers/usb/host/xhci-hcd.ko.xz\n"
                    "kernel/drivers/hid/hid-generic.ko.xz:\n"
                    "updates/wl.ko:\n"
                )
            with open(os.path.join(base, "modules.builtin"), "w") as f:
                f.write("kernel/drivers/nvme/host/nvme.ko\n")

            self.assertEqual(
                gu.tree_modules(tree), {"xhci_pci", "hid_generic", "wl", "nvme"}
            )

    def test_strip_missing_initrd_modules(self):
        text, removed = gu.strip_missing_modules(
            HW_CONFIG, {"nvme", "xhci_pci", "hid_generic"}
        )

        self.assertEqual(removed, ["xhci_pci_prom21", "dm-snapshot"])
        self.assertIn(
            'boot.initrd.availableKernelModules = [ "nvme" "xhci_pci" "hid-generic" ];',
            text,
        )
        self.assertIn("boot.initrd.kernelModules = [ ];", text)
        self.assertIn('boot.kernelModules = [ "kvm-amd" "wl" ];', text)

    def test_strip_keeps_complete_config(self):
        text, removed = gu.strip_missing_modules(
            HW_CONFIG,
            {"nvme", "xhci_pci", "xhci_pci_prom21", "hid_generic", "dm_snapshot"},
        )

        self.assertEqual(removed, [])
        self.assertEqual(text, HW_CONFIG)


class TestDefaultHostname(unittest.TestCase):
    def test_appends_nix_suffix(self):
        with mock.patch("builtins.open", mock.mock_open(read_data="mokka\n")):
            self.assertEqual(inst.default_hostname(), "mokka-nix")

    def test_no_double_suffix(self):
        with mock.patch("builtins.open", mock.mock_open(read_data="mokka-nix\n")):
            self.assertEqual(inst.default_hostname(), "mokka-nix")


class TestCmds(unittest.TestCase):
    def test_install_targets_host_flake(self):
        cmd = gu.build_install_cmd("/mnt", "host")
        self.assertIn("--log-format", cmd)
        self.assertIn("internal-json", cmd)
        self.assertIn("/mnt/etc/nixos#host", cmd)

    def test_rebuild_targets_host_flake(self):
        cmd = gu.build_rebuild_cmd("/mnt", "host")
        self.assertIn("--log-format", cmd)
        self.assertIn("internal-json", cmd)
        self.assertIn("host", cmd)
        self.assertIn("/mnt/etc/nixos", cmd)
        self.assertNotIn("-j", cmd)

    def test_running_system_paths_are_absolute(self):
        # Managed systems update themselves without GNS_MNT_DIR, from any cwd
        self.assertEqual(gu.nixos_dir(""), "/etc/nixos")
        self.assertEqual(gu.nixos_dir("/"), "/etc/nixos")
        self.assertIn("/etc/nixos", gu.build_rebuild_cmd("/", "host"))
        self.assertIn("/mnt/etc/nixos#host", gu.build_install_cmd("/mnt", "host"))


if __name__ == "__main__":
    unittest.main()
