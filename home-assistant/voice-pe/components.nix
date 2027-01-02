{ pkgs }:
let
  component =
    name: version: hash:
    let
      dir = builtins.replaceStrings [ "/" ] [ "__" ] name;
      archive = pkgs.fetchurl {
        url = "https://components-file.espressif.com/components/${name}/${version}/${dir}-v${version}.zip";
        inherit hash;
      };
    in
    ''
      unzip -q ${archive} -d "$out/${dir}"
    '';
  improv = pkgs.fetchFromGitHub {
    owner = "improv-wifi";
    repo = "sdk-cpp";
    tag = "v1.2.7";
    hash = "sha256-iObPqJpDbkpkzuY3OS/+bLJveHKxCXs+zNLJtnviXFI=";
  };
in
pkgs.runCommand "voice-pe-components" { nativeBuildInputs = [ pkgs.unzip ]; } ''
  mkdir "$out"
  cp -r ${improv} "$out/improv__Improv"
  ${component "bblanchon/arduinojson" "7.4.3" "sha256-drzsBQrdZFtJR6cu9ou9ym8XdOpMuL+G/vdBjXMLw14="}
  ${component "esphome/esp-audio-libs" "4.1.0" "sha256-thSsKc+Vm/0SMqCyUSOt4OpkIuiqQUxHBc4TOecmqBw="}
  ${component "esphome/esp-micro-speech-features" "1.2.3"
    "sha256-BSqPMueoL0lZO/3AZ2OKjO5lQkQ3JtGn5bAbO9nWfqw="
  }
  ${component "esphome/libsodium" "1.10021.12" "sha256-l+QXPUHj4ZblpyZaFaK5qTouUgkl8soQQnTJOGk+2iM="}
  ${component "esphome/micro-decoder" "0.4.0" "sha256-XryVYWbeFn/pj9S70/ZbdFXxOTIuh385SIzkJf+uhbg="}
  ${component "esphome/micro-flac" "0.3.2" "sha256-KM67m1qPOZPnXAeeuF6RVV6vIzoLrAAA2ET2UTXxEfI="}
  ${component "esphome/micro-mp3" "0.4.0" "sha256-8Uzvwn6xegjmqU73jFvKtoTuy308cd4xi8gtklmsfMU="}
  ${component "esphome/noise-c" "0.1.31" "sha256-3VNeV1u4+uHjAOs/tzRhRLgaLzw5OmPW5jWPXQQ/avI="}
  ${component "espressif/esp-nn" "1.5.0" "sha256-UL3CuJtUwfrl0willhu3omFFO7zE44T/HGlt6nUU4c4="}
  ${component "espressif/esp-tflite-micro" "1.4.1"
    "sha256-5i0cbfvkgB7zYn4+h6MUGW9qgcI6Hs9PuCcs3NCXpJc="
  }
  ${component "espressif/esp_websocket_client" "1.9.0"
    "sha256-pujiTr1ZmWet4IuSPRtawqDAms04fA/PiOBiDYWXB20="
  }
  ${component "espressif/mdns" "1.16.1" "sha256-yBrhSY7xS329Bx4TRwKUjwR9v66eOKOEEd4nIaFtz04="}
  ${component "sendspin/sendspin-cpp" "0.10.0" "sha256-HplXVXNz06LOPEVCLAeEc5nr81hdnojmC19panRXVQo="}
''
