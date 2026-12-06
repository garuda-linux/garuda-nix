{
  config,
  lib,
  garuda-lib,
  settings,
  pkgs,
  ...
}:
with lib;
with garuda-lib;
let
  cfg = config.garuda.subsystem;

  # Written by gns-update on the Garuda host, only when the host boots with systemd-boot
  hostBoot = settings.boot or { };
  hostUsesSystemdBoot = (hostBoot.loader or "") == "systemd-boot" && hostBoot ? uuid;

  gns-sdboot = pkgs.writeScript "gns-sdboot" ''
    #!${pkgs.python3.interpreter}
    ${builtins.readFile ../../../../../packages/gns-management/gns_sdboot.py}
  '';
in
{
  imports = [
    ./imported-users.nix
    ./shared-home.nix
  ];

  options.garuda.subsystem = {
    enable = mkOption {
      type = types.bool;
      default = false;
      description = ''
        Run this NixOS install as a subsystem inside Garuda Linux:
        it derives certain settings from the Garuda installation,
        imports the host's users, shares their home directories
        and mounts the Garuda root filesystem for cross-system access.
      '';
    };
    useGrub = mkOption {
      type = types.bool;
      default = true;
      description = ''
        Install GRUB (device "nodev") so the Garuda host bootloader can
        chainload this system. Disable when the host bootloader already
        handles booting or another loader is used.
      '';
    };
    import-networkmanager = mkOption {
      type = types.bool;
      default = true;
      description = ''
        Bind-mount the Garuda host's NetworkManager system-connections
        into this system, so Wi-Fi and VPN profiles are shared instead
        of configured twice.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    boot.loader = mkIf cfg.useGrub {
      grub = {
        device = "nodev";
        # systemd-boot on the host can not read btrfs. Every switch or boot
        # copies the new default generation ($1) onto the host's $BOOT.
        # A failure only warns, the entry keeps the previous generation.
        extraInstallCommands = mkIf hostUsesSystemdBoot ''
          PATH=${makeBinPath [ pkgs.util-linux ]}:$PATH ${gns-sdboot} \
            --uuid ${escapeShellArg hostBoot.uuid} --system "$1" \
            || echo "warning: the Garuda Nix Subsystem systemd-boot entry was not updated" >&2
        '';
      };
    };

    boot.kernelPackages = gDefault pkgs.linuxPackages_latest;

    garuda.subsystem.imported-users.users = builtins.listToAttrs (
      map (x: {
        inherit (x) name;
        value = {
          passwordHash = x.hashed_password;
          fullname = x.fullname or "";
          inherit (x) uid;
          inherit (x) home;
          inherit (x) wheel;
        };
      }) settings.users
    );
    users.users.root.hashedPassword = lib.mkIf (settings ? hashed_root_password) (
      gDefault settings.hashed_root_password
    );
    garuda.subsystem.imported-users.shared-home.uuid = settings.uuid;
    systemd.mounts = [
      {
        what = "UUID=${settings.uuid}";
        options = "subvol=@,compress=zstd,noatime,noauto,nofail";
        where = "/run/garuda/subsystem/root";
        wantedBy = lib.mkForce [ ];
      }
    ]
    ++ lib.lists.optional cfg.import-networkmanager {
      what = "/run/garuda/subsystem/root/etc/NetworkManager/system-connections";
      options = "bind,noauto,nofail";
      where = "/etc/NetworkManager/system-connections";
      before = [ "NetworkManager.service" ];
      wantedBy = lib.mkForce [ "NetworkManager.service" ];
    };
  };
}
