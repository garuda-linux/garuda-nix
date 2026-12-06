{ inputs, lib }:
final: prev:
let
  inherit (prev.stdenv.hostPlatform) system;

  # NOTE: `lib` here is garuda-lib, not nixpkgs.lib, use nixlib for nixpkgs helpers.
  nixlib = inputs.nixpkgs.lib;

  packages = import ./default.nix {
    inherit inputs lib system;
    pkgs = final;
  };

in
{
  inherit (packages.internal)
    calamares-nixos-extensions
    garuda-inxi
    garuda-nix-manager
    garuda-nix-subsystem
    ;
  garuda-update = packages.internal.garuda-update-launcher;

  calamares-nixos = prev.calamares-nixos.override {
    calamares = packages.internal.calamares;
    "calamares-nixos-extensions" = packages.internal.calamares-nixos-extensions;
  };

  linuxPackages_cachyos =
    (prev.linuxPackages_cachyos or (prev.linuxPackagesFor prev.linuxPackages.kernel)).extend
      (
        _lpFinal: lpPrev:
        nixlib.optionalAttrs (lpPrev ? zenpower) {
          zenpower = lpPrev.zenpower.overrideAttrs (old: {
            patches = (old.patches or [ ]) ++ [ ../patches/zenpower-clang-fixes.patch ];
          });
        }
      );
}
// {
  kdePackages = prev.kdePackages // {
    # The ciolansteen fork ports it to KDecoration3 (Plasma 6.4+). The patches
    # fix aurorae v2 themes and the Plasma 6.6 settings comboboxes (fork PR #3)
    applet-window-buttons6 = prev.kdePackages.applet-window-buttons6.overrideAttrs (old: rec {
      version = "0.16.0-unstable-${builtins.substring 0 7 src.rev}";
      src = prev.fetchFromGitHub {
        owner = "ciolansteen";
        repo = "plasma-applet-window-buttons6";
        rev = "0135d52acdabafceba7e1f0417dd0e8df080c196";
        hash = "sha256-c0IVNjRMai03rBV4Iunh8Qcpud6ZOfvo62Q4hzlIb6w=";
      };
      patches = [
        ../patches/applet-window-buttons6-aurorae-v2.patch
        ../patches/applet-window-buttons6-config-combobox.patch
      ];
      # Upstream expects KWin's dbus interface under its own install prefix (FHS)
      postPatch = (old.postPatch or "") + ''
        substituteInPlace libappletdecoration/CMakeLists.txt \
          --replace-fail '"''${KDE_INSTALL_FULL_DBUSINTERFACEDIR}/org.kde.KWin.xml"' \
            '"${prev.kdePackages.kwin}/share/dbus-1/interfaces/org.kde.KWin.xml"'
      '';
      buildInputs = old.buildInputs ++ [
        prev.kdePackages.ki18n
        prev.kdePackages.kservice
      ];
      meta = old.meta // {
        homepage = "https://github.com/ciolansteen/plasma-applet-window-buttons6";
      };
    });
  };

  mokka-kde-theme = prev.mokka-kde-theme.overrideAttrs (old: {
    postPatch = (old.postPatch or "") + ''
      grep -rl "Tela-circle-catppuccin-dark" . | xargs -r sed -i "s/Tela-circle-catppuccin-dark/Tela-circle-dark/g"
    '';
  });
}
