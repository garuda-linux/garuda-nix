#!/usr/bin/env python3
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import gns_sdboot as sd


class FakeSystem:
    def __init__(self, root, gen="aaa-nixos-system", kernel="kkk-linux-6.12"):
        self.root = os.path.realpath(root)
        self.store = os.path.join(self.root, "nix/store")
        self.boot = os.path.join(self.root, "efi")
        os.makedirs(os.path.join(self.boot, "loader/entries"), exist_ok=True)
        self.gcroot = os.path.join(self.root, "gcroot")
        self.profile = os.path.join(self.root, "system")
        self.set_generation(gen, kernel)

    def set_generation(self, gen, kernel, secrets=False):
        top = os.path.join(self.store, gen)
        kdir = os.path.join(self.store, kernel)
        idir = os.path.join(self.store, gen + "-initrd")
        for d in (top, kdir, idir):
            os.makedirs(d, exist_ok=True)
        with open(os.path.join(kdir, "bzImage"), "w") as f:
            f.write("kernel " + kernel)
        with open(os.path.join(idir, "initrd"), "w") as f:
            f.write("initrd " + gen)
        with open(os.path.join(top, "kernel-params"), "w") as f:
            f.write("acpi_call quiet loglevel=4")
        for name, target in (
            ("kernel", os.path.join(kdir, "bzImage")),
            ("initrd", os.path.join(idir, "initrd")),
        ):
            link = os.path.join(top, name)
            if not os.path.lexists(link):
                os.symlink(target, link)
        if secrets:
            open(os.path.join(top, "append-initrd-secrets"), "w").close()
        if os.path.lexists(self.profile):
            os.remove(self.profile)
        os.symlink(top, self.profile)
        return top

    def write(self, system=None):
        sd.write_entry(
            self.boot,
            system=system or self.profile,
            gcroot=self.gcroot,
            store=self.store,
        )

    def entry(self):
        with open(os.path.join(self.boot, sd.SDBOOT_ENTRY)) as f:
            return f.read()

    def files(self):
        return sorted(os.listdir(os.path.join(self.boot, sd.SDBOOT_DIR)))


class TestWriteEntry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeSystem(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_entry_matches_grub_kernel_line(self):
        self.fake.write()
        self.assertEqual(
            self.fake.entry(),
            "title Garuda Linux Nix Subsystem\n"
            "linux /garuda-nix/kkk-linux-6.12-bzImage.efi\n"
            "initrd /garuda-nix/aaa-nixos-system-initrd-initrd.efi\n"
            f"options init={self.fake.store}/aaa-nixos-system/init "
            "acpi_call quiet loglevel=4\n",
        )
        self.assertEqual(
            self.fake.files(),
            ["aaa-nixos-system-initrd-initrd.efi", "kkk-linux-6.12-bzImage.efi"],
        )
        self.assertEqual(
            os.readlink(self.fake.gcroot), self.fake.store + "/aaa-nixos-system"
        )

    def test_toplevel_path_instead_of_profile(self):
        # The NixOS hook passes the new toplevel ($1 of install-grub.sh)
        top = self.fake.set_generation("bbb-nixos-system", "lll-linux-6.13")
        self.fake.set_generation("aaa-nixos-system", "kkk-linux-6.12")
        self.fake.write(system=top)
        self.assertIn(
            f"init={self.fake.store}/bbb-nixos-system/init", self.fake.entry()
        )

    def test_update_replaces_files_and_drops_old_ones(self):
        self.fake.write()
        self.fake.set_generation("bbb-nixos-system", "lll-linux-6.13")
        self.fake.write()
        self.assertIn(
            f"init={self.fake.store}/bbb-nixos-system/init", self.fake.entry()
        )
        self.assertEqual(
            self.fake.files(),
            ["bbb-nixos-system-initrd-initrd.efi", "lll-linux-6.13-bzImage.efi"],
        )
        with open(
            os.path.join(self.fake.boot, "garuda-nix/lll-linux-6.13-bzImage.efi")
        ) as f:
            self.assertEqual(f.read(), "kernel lll-linux-6.13")
        self.assertEqual(
            os.readlink(self.fake.gcroot), self.fake.store + "/bbb-nixos-system"
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.fake.boot, sd.SDBOOT_ENTRY + ".tmp"))
        )

    def test_same_generation_twice_is_stable(self):
        self.fake.write()
        before = (self.fake.entry(), self.fake.files())
        self.fake.write()
        self.assertEqual((self.fake.entry(), self.fake.files()), before)

    def test_other_boot_content_is_left_alone(self):
        paths = [
            os.path.join(self.fake.boot, "loader/entries/garuda.conf"),
            os.path.join(self.fake.boot, "loader/loader.conf"),
        ]
        for p in paths:
            with open(p, "w") as f:
                f.write("keep")
        self.fake.write()
        self.fake.set_generation("bbb-nixos-system", "lll-linux-6.13")
        self.fake.write()
        for p in paths:
            with open(p) as f:
                self.assertEqual(f.read(), "keep")
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.fake.boot, "loader/entries"))),
            ["garuda-nix.conf", "garuda.conf"],
        )

    def test_initrd_secrets_keep_old_entry(self):
        self.fake.write()
        before = self.fake.entry()
        self.fake.set_generation("ccc-nixos-system", "lll-linux-6.13", secrets=True)
        with self.assertRaises(sd.SdbootError):
            self.fake.write()
        self.assertEqual(self.fake.entry(), before)

    def test_full_boot_partition_keeps_old_entry(self):
        self.fake.write()
        before = (self.fake.entry(), self.fake.files())
        self.fake.set_generation("bbb-nixos-system", "lll-linux-6.13")
        with (
            mock.patch.object(sd.shutil, "disk_usage", return_value=mock.Mock(free=0)),
            self.assertRaises(sd.SdbootError),
        ):
            self.fake.write()
        self.assertEqual((self.fake.entry(), self.fake.files()), before)

    def test_failed_copy_leaves_no_partial_file(self):
        with (
            mock.patch.object(sd.os, "fsync", side_effect=OSError("io")),
            self.assertRaises(OSError),
        ):
            self.fake.write()
        self.assertEqual(self.fake.files(), [])
        self.assertFalse(os.path.exists(os.path.join(self.fake.boot, sd.SDBOOT_ENTRY)))


class TestDetection(unittest.TestCase):
    def test_uses_systemd_boot(self):
        ok = mock.Mock(return_value=mock.Mock(returncode=0))
        self.assertTrue(sd.uses_systemd_boot(run=ok))
        no = mock.Mock(return_value=mock.Mock(returncode=1))
        self.assertFalse(sd.uses_systemd_boot(run=no))
        self.assertFalse(sd.uses_systemd_boot(run=mock.Mock(side_effect=OSError)))

    def test_host_boot_on_systemd_boot(self):
        out = mock.Mock(return_value="ABCD-1234\n")
        boot = sd.host_boot(sdboot=lambda: True, boot=lambda: "/efi", check_output=out)
        self.assertEqual(boot, {"loader": "systemd-boot", "uuid": "ABCD-1234"})
        self.assertIn("/efi", out.call_args.args[0])

    def test_host_boot_on_grub(self):
        out = mock.Mock()
        self.assertIsNone(sd.host_boot(sdboot=lambda: False, check_output=out))
        out.assert_not_called()

    def test_host_boot_errors_mean_no_entry(self):
        err = mock.Mock(side_effect=subprocess.CalledProcessError(1, "findmnt"))
        self.assertIsNone(
            sd.host_boot(sdboot=lambda: True, boot=lambda: "/efi", check_output=err)
        )
        empty = mock.Mock(return_value="\n")
        self.assertIsNone(
            sd.host_boot(sdboot=lambda: True, boot=lambda: "/efi", check_output=empty)
        )


class TestBootMount(unittest.TestCase):
    def test_reuses_existing_mount(self):
        run = mock.Mock()
        out = mock.Mock(return_value="/efi\n")
        with sd.boot_mount("ABCD-1234", run=run, check_output=out) as boot:
            self.assertEqual(boot, "/efi")
        run.assert_not_called()

    def test_mounts_and_unmounts_when_not_mounted(self):
        with tempfile.TemporaryDirectory() as base:
            run = mock.Mock()
            out = mock.Mock(side_effect=subprocess.CalledProcessError(1, "findmnt"))
            with sd.boot_mount("ABCD-1234", run=run, check_output=out, base=base) as b:
                self.assertTrue(os.path.isdir(b))
                self.assertEqual(
                    run.call_args_list[0].args[0], ["mount", "UUID=ABCD-1234", b]
                )
            self.assertEqual(run.call_args_list[1].args[0], ["umount", b])
            self.assertEqual(os.listdir(base), [])

    def test_failed_mount_removes_directory(self):
        with tempfile.TemporaryDirectory() as base:
            run = mock.Mock(side_effect=subprocess.CalledProcessError(32, "mount"))
            out = mock.Mock(return_value="")
            with (
                self.assertRaises(subprocess.CalledProcessError),
                sd.boot_mount("ABCD-1234", run=run, check_output=out, base=base),
            ):
                pass
            self.assertEqual(os.listdir(base), [])


if __name__ == "__main__":
    unittest.main()
