{ pkgs }:
let
  inherit (pkgs) fetchurl;
  # Use the same release archives as ESPHome's ESP-IDF installer.
  idf =
    pkgs.runCommand "esp-idf-6.1.1"
      {
        src = fetchurl {
          url = "https://github.com/esphome-libs/esp-idf/releases/download/v6.1.1/esp-idf-v6.1.1.tar.xz";
          hash = "sha256-3XZP4Jf+63b4nLwwDZtoIcGMNRTFsY+E4xfiSlEUqsY=";
        };
      }
      ''
        mkdir "$out"
        tar -xf "$src" --strip-components=1 -C "$out"
        echo v6.1.1 > "$out/version.txt"
      '';

  roms =
    pkgs.runCommand "esp-rom-elfs-20260528"
      {
        src = fetchurl {
          url = "https://github.com/espressif/esp-rom-elfs/releases/download/20260528/esp-rom-elfs-20260528.tar.gz";
          hash = "sha256-yqRj08vvJDClo1hHwdny8VJAOxeoAgUJJ/9gyNpU/kY=";
        };
      }
      ''
        mkdir "$out"
        tar -xf "$src" -C "$out"
      '';

  compiler = pkgs.stdenvNoCC.mkDerivation {
    pname = "xtensa-esp-elf";
    version = "15.2.0_20251204";
    src = fetchurl {
      url = "https://github.com/espressif/crosstool-NG/releases/download/esp-15.2.0_20251204/xtensa-esp-elf-15.2.0_20251204-x86_64-linux-gnu.tar.xz";
      hash = "sha256-PVD1zV8XOs/VJOB8HNabyZWFcxpBXKLlvOh5mX/mArg=";
    };
    nativeBuildInputs = [ pkgs.autoPatchelfHook ];
    buildInputs = [
      pkgs.stdenv.cc.cc.lib
      pkgs.zlib
    ];
    dontStrip = true;
    installPhase = ''
      cp -a . "$out"
    '';
  };

  # ESP-IDF starts a separate Python interpreter with PYTHONPATH cleared.
  # Supply its modules via the interpreter on PATH, alongside ESPHome.
  wheel =
    pname: version: sha256:
    pkgs.python3Packages.buildPythonPackage {
      inherit pname version;
      format = "wheel";
      src = pkgs.fetchPypi {
        inherit pname version sha256;
        format = "wheel";
        dist = "py3";
        python = "py3";
      };
      dontCheckRuntimeDeps = true;
    };
  esphome =
    (wheel "esphome" "2026.12.3" "c46a421b7771ea05c8e2c33665f7d67bd4f75b7165b0c8c51b618f372a072e51")
    .overridePythonAttrs
      {
        postInstall = ''
          patch -d "$out/${pkgs.python3.sitePackages}" -p1 < ${./esphome.patch}
        '';
      };
  esptool = pkgs.python3Packages.buildPythonPackage {
    pname = "esptool";
    version = "5.7.0";
    pyproject = true;
    src = pkgs.fetchPypi {
      pname = "esptool";
      version = "5.7.0";
      sha256 = "cc5e66bfa7e0e01ac814c12618abf56e2d793d92827820f65755c6c128034da5";
    };
    build-system = [ pkgs.python3Packages.setuptools ];
    dependencies = pkgs.esptool.dependencies;
  };
  python = pkgs.python3.withPackages (
    ps:
    pkgs.esphome.dependencies
    ++ [
      esphome
      esptool
      (wheel "esp_idf_kconfig" "3.15.0"
        "3637b6f55861cfa6664696caf17945edbfdc5da1d8aa8839d49fd3aa26fa6c0d"
      )
      (wheel "idf_component_manager" "3.1.3"
        "999b10e518895ef87b959ad64f3abdce4131a3cfec2e820c7ec6ebf6ea3bbf4f"
      )
      (wheel "esp_idf_nvs_partition_gen" "0.4.0"
        "44d7c82031384c94cd2597797c066387f5c558ba7b69d8f65913c65de682f92a"
      )
      ps.esp-idf-size
      ps.jsonref
      ps.pathvalidate
      ps.psutil
      ps.pydantic-settings
      ps.pyelftools
      ps.requests-file
      ps.requests-toolbelt
      ps.textual
      ps.truststore
    ]
  );
in
{
  inherit
    compiler
    idf
    roms
    python
    ;
}
