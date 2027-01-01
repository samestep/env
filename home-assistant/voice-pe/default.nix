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
in
{
  inherit source;
  runner = pkgs.writeShellApplication {
    name = "voice-pe";
    runtimeInputs = [
      pkgs.docker-client
      pkgs.coreutils
      pkgs.util-linux
    ];
    text = ''
      case "''${1:-}" in
        16mb) config=home-assistant-voice.factory.yaml; device=home-assistant-voice ;;
        8mb) config=home-assistant-voice.8mb.yaml; device=ha-voice-8mb ;;
        *) echo "Usage: voice-pe {8mb|16mb} [--flash HOST [--prompt-ota-key]]" >&2; exit 2 ;;
      esac
      shift
      if (( $# )) && [[ $1 != --flash || -z ''${2:-} || $2 == -* ||
          ( $# != 2 && ( $# != 3 || ''${3:-} != --prompt-ota-key ) ) ]]; then
        echo "Expected --flash HOST" >&2
        exit 2
      fi
      # ESPHome installs its native ESP-IDF compiler on first use. Keep that
      # cache separate from the immutable, patched configuration.
      root="''${XDG_CACHE_HOME:-$HOME/.cache}/voice-pe"
      work="$root/${source.name}-$device"
      mkdir -p "$work" "$root/cache"
      exec 9>"$root/lock"
      flock 9
      cp -rT --no-preserve=mode ${source} "$work"
      image=ghcr.io/esphome/esphome:2026.12.3@sha256:ea612bdd139049795a2198cf11535867a393342de2e4c131d3d776be808cfa22
      tty=()
      run_esphome() {
        docker run --rm "''${tty[@]}" --user "$(id -u):$(id -g)" -e HOME=/cache \
          -v "$root/cache:/cache" -v "$work:/config" "$image" "$@"
      }
      run_esphome compile "$config"
      echo "$work/.esphome/build/$device/build/firmware.ota.bin"
      if (( $# )); then
        if (( $# == 3 )); then
          tty=(-i)
          if [[ -t 0 ]]; then tty+=(-t); fi
        fi
        run_esphome upload "$config" --device "$2" "''${@:3}"
      fi
    '';
  };
}
