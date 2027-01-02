{ pkgs }:
let
  version = "26.12.3";
  models = pkgs.fetchFromGitHub {
    owner = "esphome";
    repo = "micro-wake-word-models";
    rev = "40ff33f57f8fc6ad71a75ef085abbf742495b225";
    hash = "sha256-oImYUK3a8LjpjxsHUIcOgiB6HuHYXXgRITdBuYshErU=";
  };
  model =
    release: file: hash:
    pkgs.fetchurl {
      url = "https://github.com/kahrendt/microWakeWord/releases/download/${release}/${file}";
      inherit hash;
    };
  nabu = model "okay_nabu_20241226.3";
  stop = model "stop";
  toolchain = import ./toolchain.nix { inherit pkgs; };
  components = import ./components.nix { inherit pkgs; };
  xmos = pkgs.fetchurl {
    url = "https://github.com/esphome/voice-kit-xmos-firmware/releases/download/v1.5.0/ffva_v1.5.0_upgrade.bin";
    hash = "sha256-s5HyqjYRQEl+Eg0bButCjCURL+kCebz4HEL9RVQ9QQQ=";
  };
  source = pkgs.applyPatches {
    name = "voice-pe-${version}-archive";
    src = pkgs.fetchFromGitHub {
      owner = "esphome";
      repo = "home-assistant-voice-pe";
      rev = "0f5290fb067c56e4c54f565d57fe05e27fba891c";
      hash = "sha256-jK1fZXJTr4m3SgoeZ9BGYPk9HKhhIJrwNICd0XOMQnI=";
    };
    patches = [ ./archive.patch ];
    postPatch = ''
      cp ${./archive.h} archive.h
      substituteInPlace esphome/components/voice_kit/__init__.py \
        --replace-fail 'external_files.download_content(url, path)' 'path.write_bytes(Path("${xmos}").read_bytes())'
      mkdir models
      cp ${models}/models/v2/{hey_mycroft,hey_jarvis,vad}.{json,tflite} models/
      cp ${nabu "okay_nabu.json" "sha256-+AJuLOk6CFXKI0gwNv0tdO6SSiWI2epqbGx0ePv0vlc="} models/okay_nabu.json
      cp ${nabu "okay_nabu.tflite" "sha256-2JEoxNFqct5CkRn7IlTORmSVU8KiT13YQBdcgNe50JQ="} models/okay_nabu.tflite
      cp ${stop "stop.json" "sha256-vROusbg4UmSdxPthNcsWD/aHFtFGErBvakBTQsV0R6o="} models/stop.json
      cp ${stop "stop.tflite" "sha256-taGMStaBqJlQ363jEBHhYxvcszPpPIRRmhpj/08HEUY="} models/stop.tflite
      substituteInPlace home-assistant-voice.{factory,8mb}.yaml \
        --replace-fail 'version: dev' 'version: ${version}-archive'
    '';
  };
  firmware =
    variant: config: device:
    pkgs.runCommand "voice-pe-${variant}-${version}"
      {
        nativeBuildInputs = [
          toolchain.compiler
          toolchain.python
          pkgs.cmake
          pkgs.ninja
          pkgs.gitMinimal
        ];
        IDF_PATH = toolchain.idf;
        ESP_ROM_ELF_DIR = toolchain.roms;
        VOICE_COMPONENTS = components;
        IDF_COMPONENT_CHECK_NEW_VERSION = "0";
        PYTHONHASHSEED = "0";
        TZ = "UTC";
        allowedReferences = [ ];
      }
      ''
        export HOME="$PWD" IDF_TOOLS_PATH="$PWD/idf"
        export IDF_PY_BUILD_JOBS="$NIX_BUILD_CORES"
        # Release commit time, also used by our ESPHome build metadata patch.
        export SOURCE_DATE_EPOCH=1798733712
        cp -r ${source} config
        chmod -R u+w config
        cd config
        python -m esphome compile "${config}"
        cd .esphome/build/${device}/build
        mkdir "$out"
        cp firmware.{ota,factory}.bin "$out/"
      '';
  voice-pe-16mb = firmware "16mb" "home-assistant-voice.factory.yaml" "home-assistant-voice";
  voice-pe-8mb = firmware "8mb" "home-assistant-voice.8mb.yaml" "ha-voice-8mb";
  images = { inherit voice-pe-16mb voice-pe-8mb; };
  runner =
    image:
    pkgs.writeShellApplication {
      name = "voice-pe";
      text = ''
        image=${image}
        echo "$image/firmware.ota.bin"
        if (( $# == 0 )); then exit 0; fi
        if [[ $1 != --flash || -z ''${2:-} || $2 == -* ||
            ( $# != 2 && ( $# != 3 || ''${3:-} != --prompt-ota-key ) ) ]]; then
          echo "Expected --flash HOST [--prompt-ota-key]" >&2
          exit 2
        fi
        exec ${toolchain.python}/bin/python -m esphome upload \
          --file "$image/firmware.ota.bin" --device "$2" "''${@:3}"
      '';
    };
  apps = builtins.mapAttrs (_: image: {
    type = "app";
    meta.description = "Print the Voice PE OTA image path or upload it with --flash";
    program = "${runner image}/bin/voice-pe";
  }) images;
in
images
// {
  inherit apps;
  # Compatibility with the original command, which accepts the size at runtime.
  voice-pe = pkgs.writeShellApplication {
    name = "voice-pe";
    text = ''
      case "''${1:-}" in
        16mb) exec ${apps.voice-pe-16mb.program} "''${@:2}" ;;
        8mb) exec ${apps.voice-pe-8mb.program} "''${@:2}" ;;
        *) echo "Usage: voice-pe {8mb|16mb} [--flash HOST [--prompt-ota-key]]" >&2; exit 2 ;;
      esac
    '';
  };
  check = pkgs.runCommand "voice-pe-image-check" { } ''
    ${toolchain.python}/bin/python ${./test_images.py} \
      "$(${apps.voice-pe-8mb.program})" "$(${apps.voice-pe-16mb.program})"
    touch "$out"
  '';
}
